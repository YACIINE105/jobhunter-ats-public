"""Loads config.yaml + .env, with CLI / env overrides."""
from __future__ import annotations

import os
from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

try:
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover - optional in standalone serverless deploy
    def load_dotenv(*_args: Any, **_kwargs: Any) -> bool:
        return False

ROOT = Path(__file__).resolve().parent.parent
PROMPTS_DIR = ROOT / "prompts"
DATA_DIR = Path(__file__).resolve().parent / "data"
CACHE_DIR = ROOT / ".cache"

DEFAULTS: dict[str, Any] = {
    "llm": {
        "model": "anthropic/claude-sonnet-5-5",
        "temperature": 0.2,
        "max_tokens": 4000,
        "timeout": 180,
        "cache": True,
        "api_base": None,
        "extra_body": None,
        "json_mode": False,
        "autostart": {"enabled": False, "script": "scripts/run_vllm.sh", "wait_seconds": 600},
    },
    "candidate": {"full_name": "", "github": ""},
    "render": {
        "font": "Calibri, Carlito, Arial, Liberation Sans, sans-serif",
        "font_size_pt": 10.5,
        "max_pages": 2,
        "link_style": "label",
    },
    "scoring": {"llm_weight": 0.30, "familiar_credit": 0.5},
    "tailoring": {"target_score": 90, "familiar_mode": "confirmed", "familiar_max": 6},
}

_overrides: dict[str, Any] = {}


def _merge(base: dict, extra: dict) -> dict:
    out = dict(base)
    for k, v in (extra or {}).items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


@lru_cache(maxsize=1)
def _file_config() -> dict:
    load_dotenv(ROOT / ".env")
    path = Path(os.environ.get("CV_TAILOR_CONFIG", ROOT / "config.yaml"))
    cfg = DEFAULTS
    if path.exists():
        cfg = _merge(cfg, yaml.safe_load(path.read_text(encoding="utf-8")) or {})
    return _merge(cfg, _env_llm())


def _env_llm() -> dict:
    """LLM settings from .env (they win over config.yaml). The LLM_* vLLM launch settings are read
    by scripts/run_vllm.sh itself, which inherits this process's environment."""
    env = os.environ
    llm: dict[str, Any] = {}
    if env.get("CV_TAILOR_MODEL"):
        llm["model"] = env["CV_TAILOR_MODEL"]
    if "CV_TAILOR_API_BASE" in env:
        llm["api_base"] = env["CV_TAILOR_API_BASE"].strip() or None
    elif env.get("LLM_PORT") and str(llm.get("model", "")).startswith("hosted_vllm/"):
        llm["api_base"] = f"http://localhost:{env['LLM_PORT']}/v1"
    if env.get("LLM_AUTOSTART"):
        llm["autostart"] = {"enabled": env["LLM_AUTOSTART"].strip().lower() in ("1", "true", "yes", "on")}
    return {"llm": llm} if llm else {}


def get_config() -> dict:
    return _merge(_file_config(), _overrides)


def set_override(section: str, key: str, value: Any) -> None:
    """CLI flags (e.g. --model) call this; it wins over file and env."""
    if value is None:
        return
    _overrides.setdefault(section, {})[key] = value
