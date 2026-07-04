"""DeepSeek JSON-mode client for CareRoute's AI constraint extractor.

Design goals:
  * The API key lives at ``<legacy local key file (removed)>``
    (a single-line file). It is read once, cached, and NEVER printed/logged.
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
from typing import Any, Optional

_DEFAULT_SECRETS_PATH = r"<legacy local key file (removed)>"
_BASE_URL = "https://api.deepseek.com"
_MODEL = "deepseek-chat"
_DEFAULT_TIMEOUT_S = 12.0


def _secrets_path() -> str:
    # Overridable for tests/tooling without touching the real secrets file.
    return os.environ.get("CARE_ROUTE_DEEPSEEK_KEY_PATH", _DEFAULT_SECRETS_PATH)


@lru_cache(maxsize=1)
def _read_key() -> Optional[str]:
    """Read & cache the DeepSeek API key. Returns None if missing/unreadable.

    Deliberately never raises and never returns anything that gets logged —
    callers must not print the return value.
    """
    path = _secrets_path()
    try:
        with open(path, "r", encoding="utf-8") as fh:
            key = fh.read().strip()
    except OSError:
        return None
    return key or None


def reset_cache() -> None:
    """Forget the cached key (useful if the secrets file changes at runtime)."""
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
