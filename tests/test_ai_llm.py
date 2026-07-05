"""Unit tests for careroute.ai.llm's DeepSeek API key lookup order:

1. the ``DEEPSEEK_API_KEY`` environment variable
2. ``data/deepseek_key.txt`` next to the app root (overridable via
   ``CARE_ROUTE_APP_KEY_PATH`` for these tests, so they never touch the
   real ``data/`` directory)
3. the legacy shared secrets file (overridable via
   ``CARE_ROUTE_DEEPSEEK_KEY_PATH`` for these tests)

Matches docs/SETUP-AI.md's documented behavior.
"""
from __future__ import annotations

import pytest

from careroute.ai import llm


@pytest.fixture(autouse=True)
def _clean_env_and_cache(monkeypatch):
    """Every test starts from a clean slate: no key anywhere, no stale
    lru_cache entry left over from a previous test or real-world call."""
    monkeypatch.delenv("DEEPSEEK_API_KEY", raising=False)
    monkeypatch.delenv("CARE_ROUTE_APP_KEY_PATH", raising=False)
    monkeypatch.delenv("CARE_ROUTE_DEEPSEEK_KEY_PATH", raising=False)
    llm.reset_cache()
    yield
    llm.reset_cache()


def test_default_app_key_path_matches_app_pys_data_dir():
    """Regression check: ai/llm.py sits one directory deeper than app.py
    (src/careroute/ai/llm.py vs src/careroute/app.py), so it takes one more
    ``.parent`` hop to reach the project root. Get that wrong and the
    default (no ``CARE_ROUTE_APP_KEY_PATH`` override) app-key path silently
    resolves under ``src/data/`` instead of the real ``data/`` next to
    ``Run CareRoute.bat`` that app.py/docs/SETUP-AI.md promise."""
    from careroute import app as app_module

    assert llm._app_key_path() == app_module.DATA_DIR / "deepseek_key.txt"


def test_no_key_anywhere_is_unavailable(tmp_path, monkeypatch):
    monkeypatch.setenv("CARE_ROUTE_APP_KEY_PATH", str(tmp_path / "no_such_app_key.txt"))
    monkeypatch.setenv("CARE_ROUTE_DEEPSEEK_KEY_PATH", str(tmp_path / "no_such_legacy_key.txt"))
    assert llm.is_available() is False
    assert llm._read_key() is None


def test_env_var_wins_over_app_file_and_legacy_file(tmp_path, monkeypatch):
    app_key_path = tmp_path / "app" / "deepseek_key.txt"
    app_key_path.parent.mkdir(parents=True)
    app_key_path.write_text("sk-from-app-file")
    legacy_path = tmp_path / "legacy.txt"
    legacy_path.write_text("sk-from-legacy-file")

    monkeypatch.setenv("CARE_ROUTE_APP_KEY_PATH", str(app_key_path))
    monkeypatch.setenv("CARE_ROUTE_DEEPSEEK_KEY_PATH", str(legacy_path))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "sk-from-env")

    assert llm.is_available() is True
    assert llm._read_key() == "sk-from-env"


def test_app_file_wins_over_legacy_file_when_no_env_var(tmp_path, monkeypatch):
    app_key_path = tmp_path / "app" / "deepseek_key.txt"
    app_key_path.parent.mkdir(parents=True)
    app_key_path.write_text("sk-from-app-file")
    legacy_path = tmp_path / "legacy.txt"
    legacy_path.write_text("sk-from-legacy-file")

    monkeypatch.setenv("CARE_ROUTE_APP_KEY_PATH", str(app_key_path))
    monkeypatch.setenv("CARE_ROUTE_DEEPSEEK_KEY_PATH", str(legacy_path))

    assert llm._read_key() == "sk-from-app-file"


def test_legacy_file_used_only_when_env_and_app_file_are_both_absent(tmp_path, monkeypatch):
    legacy_path = tmp_path / "legacy.txt"
    legacy_path.write_text("sk-from-legacy-file")

    monkeypatch.setenv("CARE_ROUTE_APP_KEY_PATH", str(tmp_path / "no_such_app_key.txt"))
    monkeypatch.setenv("CARE_ROUTE_DEEPSEEK_KEY_PATH", str(legacy_path))

    assert llm._read_key() == "sk-from-legacy-file"


def test_key_file_is_trimmed_of_whitespace_and_bom(tmp_path, monkeypatch):
    app_key_path = tmp_path / "deepseek_key.txt"
    app_key_path.write_bytes("﻿  sk-with-bom-and-spaces  \r\n".encode("utf-8"))
    monkeypatch.setenv("CARE_ROUTE_APP_KEY_PATH", str(app_key_path))
    monkeypatch.setenv("CARE_ROUTE_DEEPSEEK_KEY_PATH", str(tmp_path / "no_such_legacy_key.txt"))

    assert llm._read_key() == "sk-with-bom-and-spaces"


def test_env_var_value_is_trimmed_too(tmp_path, monkeypatch):
    monkeypatch.setenv("CARE_ROUTE_APP_KEY_PATH", str(tmp_path / "no_such_app_key.txt"))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "  sk-env-with-spaces  ")
    assert llm._read_key() == "sk-env-with-spaces"


def test_blank_env_var_falls_through_to_app_file(tmp_path, monkeypatch):
    app_key_path = tmp_path / "deepseek_key.txt"
    app_key_path.write_text("sk-from-app-file")
    monkeypatch.setenv("CARE_ROUTE_APP_KEY_PATH", str(app_key_path))
    monkeypatch.setenv("DEEPSEEK_API_KEY", "   ")  # set but blank -> doesn't count

    assert llm._read_key() == "sk-from-app-file"


def test_missing_app_file_falls_through_to_legacy_even_if_dir_absent(tmp_path, monkeypatch):
    legacy_path = tmp_path / "legacy.txt"
    legacy_path.write_text("sk-from-legacy-file")
    # The app-file directory itself doesn't exist -- must not raise, just fall through.
    monkeypatch.setenv("CARE_ROUTE_APP_KEY_PATH", str(tmp_path / "nope" / "deepseek_key.txt"))
    monkeypatch.setenv("CARE_ROUTE_DEEPSEEK_KEY_PATH", str(legacy_path))

    assert llm._read_key() == "sk-from-legacy-file"


def test_reading_the_key_never_prints_or_logs_it(tmp_path, monkeypatch, capsys):
    app_key_path = tmp_path / "deepseek_key.txt"
    app_key_path.write_text("sk-should-never-appear-in-output")
    monkeypatch.setenv("CARE_ROUTE_APP_KEY_PATH", str(app_key_path))

    llm._read_key()
    llm.is_available()

    captured = capsys.readouterr()
    assert "sk-should-never-appear-in-output" not in captured.out
    assert "sk-should-never-appear-in-output" not in captured.err
