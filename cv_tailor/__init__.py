"""cv-tailor: honest, ATS-aware CV tailoring with any LLM."""
from __future__ import annotations

from importlib import import_module
from typing import TYPE_CHECKING, Any

__version__ = "2.5.0"

_LAZY_EXPORTS: dict[str, tuple[str, str]] = {
    "BulletXYZ": ("cv_tailor.xyz", "BulletXYZ"),
    "XYZAnalysis": ("cv_tailor.xyz", "XYZAnalysis"),
    "analyze_cv_bullets": ("cv_tailor.xyz", "analyze_cv_bullets"),
    "compile_main_cv": ("cv_tailor.main_cv_pub", "compile_main_cv"),
    "evaluate_bullet": ("cv_tailor.xyz", "evaluate_bullet"),
    "fallback_extract_cv": ("cv_tailor.xyz", "fallback_extract_cv"),
    "synthesize_bullet": ("cv_tailor.xyz", "synthesize_bullet"),
}

__all__ = [
    "BulletXYZ",
    "XYZAnalysis",
    "analyze_cv_bullets",
    "compile_main_cv",
    "evaluate_bullet",
    "fallback_extract_cv",
    "synthesize_bullet",
]

if TYPE_CHECKING:
    from .main_cv_pub import compile_main_cv
    from .xyz import (
        BulletXYZ,
        XYZAnalysis,
        analyze_cv_bullets,
        evaluate_bullet,
        fallback_extract_cv,
        synthesize_bullet,
    )


def __getattr__(name: str) -> Any:
    target = _LAZY_EXPORTS.get(name)
    if target is None:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    mod_name, attr = target
    value = getattr(import_module(mod_name), attr)
    globals()[name] = value
    return value


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(__all__))
