"""Multi-lens ATS scoring engine: parseability, keywords, evidence, title, and qualifications."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Any

from .config import get_config
from .cvlines import render_cv_lines
from .eligibility_gates import evaluate_pre_tailoring_gates
from .format_checks import check_formatting
from .llm import LLMError, Untrusted, call_llm, load_prompt
from .models import CVData, EvidenceRating, Gap, JDData, KeywordResult, Report, SubScores
from .parse_cv import ParsedCV
from .textnorm import (
    contains_form,
    find_implier,
    find_related,
    find_term,
    has_stem,
    implication_text,
    load_synonyms,
    normalize,
    significant_tokens,
    strip_urls,
)

if TYPE_CHECKING:
    from .ats.profiles import AtsProfile

SENIORITY = {
    "junior", "senior", "intern", "internship", "trainee", "entry", "level",
    "lead", "principal", "mid", "associate", "graduate", "i", "ii", "iii", "jr", "sr",
}
DEGREE_LEVELS = [
    ("phd", ["phd", "ph.d", "doctorate", "doctoral"]),
    ("master", ["master", "masters", "msc", "m.sc", "m.s", "mba", "meng"]),
    ("bachelor", ["bachelor", "bachelors", "bsc", "b.sc", "b.s", "beng", "b.eng", "b.tech", "ba", "undergraduate", "bachelor's"]),
]
FIELD_GENERIC = {
    "degree", "related", "field", "fields", "equivalent", "university", "in",
    "or", "a", "quantitative", "relevant", "similar", "discipline", "graduate", "background",
}

_TIER_RANK: dict[str, int] = {"nice_to_have": 1, "important": 2, "critical": 3}


def classify_jd_requirement_tiers(jd: JDData) -> dict[str, str]:
    """Pass 1 (JD-before-CV): deterministically tier JD requirements solely from JD fields.

    Returns a mapping of normalized requirement/skill -> ``'critical' | 'important' | 'nice_to_have'``.
    Never inspects CV data, guaranteeing tier invariance across candidate CVs.
    """
    syn = load_synonyms()
    title_norm = normalize(jd.title or "")
    resp_norms = [normalize(r) for r in (jd.responsibilities or []) if str(r).strip()]
    resp_joined = " ".join(resp_norms)
    kpi_joined = normalize(" ".join(str(k) for k in (jd.kpis or []) if str(k).strip()))

    must_raw = [str(k).strip() for k in (jd.must_have or []) if str(k).strip()]
    must_counts: dict[str, int] = {}
    for item in must_raw:
        key = normalize(item)
        if key:
            must_counts[key] = must_counts.get(key, 0) + 1

    tiers: dict[str, str] = {}

    def _set_tier(raw: str, tier: str) -> None:
        key = normalize(raw)
        if not key:
            return
        prev = tiers.get(key)
        if prev is None or _TIER_RANK[tier] > _TIER_RANK[prev]:
            tiers[key] = tier

    for req in must_raw:
        key = normalize(req)
        if not key:
            continue
        in_title = bool(title_norm and find_term(req, title_norm, syn))
        in_resp = bool(resp_joined and find_term(req, resp_joined, syn))
        in_kpis = bool(kpi_joined and find_term(req, kpi_joined, syn))
        repeated = must_counts.get(key, 0) > 1
        if in_title or in_resp or in_kpis or repeated:
            _set_tier(req, "critical")
        else:
            _set_tier(req, "important")

    for cert in (jd.certifications or []):
        if str(cert).strip():
            _set_tier(str(cert).strip(), "critical")

    for lang in (jd.languages or []):
        if str(lang).strip():
            _set_tier(str(lang).strip(), "critical")

    for req in (jd.nice_to_have or []):
        if str(req).strip():
            _set_tier(str(req).strip(), "nice_to_have")

    for req in (getattr(jd, "soft_skills", None) or []):
        req_s = str(req).strip()
        if not req_s:
            continue
        if resp_joined and find_term(req_s, resp_joined, syn):
            _set_tier(req_s, "important")
        else:
            _set_tier(req_s, "nice_to_have")

    return tiers


def _attach_requirement_tiers(report: Report, requirement_tiers: dict[str, str]) -> Report:
    tier_counts = {
        "critical": sum(1 for v in requirement_tiers.values() if v == "critical"),
        "important": sum(1 for v in requirement_tiers.values() if v == "important"),
        "nice_to_have": sum(1 for v in requirement_tiers.values() if v == "nice_to_have"),
    }
    object.__setattr__(report, "requirement_tiers", dict(requirement_tiers))
    object.__setattr__(
        report,
        "details",
        {"requirement_tiers": dict(requirement_tiers), "tier_counts": tier_counts},
    )
    return report


def _raw_sections(cv: CVData) -> dict[str, str]:
    return {
        "headline": cv.headline,
        "summary": cv.summary,
        "experience": "\n".join(
            line
            for e in cv.experience
            for line in (f"{e.title} {e.org}".strip(), *e.bullets)
            if line
        ),
        "projects": "\n".join(
            line
            for p in cv.projects
            for line in (f"{p.name} {p.tag}".strip(), *p.bullets)
            if line
        ),
        "skills": "\n".join(f"{g} {' '.join(i)}".strip() for g, i in cv.skills.items() if i or g),
        "familiar_with": "\n".join(cv.familiar_with),
        "education": "\n".join(
            line
            for e in cv.education
            for line in (f"{e.degree} {e.school} {e.grad_project}".strip(), *e.details)
            if line
        ),
        "certificates": "\n".join(cv.certificates),
        "achievements": "\n".join(cv.achievements),
        "languages": "\n".join(cv.languages),
    }


def section_texts(cv: CVData) -> dict[str, str]:
    return {k: normalize(strip_urls(v)) for k, v in _raw_sections(cv).items()}


def _implication_section_texts(cv: CVData) -> dict[str, str]:
    return {k: implication_text(v) for k, v in _raw_sections(cv).items()}


def match_keywords(cv: CVData, jd: JDData, policy: str = "honest") -> list[KeywordResult]:
    syn = load_synonyms()
    secs = section_texts(cv)
    whole_direct = " ".join(v for k, v in secs.items() if k != "familiar_with")
    imply_secs = _implication_section_texts(cv)
    whole_imply = " ".join(v for k, v in imply_secs.items() if k != "familiar_with")
    all_txt = normalize(cv.all_text())
    out: list[KeywordResult] = []

    pairs = [("must_have", jd.must_have), ("nice_to_have", jd.nice_to_have)]
    if getattr(jd, "soft_skills", None):
        pairs.append(("soft_skill", jd.soft_skills))

    for kind, kws in pairs:
        for kw in kws:
            kw_clean = kw.strip()
            if not kw_clean:
                continue

            kw_norm = normalize(kw_clean)
            occurrences = len(re.findall(r"(?<![a-z0-9])" + re.escape(kw_norm) + r"(?![a-z0-9])", all_txt))
            form = find_term(kw_clean, whole_direct, syn)

            if form:
                where = [s for s, t in secs.items() if s != "familiar_with" and find_term(kw_clean, t, syn)]
                exact = contains_form(all_txt, kw_norm)
                # Placement credit
                if any(w in ("experience", "projects") for w in where):
                    place_credit = 1.0
                elif any(w in ("headline", "summary") for w in where):
                    place_credit = 0.8
                elif "skills" in where:
                    place_credit = 0.75
                else:
                    place_credit = 0.75

                # Exactness multiplier
                canon = syn.canonical(kw_clean)
                forms = syn.groups.get(canon, [canon])
                has_short = any(len(f) <= 5 for f in forms)
                has_long = any(len(f) > 5 for f in forms)
                if exact:
                    exact_mult = 1.0
                elif has_short and has_long and any(contains_form(all_txt, f) for f in forms if len(f) <= 5) and any(contains_form(all_txt, f) for f in forms if len(f) > 5):
                    exact_mult = 1.0
                else:
                    exact_mult = 0.85

                stuff_mult = 0.8 if occurrences > 4 else 1.0
                final_credit = place_credit * exact_mult * stuff_mult

                if not any(w in ("experience", "projects") for w in where):
                    implier = find_implier(kw_clean, whole_imply, syn)
                    if implier:
                        imp_where = [s for s, t in imply_secs.items() if s != "familiar_with" and find_term(implier, t, syn)]
                        imp_place = 1.0 if any(w in ("experience", "projects") for w in imp_where) else (
                            0.8 if any(w in ("headline", "summary") for w in imp_where) else 0.75
                        )
                        imp_credit = imp_place * 0.85 * stuff_mult
                        if imp_credit > final_credit:
                            out.append(
                                KeywordResult(
                                    keyword=kw_clean,
                                    kind=kind,
                                    status="found",
                                    where_found=list(dict.fromkeys(where + imp_where)),
                                    matched_as=implier,
                                    credit=round(imp_credit, 3),
                                    exact=False,
                                    occurrences=occurrences,
                                    suggestion=f"'{kw_clean}' is only in skills directly; your bullet shows '{implier}' — name '{kw_clean}' in that bullet for full credit",
                                )
                            )
                            continue

                out.append(
                    KeywordResult(
                        keyword=kw_clean,
                        kind=kind,
                        status="found",
                        where_found=where,
                        matched_as=form,
                        credit=round(final_credit, 3),
                        exact=exact,
                        occurrences=occurrences,
                        suggestion="Only in the skills list; show it in a bullet if you really used it" if where == ["skills"] else "",
                    )
                )
                continue

            implier = find_implier(kw_clean, whole_imply, syn)
            if implier:
                where = [s for s, t in imply_secs.items() if s != "familiar_with" and find_term(implier, t, syn)]
                place_credit = 1.0 if any(w in ("experience", "projects") for w in where) else (
                    0.8 if any(w in ("headline", "summary") for w in where) else 0.75)
                stuff_mult = 0.8 if occurrences > 4 else 1.0
                out.append(
                    KeywordResult(
                        keyword=kw_clean,
                        kind=kind,
                        status="found",
                        where_found=where,
                        matched_as=implier,
                        credit=round(place_credit * 0.85 * stuff_mult, 3),
                        exact=False,
                        occurrences=occurrences,
                        suggestion=f"Your CV shows '{implier}', which implies '{kw_clean}'. Name '{kw_clean}' too so keyword searches find it",
                    )
                )
                continue

            rel = find_related(kw_clean, whole_direct, syn)
            if not rel:
                toks = significant_tokens(kw_clean)
                if len(toks) >= 2:
                    hit = [t for t in toks if find_term(t, whole_direct, syn) or has_stem(t, whole_direct)]
                    if len(hit) / len(toks) >= 0.5:
                        rel = " ".join(hit)

            if rel:
                where = [s for s, t in secs.items() if find_term(rel, t, syn)]
                if any(w in ("experience", "projects") for w in where):
                    place_credit = 1.0
                elif any(w in ("headline", "summary") for w in where):
                    place_credit = 0.8
                elif "skills" in where:
                    place_credit = 0.75
                else:
                    place_credit = 0.75

                stuff_mult = 0.8 if occurrences > 4 else 1.0
                final_credit = 0.4 * place_credit * stuff_mult

                out.append(
                    KeywordResult(
                        keyword=kw_clean,
                        kind=kind,
                        status="partial",
                        matched_as=rel,
                        where_found=where,
                        credit=round(final_credit, 3),
                        exact=False,
                        occurrences=occurrences,
                        suggestion=f"CV says '{rel}'. If that really is '{kw_clean}', use the JD wording '{kw_clean}'",
                    )
                )
                continue

            in_fam = bool(find_term(kw_clean, secs["familiar_with"], syn))
            fam_cred = 1.0 if policy == "full_credit" else 0.3
            final_credit = fam_cred if in_fam else 0.0

            out.append(
                KeywordResult(
                    keyword=kw_clean,
                    kind=kind,
                    status="missing",
                    where_found=["familiar_with"] if in_fam else [],
                    credit=round(final_credit, 3),
                    exact=False,
                    occurrences=occurrences,
                    suggestion="Add it only if you have real experience with it; otherwise list it under 'Familiar with'",
                )
            )

    return out


def _ratio(results: list[KeywordResult], kind: str) -> float | None:
    rs = [r for r in results if r.kind == kind]
    if not rs:
        return None
    pts = sum(r.credit for r in rs)
    return pts / len(rs)


def title_score(cv: CVData, jd: JDData) -> float:
    toks = [t for t in significant_tokens(jd.title) if t not in SENIORITY]
    if not toks:
        return 1.0
    phrase = " ".join(toks)
    syn = load_synonyms()

    headline_n = normalize(cv.headline)
    if find_term(phrase, headline_n, syn):
        return 1.0

    exp_titles_n = " ".join(normalize(e.title) for e in cv.experience)
    if find_term(phrase, exp_titles_n, syn):
        return 0.9

    all_title_text = f"{headline_n} {normalize(cv.summary)} {exp_titles_n}"
    hits = sum(1 for t in toks if find_term(t, all_title_text, syn))
    return round(0.8 * (hits / len(toks)), 2)


def _degree_ranks(text: str) -> list[int]:
    n = normalize(text)
    ranks = []
    for rank, (_, words) in zip((3, 2, 1), DEGREE_LEVELS):
        if any(find_term(w, n) for w in words):
            ranks.append(rank)
    return ranks


def _required_level(text: str) -> int:
    if not text.strip():
        return 0
    clauses = [c.strip() for c in re.split(r"[.;\n,!]| - | -- ", text) if c.strip()]
    req_ranks: list[int] = []
    for clause in clauses:
        if re.search(r"\b(required|must|minimum|requirement|requirements)\b", clause, re.IGNORECASE):
            ranks = _degree_ranks(clause)
            if ranks:
                req_ranks.extend(ranks)
    if req_ranks:
        return min(req_ranks)
    all_ranks = _degree_ranks(text)
    return min(all_ranks) if all_ranks else 0


def _level(text: str) -> int:
    ranks = _degree_ranks(text)
    return max(ranks) if ranks else 0

def education_score(cv: CVData, jd: JDData) -> float:
    req = jd.education_requirements.strip()
    if not req:
        return 1.0
    edu = " ".join(f"{e.degree} {e.grad_project} {' '.join(e.details)}" for e in cv.education)
    if not edu.strip():
        return 0.0
    need, have = _required_level(req), _level(edu)
    level_ok = 1.0 if need == 0 or have >= need else 0.3

    phrases = [p for p in re.split(r",|\bor\b|\band\b|/|;|\(|\)", req.lower()) if p.strip()]
    fields = []
    for p in phrases:
        toks = [t for t in significant_tokens(p) if t not in FIELD_GENERIC and not any(t in w for _, ws in DEGREE_LEVELS for w in ws)]
        if toks:
            fields.append(toks)
    edu_n = normalize(edu)
    if not fields:
        field_ok = 1.0
    else:
        field_ok = 1.0 if any(all(find_term(t, edu_n) for t in f) for f in fields) else (
            0.5 if any(find_term(t, edu_n) for f in fields for t in f) else 0.0)
        if "related" in req.lower() and field_ok == 0.0:
            field_ok = 0.3
    return 0.5 * level_ok + 0.5 * field_ok


def certs_score(cv: CVData, jd: JDData) -> float:
    if not jd.certifications:
        return 1.0
    txt = normalize(" ".join(cv.certificates + cv.achievements))
    return sum(1 for c in jd.certifications if find_term(c, txt)) / len(jd.certifications)


def judge_evidence(cv: CVData, jd: JDData, model: str | None = None) -> list[EvidenceRating]:
    if not jd.must_have:
        return []

    from pydantic import BaseModel

    class _Out(BaseModel):
        ratings: list[EvidenceRating]

    req_untrusted = [Untrusted(r) for r in jd.must_have]
    system, user = load_prompt("evidence_judge", requirements=req_untrusted, cv_lines=render_cv_lines(cv))
    out: _Out = call_llm(system, user, _Out, model=model, temperature=0, step="judge")
    by_req = {normalize(r.requirement): r for r in out.ratings}
    return [by_req.get(normalize(k), EvidenceRating(requirement=k, rating=0, reason="not rated")) for k in jd.must_have]


def _evaluate_qualifications(cv: CVData, jd: JDData, fit_status: str | None) -> float:
    parts: list[float] = []
    if jd.education_requirements.strip():
        parts.append(education_score(cv, jd) * 100.0)
    if jd.certifications:
        parts.append(certs_score(cv, jd) * 100.0)
    if fit_status is not None:
        if fit_status in ("compatible", "within_target"):
            parts.append(100.0)
        elif fit_status == "unknown":
            parts.append(70.0)
        else:
            parts.append(20.0)
    if jd.languages:
        cv_lang_text = normalize(" ".join(cv.languages))
        lang_hits = sum(1 for lang in jd.languages if find_term(lang, cv_lang_text))
        parts.append(100.0 * (lang_hits / len(jd.languages)))

    if not parts:
        return 100.0
    return round(sum(parts) / len(parts), 1)


def _keyword_lens(
    cv: CVData,
    jd: JDData,
    policy: str,
    gaps: list[Gap],
) -> tuple[list[KeywordResult], float, float]:
    kws = match_keywords(cv, jd, policy=policy)
    w_sum = 0.0
    score_weighted = 0.0
    for kw in kws:
        if kw.kind != "soft_skill":
            w = 3.0 if kw.kind == "must_have" else 1.0
            w_sum += w
            score_weighted += w * kw.credit

        # Collect keyword gaps
        if kw.status == "found" and not kw.exact:
            gaps.append(Gap(kind="exact_wording", keyword=kw.keyword, detail=f"Use exact JD wording '{kw.keyword}' instead of '{kw.matched_as}'", points=2.0))
        if kw.status == "found" and (kw.where_found == ["skills"] or (not kw.exact and "skills" in kw.where_found and kw.credit < 1.0)):
            gaps.append(Gap(kind="move_to_bullet", keyword=kw.keyword, detail=f"'{kw.keyword}' is only in skills: demonstrate it in an experience bullet", points=3.0))
        if kw.status == "partial" and kw.kind != "soft_skill":
            gaps.append(Gap(kind="partial_wording", keyword=kw.keyword, detail=f"Partial match for '{kw.keyword}' (CV says '{kw.matched_as}'): if your bullet truly proves '{kw.keyword}', use the exact JD wording '{kw.keyword}'", points=4.0 if kw.kind == "must_have" else 2.0))
        if kw.occurrences > 4:
            gaps.append(Gap(kind="stuffing", keyword=kw.keyword, detail=f"Keyword '{kw.keyword}' appears {kw.occurrences}x: reduce repetition to avoid stuffing penalties", points=2.0))
        if kw.status == "missing" and "familiar_with" not in kw.where_found and kw.kind == "must_have":
            gaps.append(Gap(kind="missing_evidence", keyword=kw.keyword, detail=f"Missing must-have: '{kw.keyword}'", points=5.0))

    kw_lens = round((100.0 * score_weighted / w_sum) if w_sum > 0 else 100.0, 1)
    return kws, kw_lens, w_sum


def _evidence_lens(
    cv: CVData,
    jd: JDData,
    kws: list[KeywordResult],
    policy: str,
    evidence: list[EvidenceRating] | None,
    use_llm: bool,
    model: str | None,
) -> tuple[list[EvidenceRating], float | None, str | None, float]:
    evidence_list: list[EvidenceRating] = []
    llm_score = None
    warn = None
    if evidence is not None:
        evidence_list = evidence
        if evidence_list:
            llm_score = 10.0 * sum(e.rating for e in evidence_list) / len(evidence_list)
    elif use_llm:
        try:
            evidence_list = judge_evidence(cv, jd, model)
            if evidence_list:
                llm_score = 10.0 * sum(e.rating for e in evidence_list) / len(evidence_list)
        except LLMError as e:
            warn = f"LLM evidence judge failed: {e}"

    if llm_score is not None:
        ev_lens = round(llm_score, 1)
    else:
        must_kws = [k for k in kws if k.kind == "must_have"]
        if must_kws:
            credits = []
            for k in must_kws:
                if any(w in ("experience", "projects") for w in k.where_found):
                    credits.append(0.6)
                elif any(w in ("headline", "summary") for w in k.where_found):
                    credits.append(0.4)
                elif "skills" in k.where_found:
                    credits.append(0.25)
                elif "familiar_with" in k.where_found:
                    credits.append(0.25 if policy == "full_credit" else 0.1)
                else:
                    credits.append(0.0)
            kw_ev = 100.0 * sum(credits) / len(credits)
        else:
            kw_ev = 100.0

        bullets = [
            re.sub(r"^[\s\-•*–—]+", "", b).strip()
            for grp in (*(cv.experience or []), *(cv.projects or []))
            for b in (grp.bullets or [])
            if b and b.strip()
        ]
        bullets = [b for b in bullets if b]
        if bullets:
            from .xyz import ACTION_VERBS, FLAT_DUTY_RE, extract_metric

            strong_verb_re = re.compile(
                r"^(?:" + "|".join([*ACTION_VERBS, "shipped", "owned", "resolved"]) + r")\b",
                re.IGNORECASE,
            )
            extra_metric_re = re.compile(
                r"(?:\b\d+(?:\.\d+)?\s*(?:%|ms|s\b|x\b)|[\$€£]\s*\d+(?:[,.]\d+)?\s*[kKmMbB]?\b|\b\d+(?:[,.]\d+)?\s*[kKmMbB+]?\s*(?:users?|requests?|req/s|rps|qps|tps|events?|clients?|customers?|clusters?|services?|microservices?)\b)",
                re.IGNORECASE,
            )
            n_bullets = len(bullets)
            metric_hits = sum(
                1 for b in bullets if extract_metric(b) is not None or extra_metric_re.search(b) is not None
            )
            passive_hits = sum(1 for b in bullets if FLAT_DUTY_RE.match(b) is not None)
            strong_hits = sum(
                1 for b in bullets if FLAT_DUTY_RE.match(b) is None and strong_verb_re.match(b) is not None
            )
            metric_ratio = metric_hits / n_bullets
            strong_verb_ratio = strong_hits / n_bullets
            passive_ratio = passive_hits / n_bullets
            xyz_score = max(0.0, min(100.0, 35.0 + 40.0 * metric_ratio + 25.0 * strong_verb_ratio - 20.0 * passive_ratio))
            ev_lens = round(0.65 * kw_ev + 0.35 * xyz_score, 1)
        else:
            ev_lens = round(kw_ev, 1)
    return evidence_list, llm_score, warn, ev_lens


KNOCKOUT_CAPS: dict[str, float] = {
    "work_auth": 50.0,
    "certification": 60.0,
    "education": 65.0,
    "experience": 65.0,
    "language": 70.0,
    "work_mode": 75.0,
    "location": 75.0,
}


def _infer_knockout_cap(knockouts: list[str]) -> float | None:
    if not knockouts:
        return None
    caps: list[float] = []
    for ko in knockouts:
        low = ko.lower()
        if "work authorization" in low or "sponsorship" in low or "citizenship" in low or "clearance" in low:
            caps.append(KNOCKOUT_CAPS["work_auth"])
        elif "certification" in low:
            caps.append(KNOCKOUT_CAPS["certification"])
        elif "degree" in low:
            caps.append(KNOCKOUT_CAPS["education"])
        elif "+ years" in low:
            caps.append(KNOCKOUT_CAPS["experience"])
        elif "work mode" in low:
            caps.append(KNOCKOUT_CAPS["work_mode"])
        elif "location" in low:
            caps.append(KNOCKOUT_CAPS["location"])
        else:
            caps.append(KNOCKOUT_CAPS["language"])
    return min(caps)


def _typed_knockouts(
    cv: CVData,
    jd: JDData,
    fit_status: str | None,
    gaps: list[Gap],
    *,
    candidate_profile: dict[str, Any] | None = None,
    jd_text: str = "",
) -> list[tuple[str, str]]:
    knockouts: list[tuple[str, str]] = []
    if fit_status == "above_target":
        knockouts.append(("experience", f"requires {jd.min_years}+ years"))
    if jd.languages:
        cv_lang_text = normalize(" ".join(cv.languages))
        for lang in jd.languages:
            if not find_term(lang, cv_lang_text):
                knockouts.append(("language", f"requires {lang}"))
    if jd.certifications:
        cert_txt = normalize(" ".join(cv.certificates + cv.achievements))
        for cert in jd.certifications:
            cert_s = cert.strip()
            if cert_s and not find_term(cert_s, cert_txt):
                knockouts.append(("certification", f"requires certification: {cert_s}"))
    if jd.education_requirements.strip():
        req_lvl = _required_level(jd.education_requirements)
        cv_edu = " ".join(f"{e.degree} {e.grad_project}" for e in cv.education)
        have_lvl = _level(cv_edu)
        if req_lvl > 0 and have_lvl < req_lvl:
            knockouts.append(("education", f"requires {req_lvl}-level degree"))

    work_auth_confirmed_fail = False
    if candidate_profile is not None:
        gate_rep = evaluate_pre_tailoring_gates(cv, jd, jd_text=jd_text, candidate_profile=candidate_profile)
        for v in gate_rep.verdicts:
            if v.gate == "work_auth" and v.status == "FAIL":
                knockouts.append(("work_auth", f"work authorization: {v.reason}"))
                work_auth_confirmed_fail = True
            elif v.gate == "language" and v.status == "FAIL":
                # Avoid duplicating if already captured by jd.languages check above
                existing_msgs = {msg.lower() for _, msg in knockouts}
                if not any(msg.startswith("requires ") and msg[9:] in v.reason.lower() for msg in existing_msgs):
                    knockouts.append(("language", f"requires {v.reason}"))

        loc_mode = str(candidate_profile.get("location_mode") or candidate_profile.get("work_mode") or "").strip().lower()
        if loc_mode in ("remote", "remote_only"):
            mode_txt = f"{jd.location} {jd_text}".lower()
            if re.search(r"\b(?:on[\s-]?site|in[\s-]?office)\b", mode_txt) and not re.search(r"\b(?:remote|hybrid)\b", mode_txt):
                knockouts.append(("work_mode", "work mode: onsite required"))

        excluded_locs = [
            str(loc).strip().lower()
            for loc in (candidate_profile.get("exclude_locations") or [])
            if str(loc).strip()
        ]
        jd_loc_low = (jd.location or "").strip().lower()
        if jd_loc_low and any(ex in jd_loc_low for ex in excluded_locs):
            knockouts.append(("location", f"location excluded: {jd.location}"))

    if getattr(jd, "work_authorization", "") and not work_auth_confirmed_fail:
        gaps.append(
            Gap(
                kind="knockout",
                detail=f"Knockout risk: work authorization: {jd.work_authorization} (confirm you qualify)",
                points=0.0,
            )
        )
    return knockouts


def _knockouts(
    cv: CVData,
    jd: JDData,
    fit_status: str | None,
    gaps: list[Gap],
    *,
    candidate_profile: dict[str, Any] | None = None,
    jd_text: str = "",
) -> list[str]:
    return [
        msg
        for _, msg in _typed_knockouts(
            cv, jd, fit_status, gaps, candidate_profile=candidate_profile, jd_text=jd_text
        )
    ]

def score(
    cv: CVData,
    jd: JDData,
    parsed: ParsedCV | None = None,
    *,
    use_llm: bool = True,
    model: str | None = None,
    ats: AtsProfile | None = None,
    fit_status: str | None = None,
    policy: str | None = None,
    evidence: list[EvidenceRating] | None = None,
    candidate_profile: dict[str, Any] | None = None,
    jd_text: str = "",
    title_alignable: bool = False,
) -> Report:
    from .ats.detect import detect_ats
    from .ats.parse_lens import parse_lens
    from .ats.profiles import load_profiles

    if ats is None:
        ats = load_profiles().get("generic", detect_ats())
    if policy is None:
        c = get_config()
        policy = c.get("scoring", {}).get("familiar_policy") or "honest"

    # Pass 1 (JD-before-CV): classify requirement importance solely from JD fields
    # before inspecting any CV content.
    requirement_tiers = classify_jd_requirement_tiers(jd)

    # Guard: empty JD
    if not jd.must_have and not jd.nice_to_have:
        return _attach_requirement_tiers(
            Report(
                score=0,
                score_alt=0,
                policy=policy,
                status="jd_unreadable",
                margin=0,
                ats_id=ats.id,
                lenses={"parse": 0.0, "keyword": 0.0, "evidence": 0.0, "title": 0.0, "qualifications": 0.0},
                top_fixes=["Could not read requirements from this job description."],
            ),
            requirement_tiers,
        )

    fmt = check_formatting(cv, parsed, jd)
    gaps: list[Gap] = []

    # 1. Keyword lens
    kws, kw_lens, w_sum = _keyword_lens(cv, jd, policy, gaps)

    # 2. Evidence lens
    evidence_list, llm_score, warn, ev_lens = _evidence_lens(cv, jd, kws, policy, evidence, use_llm, model)

    # 3. Title lens
    t_ratio = title_score(cv, jd)
    tit_lens = round(t_ratio * 100.0, 1)
    if tit_lens < 100.0:
        gaps.append(Gap(kind="title", detail=f"Put job title '{jd.title}' in headline and first summary sentence", points=round((1.0 - t_ratio) * 10.0, 1)))

    # 4. Qualifications lens
    qual_lens = _evaluate_qualifications(cv, jd, fit_status)

    # 5. Parse lens
    parse_val, parse_gaps = parse_lens(parsed, cv, ats.rules, fmt)
    gaps.extend(parse_gaps)

    lenses = {
        "parse": parse_val,
        "keyword": kw_lens,
        "evidence": ev_lens,
        "title": tit_lens,
        "qualifications": qual_lens,
    }

    # Weights
    w_cfg = ats.weights
    final = (
        w_cfg.parse * parse_val
        + w_cfg.keyword * kw_lens
        + w_cfg.evidence * ev_lens
        + w_cfg.title * tit_lens
        + w_cfg.qualifications * qual_lens
    ) / 100.0

    # Knockouts (graduated caps)
    typed_kos = _typed_knockouts(
        cv, jd, fit_status, gaps, candidate_profile=candidate_profile, jd_text=jd_text
    )
    knockouts = [msg for _, msg in typed_kos]
    active_cap: float | None = min(KNOCKOUT_CAPS[cat] for cat, _ in typed_kos) if typed_kos else None
    if active_cap is not None:
        final = min(final, active_cap)
        for ko in knockouts:
            gaps.append(Gap(kind="knockout", detail=f"Knockout risk: {ko}", points=15.0))

    score_val = round(final)
    # Alternate policy score calculation
    alt_policy = "full_credit" if policy == "honest" else "honest"
    alt_kws = match_keywords(cv, jd, policy=alt_policy)
    alt_kw_pts = sum(
        (3.0 if k.kind == "must_have" else 1.0) * k.credit
        for k in alt_kws
        if k.kind != "soft_skill"
    )
    alt_kw_lens = round((100.0 * alt_kw_pts / w_sum) if w_sum > 0 else 100.0, 1)

    alt_ev_lens = ev_lens
    if llm_score is None:
        must_kws = [k for k in alt_kws if k.kind == "must_have"]
        if must_kws:
            credits = []
            for k in must_kws:
                if any(w in ("experience", "projects") for w in k.where_found):
                    credits.append(0.6)
                elif any(w in ("headline", "summary") for w in k.where_found):
                    credits.append(0.4)
                elif "skills" in k.where_found:
                    credits.append(0.25)
                elif "familiar_with" in k.where_found:
                    credits.append(0.25 if alt_policy == "full_credit" else 0.1)
                else:
                    credits.append(0.0)
            alt_ev_lens = round(100.0 * sum(credits) / len(credits), 1)

    alt_final = (
        w_cfg.parse * parse_val
        + w_cfg.keyword * alt_kw_lens
        + w_cfg.evidence * alt_ev_lens
        + w_cfg.title * tit_lens
        + w_cfg.qualifications * qual_lens
    ) / 100.0
    if active_cap is not None:
        alt_final = min(alt_final, active_cap)
    score_alt = round(alt_final)

    # Gaps sorting & ceiling
    gaps.sort(key=lambda g: -g.points)
    blocking_gaps = [k.keyword for k in kws if k.kind == "must_have" and k.status == "missing" and "familiar_with" not in k.where_found]

    # SubScores compatibility
    sub_scores = SubScores(
        must_have=round(kw_lens * 0.5, 1),
        nice_to_have=round(kw_lens * 0.15, 1),
        title_match=round(tit_lens * 0.1, 1),
        education=round(qual_lens * 0.1, 1),
        certs=round(qual_lens * 0.05, 1),
        formatting=round(parse_val * 0.1, 1),
    )

    report = Report(
        score=score_val,
        score_alt=score_alt,
        policy=policy,
        status="ok",
        margin=3 if llm_score is not None else 6,
        ats_id=ats.id,
        lenses=lenses,
        llm_score=llm_score,
        sub_scores=sub_scores,
        keywords=kws,
        evidence=evidence_list,
        formatting_issues=fmt,
        knockouts=knockouts,
        knockout_cap=active_cap,
        gaps=gaps,
        blocking_gaps=blocking_gaps,
        top_fixes=[g.detail for g in gaps[:10]],
    )
    if warn:
        report.top_fixes.insert(0, warn)

    # Calculate ceiling
    report.ceiling = ceiling(cv, jd, report, ats=ats, policy=policy, title_alignable=title_alignable)
    return _attach_requirement_tiers(report, requirement_tiers)


def ceiling(
    cv: CVData,
    jd: JDData,
    report: Report,
    *,
    ats: AtsProfile | None = None,
    policy: str = "honest",
    title_alignable: bool = False,
) -> int:
    from .ats.profiles import load_profiles

    if ats is None:
        ats = load_profiles().get(report.ats_id or "generic") or load_profiles()["generic"]

    w_cfg = ats.weights
    w_sum = 0.0
    max_kw_pts = 0.0
    for kw in report.keywords:
        if kw.kind == "soft_skill":
            continue
        w = 3.0 if kw.kind == "must_have" else 1.0
        w_sum += w
        if kw.status in ("found", "partial"):
            max_kw_pts += w * 1.0
        elif "familiar_with" in kw.where_found:
            max_kw_pts += w * (1.0 if policy == "full_credit" else 0.3)
        else:
            max_kw_pts += 0.0

    ceil_kw = (100.0 * max_kw_pts / w_sum) if w_sum > 0 else 100.0

    # Ceiling evidence
    must_kws = [k for k in report.keywords if k.kind == "must_have"]
    if must_kws:
        cur_ratings = {normalize(e.requirement): e.rating for e in report.evidence}
        ceil_ev_parts = []
        for k in must_kws:
            kn = normalize(k.keyword)
            cur = cur_ratings.get(kn, 0)
            if any(w in ("experience", "projects") for w in k.where_found):
                ceil_ev_parts.append(max(cur, 7))
            elif any(w in ("headline", "summary", "skills") for w in k.where_found):
                ceil_ev_parts.append(max(cur, 4))
            else:
                ceil_ev_parts.append(0)
        ceil_ev = (100.0 * sum(ceil_ev_parts) / (len(must_kws) * 10))
    else:
        ceil_ev = 100.0

    ceil_parse = 100.0
    ceil_title = 100.0 if title_alignable else report.lenses.get("title", 80.0)
    ceil_qual = report.lenses.get("qualifications", 100.0)

    total = (
        w_cfg.parse * ceil_parse
        + w_cfg.keyword * ceil_kw
        + w_cfg.evidence * ceil_ev
        + w_cfg.title * ceil_title
        + w_cfg.qualifications * ceil_qual
    ) / 100.0

    ceil_cap = report.knockout_cap
    if ceil_cap is None and report.knockouts:
        ceil_cap = _infer_knockout_cap(report.knockouts)
    if ceil_cap is not None:
        total = min(total, ceil_cap)

    calculated = max(0, min(100, round(total)))
    return max(report.score, calculated)
