"""Minimal no-LLM stub for standalone $0-LLM Vercel deployment."""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any


class LLMError(RuntimeError):
    """Raised if an LLM call is attempted in deterministic $0-LLM mode."""


@dataclass
class Untrusted:
    """Wrapper matching cv_tailor.llm.Untrusted."""

    text: str

    def __str__(self) -> str:
        return self.text


def load_prompt(name: str) -> str:
    return ""


def call_llm(*args: Any, **kwargs: Any) -> Any:
    raise LLMError("LLM calls are disabled in standalone deterministic ATS mode.")
