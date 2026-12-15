"""ATS profile models and configuration loader."""
from __future__ import annotations

import copy
from pathlib import Path
from typing import Any, Literal
import yaml
from pydantic import BaseModel, Field, model_validator

from ..config import ROOT

PROFILES_CONFIG_FILE = Path(__file__).resolve().parent.parent / "data" / "ats_profiles.yaml"
_CACHE: tuple[float, dict[str, AtsProfile]] | None = None


class AtsRules(BaseModel):
    date_format: Literal["mon_yyyy", "mm_yyyy"] = "mon_yyyy"
    date_separator: Literal[" - ", " – "] = " - "
    max_pages: int = 2
    link_style: Literal["url", "label"] = "url"
    headings: dict[str, str] = Field(
        default_factory=lambda: {
            "summary": "Summary",
            "experience": "Work Experience",
            "projects": "Projects",
            "skills": "Skills",
            "education": "Education",
            "certificates": "Certifications",
            "achievements": "Achievements",
            "languages": "Languages",
        }
    )


class LensWeights(BaseModel):
    parse: int = 20
    keyword: int = 35
    evidence: int = 20
    title: int = 10
    qualifications: int = 15

    @model_validator(mode="after")
    def _validate_sum(self) -> LensWeights:
        total = self.parse + self.keyword + self.evidence + self.title + self.qualifications
        if total != 100:
            raise ValueError(f"Lens weights must sum to 100, got {total}")
        return self


class AtsProfile(BaseModel):
    id: str
    name: str
    ranking_mode: Literal["match_score", "knockout_search"] = "match_score"
    preferred_file: Literal["pdf", "docx"] = "pdf"
    url_patterns: list[str] = Field(default_factory=list)
    rules: AtsRules = Field(default_factory=AtsRules)
    weights: LensWeights = Field(default_factory=LensWeights)
    tips: list[str] = Field(default_factory=list)


def load_profiles(path: str | Path | None = None) -> dict[str, AtsProfile]:
    global _CACHE
    p = Path(path) if path else PROFILES_CONFIG_FILE
    if not p.exists():
        # Fallback with default generic profile
        generic = AtsProfile(id="generic", name="Unknown ATS", ranking_mode="match_score", preferred_file="pdf")
        return {"generic": generic}

    mtime = p.stat().st_mtime
    if _CACHE is not None and _CACHE[0] == mtime and not path:
        return _CACHE[1]

    data = yaml.safe_load(p.read_text(encoding="utf-8")) or {}
    defaults_rules = copy.deepcopy(data.get("defaults") or {})
    weight_presets = data.get("weights") or {}
    tips_map = data.get("tips") or {}

    out: dict[str, AtsProfile] = {}
    for item in data.get("profiles", []):
        raw = copy.deepcopy(item)
        pid = raw["id"]
        mode = raw.get("ranking_mode", "match_score")

        # Deep-merge rules over defaults
        merged_rules = copy.deepcopy(defaults_rules)
        if "rules" in raw and isinstance(raw["rules"], dict):
            for k, v in raw["rules"].items():
                if k == "headings" and isinstance(v, dict) and isinstance(merged_rules.get("headings"), dict):
                    merged_rules["headings"].update(v)
                else:
                    merged_rules[k] = v
        rules_obj = AtsRules.model_validate(merged_rules)

        # Resolve weights
        if "weights" in raw:
            weights_obj = LensWeights.model_validate(raw["weights"])
        else:
            preset = weight_presets.get(mode, {})
            weights_obj = LensWeights.model_validate(preset) if preset else LensWeights()

        tips_list = tips_map.get(pid, [])
        profile_obj = AtsProfile(
            id=pid,
            name=raw.get("name", pid.title()),
            ranking_mode=mode,
            preferred_file=raw.get("preferred_file", "pdf"),
            url_patterns=raw.get("url_patterns", []),
            rules=rules_obj,
            weights=weights_obj,
            tips=tips_list,
        )
        out[pid] = profile_obj

    if not path:
        _CACHE = (mtime, out)
    return out
