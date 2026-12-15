"""Pydantic models shared by every module (and by job-hunter later)."""
from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, Field


class Link(BaseModel):
    label: str = ""
    url: str


class Contact(BaseModel):
    email: str = ""
    phone: str = ""
    location: str = ""
    links: list[Link] = Field(default_factory=list)


class Education(BaseModel):
    degree: str = ""
    school: str = ""
    location: str = ""
    dates: str = ""
    gpa: str = ""
    grad_project: str = ""
    details: list[str] = Field(default_factory=list)


class Experience(BaseModel):
    title: str = ""
    org: str = ""
    location: str = ""
    dates: str = ""
    url: str = ""                 # optional link (demo, certificate), shown as a short label after the place
    url_label: str = ""
    bullets: list[str] = Field(default_factory=list)


class Project(BaseModel):
    name: str = ""
    url: str = ""
    tag: str = ""
    dates: str = ""
    bullets: list[str] = Field(default_factory=list)


class CVData(BaseModel):
    name: str = ""
    headline: str = ""
    contact: Contact = Field(default_factory=Contact)
    summary: str = ""
    education: list[Education] = Field(default_factory=list)
    experience: list[Experience] = Field(default_factory=list)
    projects: list[Project] = Field(default_factory=list)
    skills: dict[str, list[str]] = Field(default_factory=dict)
    familiar_with: list[str] = Field(default_factory=list)
    certificates: list[str] = Field(default_factory=list)
    achievements: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    # Rendering hints (set by tailor, not by extraction)
    section_order: list[str] = Field(default_factory=list)
    grad_project_label: bool = False

    def all_text(self) -> str:
        """Flatten every visible string (used by scoring and verification)."""
        parts: list[str] = [self.name, self.headline, self.summary, self.contact.location]
        parts += [l.url for l in self.contact.links]
        for e in self.education:
            parts += [e.degree, e.school, e.location, e.dates, e.gpa, e.grad_project, *e.details]
        for x in self.experience:
            parts += [x.title, x.org, x.location, x.dates, *x.bullets]
        for p in self.projects:
            parts += [p.name, p.url, p.tag, p.dates, *p.bullets]
        for g, items in self.skills.items():
            parts += [g, *items]
        parts += self.familiar_with + self.certificates + self.achievements + self.languages
        return "\n".join(s for s in parts if s)


class JDData(BaseModel):
    title: str = ""
    company: str = ""
    location: str = ""
    must_have: list[str] = Field(default_factory=list)
    nice_to_have: list[str] = Field(default_factory=list)
    education_requirements: str = ""
    grad_project_requirement: bool = False
    certifications: list[str] = Field(default_factory=list)
    responsibilities: list[str] = Field(default_factory=list)
    soft_skills: list[str] = Field(default_factory=list)
    kpis: list[str] = Field(default_factory=list)
    languages: list[str] = Field(default_factory=list)
    apply_email: str = ""
    work_authorization: str = ""
    min_years: int | None = None


KeywordStatus = Literal["found", "partial", "missing"]


class KeywordResult(BaseModel):
    keyword: str
    kind: Literal["must_have", "nice_to_have", "soft_skill"] = "must_have"
    status: KeywordStatus
    where_found: list[str] = Field(default_factory=list)
    matched_as: str = ""
    suggestion: str = ""
    credit: float = 0.0
    exact: bool = False
    occurrences: int = 0


class EvidenceRating(BaseModel):
    requirement: str
    rating: int = Field(ge=0, le=10)
    reason: str = ""


class Gap(BaseModel):
    kind: Literal[
        "exact_wording",
        "partial_wording",
        "acronym_pair",
        "move_to_bullet",
        "title",
        "parse",
        "stuffing",
        "missing_evidence",
        "knockout",
        "date_format",
    ]
    keyword: str = ""
    detail: str
    points: float = 0.0


class SubScores(BaseModel):
    must_have: float = 0
    nice_to_have: float = 0
    title_match: float = 0
    education: float = 0
    certs: float = 0
    formatting: float = 0


class Report(BaseModel):
    score: int
    score_alt: int = 0
    policy: Literal["honest", "full_credit"] = "honest"
    status: Literal["ok", "jd_unreadable"] = "ok"
    margin: int = 5
    ats_id: str = "generic"
    lenses: dict[str, float] = Field(default_factory=dict)
    llm_score: float | None = None
    sub_scores: SubScores = Field(default_factory=SubScores)
    keywords: list[KeywordResult] = Field(default_factory=list)
    evidence: list[EvidenceRating] = Field(default_factory=list)
    formatting_issues: list[str] = Field(default_factory=list)
    knockouts: list[str] = Field(default_factory=list)
    knockout_cap: float | None = None
    gaps: list[Gap] = Field(default_factory=list)
    ceiling: int | None = None
    blocking_gaps: list[str] = Field(default_factory=list)
    top_fixes: list[str] = Field(default_factory=list)

    @property
    def deterministic_score(self) -> float:
        return self.lenses.get("keyword", float(self.score))

    @property
    def score_text(self) -> str:
        return f"{self.score} (±{self.margin})"


class VerifyIssue(BaseModel):
    where: str
    text: str
    problem: str


class ClaimEvidence(BaseModel):
    statement_id: str
    section: str
    claim: str
    source_ids: list[str] = Field(default_factory=list)
    source_quotes: list[str] = Field(default_factory=list)
    entry_label: str = ""
    status: Literal["verified", "unchanged", "reverted", "blocked"] = "verified"
    verification_method: str = "deterministic"
    supported: bool = True
    detail: str = ""


class VerifyResult(BaseModel):
    passed: bool
    issues: list[VerifyIssue] = Field(default_factory=list)
    reverted: list[str] = Field(default_factory=list)
    claims_checked: int = 0
    evidence_links: list[ClaimEvidence] = Field(default_factory=list)
    cv_digest: str = ""
    source_digest: str = ""
    mode: str = "tailor"
