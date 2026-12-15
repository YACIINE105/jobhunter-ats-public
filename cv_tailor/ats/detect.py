"""Detect target ATS from job URLs."""
from __future__ import annotations

import re
from urllib.parse import urlparse

from .profiles import AtsProfile, load_profiles


def detect_ats(*urls: str | None) -> AtsProfile:
    profiles = load_profiles()
    candidates = [u.strip() for u in urls if u and u.strip()]
    if not candidates:
        return profiles.get("generic", AtsProfile(id="generic", name="Unknown ATS"))

    for u in candidates:
        p = urlparse(u)
        host = (p.netloc or "").lower().replace("www.", "")
        path = p.path.lower()
        target = f"{host}{path}"
        for profile in profiles.values():
            if profile.id == "generic" or not profile.url_patterns:
                continue
            for pat in profile.url_patterns:
                if re.search(pat, target, re.I):
                    return profile

    return profiles.get("generic", AtsProfile(id="generic", name="Unknown ATS"))
