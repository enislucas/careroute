"""DeepSeek JSON-mode client for CareRoute's AI constraint extractor.

Design goals:
  * The API key is looked up in a fixed order (see ``_read_key()``), read
    once, cached, and NEVER printed/logged. See ``docs/SETUP-AI.md`` for
    the user-facing version of this.
  * DeepSeek exposes an OpenAI-compatible Chat Completions API, so we reuse the
    already-installed ``openai`` SDK pointed at DeepSeek's base URL.
  * Every public function is failure-safe: network errors, auth errors,
    timeouts, and malformed JSON are all swallowed and turned into ``None``.
    Callers (``ai/extract.py``) treat ``None`` as "fall back to the offline
    regex rules" — the app must stay fully functional with no internet/key.
  * Nothing here is imported by the deterministic test suite in "live" mode;
    ``ai/extract.py`` defaults to ``use_llm=True`` for real app usage, but the
    test suite explicitly forces ``use_llm=False`` so pytest never depends on
    network access.
"""

from __future__ import annotations

import json
import os
from functools import lru_cache
from pathlib import Path
from typing import Any, Optional

_ENV_VAR = "DEEPSEEK_API_KEY"
_APP_KEY_FILENAME = "deepseek_key.txt"
# Optional last-resort override: if DEEPSEEK_KEY_FILE is set to the path of a
# key file that exists, the key is read from there. Replaces the old hardcoded
# shared-secrets path -- nothing is read unless a user explicitly opts in by
# pointing this variable at a file. Unset by default.
_KEY_FILE_ENV_VAR = "DEEPSEEK_KEY_FILE"
_BASE_URL = "https://api.deepseek.com"
_MODEL = "deepseek-chat"
_DEFAULT_TIMEOUT_S = 12.0

# CareRoute's project root: src/careroute/ai/llm.py -> parents[3] == the
# CareRoute folder (matches app.py's PROJECT_ROOT, which is one directory
# shallower at src/careroute/app.py -> parents[2] -- same target, different
# depth). data/deepseek_key.txt lives there, next to Run CareRoute.bat --
# see docs/SETUP-AI.md.
_PROJECT_ROOT = Path(__file__).resolve().parents[3]


def _app_key_path() -> Path:
    # Overridable for tests/tooling without touching the real data/ dir.
    override = os.environ.get("CARE_ROUTE_APP_KEY_PATH")
    if override:
        return Path(override)
    return _PROJECT_ROOT / "data" / _APP_KEY_FILENAME


def _key_file_env_path() -> Optional[str]:
    # Tier 3: the path in the optional DEEPSEEK_KEY_FILE env var, or None when
    # it's unset/blank. The file it names may or may not exist -- reading is
    # failure-safe either way.
    configured = os.environ.get(_KEY_FILE_ENV_VAR)
    if configured and configured.strip():
        return configured.strip()
    return None


def _clean(raw: str) -> Optional[str]:
    """Trim whitespace and a leading UTF-8 BOM (some editors save "plain
    text" key files with one) -- either would otherwise become part of the
    key and silently break auth. Returns ``None`` for an empty result."""
    text = raw.lstrip("﻿").strip()
    return text or None


def _read_key_from_file(path) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8") as fh:
            return _clean(fh.read())
    except OSError:
        return None


@lru_cache(maxsize=1)
def _read_key() -> Optional[str]:
    """Read & cache the DeepSeek API key. Returns None if missing/unreadable
    everywhere. Checked in this fixed order (first hit wins):

    1. the ``DEEPSEEK_API_KEY`` environment variable
    2. ``data/deepseek_key.txt`` next to the app root (see SETUP-AI.md)
    3. an optional key file pointed to by ``DEEPSEEK_KEY_FILE`` (read only if
       the variable is set and that file exists)

    Deliberately never raises and never returns anything that gets logged —
    callers must not print the return value.
    """
    env_key = os.environ.get(_ENV_VAR)
    if env_key:
        cleaned = _clean(env_key)
        if cleaned:
            return cleaned

    from_app_file = _read_key_from_file(_app_key_path())
    if from_app_file:
        return from_app_file

    key_file = _key_file_env_path()
    if key_file:
        return _read_key_from_file(key_file)
    return None


def reset_cache() -> None:
    """Forget the cached key (useful if the key file/env var changes at runtime)."""
    _read_key.cache_clear()


def is_available() -> bool:
    """True if a usable DeepSeek API key is configured on this machine."""
    return _read_key() is not None


def call_json(
    system_prompt: str,
    user_prompt: str,
    *,
    timeout_s: float = _DEFAULT_TIMEOUT_S,
    temperature: float = 0.0,
    max_tokens: int = 900,
) -> Optional[dict]:
    """Call DeepSeek chat-completions in JSON mode.

    Returns the parsed JSON object on success, or ``None`` on ANY failure
    (missing key, missing SDK, network error, timeout, non-JSON reply). Never
    raises — this is the contract ``ai/extract.py`` relies on for its
    offline-safe fallback.
    """
    key = _read_key()
    if not key:
        return None

    try:
        from openai import OpenAI  # DeepSeek speaks the OpenAI wire protocol.
    except ImportError:
        return None

    try:
        client = OpenAI(api_key=key, base_url=_BASE_URL, timeout=timeout_s)
        resp = client.chat.completions.create(
            model=_MODEL,
            messages=[
                {"role": "system", "content": system_prompt},
                {"role": "user", "content": user_prompt},
            ],
            response_format={"type": "json_object"},
            temperature=temperature,
            max_tokens=max_tokens,
        )
        content = resp.choices[0].message.content
        if not content:
            return None
        return json.loads(content)
    except Exception:
        # Broad on purpose: any SDK/network/auth/parse failure must degrade
        # to the offline rule-based extractor rather than crash the app.
        return None


def source_badge(used_llm: bool) -> str:
    """Small helper for the UI: which badge to show next to an extraction."""
    return "ai" if used_llm else "rules"


__all__ = ["is_available", "call_json", "reset_cache", "source_badge"]
