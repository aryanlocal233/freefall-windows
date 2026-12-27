"""Saved API keys for Windows: Credential Manager storage, CLI and wording.

Tests never touch a real saved key: tests/conftest.py gives the session its own
throwaway FREEFALL_KEYCHAIN_SERVICE and removes what it saved afterwards.
"""

from __future__ import annotations

import io
import sys

import pytest

from freefall import key_store, redact
from freefall.cli import _key_env_name, doctor_notes, main, selected_key_report, serve_notes
from freefall.config import Config

KEY = "sk-test-" + "a" * 24  # synthetic; never a real key
OTHER = "sk-test-" + "b" * 24


def test_service_name_is_checked(monkeypatch):
    monkeypatch.delenv(key_store.SERVICE_ENV, raising=False)
    assert key_store.service() == key_store.DEFAULT_SERVICE
    monkeypatch.setenv(key_store.SERVICE_ENV, "  ai.freefall.test-1  ")
    assert key_store.service() == "ai.freefall.test-1"
    assert key_store.target("openai_api_key") == "ai.freefall.test-1:OPENAI_API_KEY"
    for bad in ("bad name", "a:b", "-leads", "x" * 101):
        monkeypatch.setenv(key_store.SERVICE_ENV, bad)
        with pytest.raises(key_store.KeyStoreError):
            key_store.service()


def test_env_names_and_key_values_are_validated():
    assert key_store.canonical_env("openai_api_key") == "OPENAI_API_KEY"
    assert key_store.canonical_env(" MY_KEY ") == "MY_KEY"
    for bad in ("", "1KEY", "bad-name", "key name", "K" * 129, None):
        with pytest.raises(key_store.KeyStoreError):
            key_store.canonical_env(bad)  # type: ignore[arg-type]
    assert key_store.clean_key(f"  {KEY}\n") == KEY
    for bad in ("", "   ", KEY + " tail", "line\nbreak", "tab\there", "é" * 20, "x" * 1025):
        with pytest.raises(key_store.KeyStoreError):
            key_store.clean_key(bad)


def test_key_names_for_the_cli_are_vendors_or_env_vars():
    assert _key_env_name("openai") == "OPENAI_API_KEY"
    assert _key_env_name("OpenRouter") == "OPENROUTER_API_KEY"
    assert _key_env_name("vercel") == "AI_GATEWAY_API_KEY"
    assert _key_env_name("anthropic") == "ANTHROPIC_API_KEY"
    assert _key_env_name("my_provider_key") == "MY_PROVIDER_KEY"
    assert _key_env_name("MY_KEY") == "MY_KEY"
    for bad in ("", "not-a-vendor", "camelCase"):
        with pytest.raises(key_store.KeyStoreError):
            _key_env_name(bad)


def test_unavailable_store_reads_nothing(monkeypatch, capsys):
    # Other tests can already have loaded the Windows DLL.
    monkeypatch.setattr(key_store, "_lib", None)
    monkeypatch.setattr(key_store, "available", lambda: False)
    assert key_store.load("OPENAI_API_KEY") is None
    assert key_store.delete("OPENAI_API_KEY") is False
    assert key_store.accounts() == [] and key_store.load_all() == {}
    with pytest.raises(key_store.KeyStoreError):
        key_store.save("OPENAI_API_KEY", KEY)
    assert main(["keys", "list"]) == 2
    assert "only available on Windows" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager")
def test_saved_key_roundtrip_and_precedence(monkeypatch, capsys):
    # Keep the test service set by conftest: unsetting it would delete the user's saved key.
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    key_store.delete("OPENAI_API_KEY")
    assert key_store.load("OPENAI_API_KEY") is None
    assert key_store.delete("OPENAI_API_KEY") is False

    key_store.save("openai_api_key", f"  {KEY}\n")
    assert key_store.load("OPENAI_API_KEY") == KEY
    assert key_store.load("openai_api_key") == KEY
    assert "OPENAI_API_KEY" in key_store.accounts()
    assert key_store.load_all()["OPENAI_API_KEY"] == KEY

    cfg = Config(provider="openai:gpt-6-luna", decider="local")
    assert cfg.api_key("openai") == KEY
    assert cfg.api_key_source("openai") == "OPENAI_API_KEY"
    assert cfg.api_key_origin("openai") == "credential-manager"
    # The selected model and doctor say where it came from, never the value.
    report = "\n".join(selected_key_report(cfg, None, None))
    assert "available here (from Windows Credential Manager)" in report and KEY not in report
    notes = "\n".join(serve_notes(Config(provider="openai:gpt-6-luna", decider="local")))
    assert "from Windows Credential Manager" in notes and KEY not in notes
    # Redaction covers saved keys as well as environment ones.
    assert KEY not in redact.redact(f"provider said: {KEY} is wrong")
    err = redact.error_text(RuntimeError(f"bad key {KEY}"))
    assert KEY not in err and "sk-test" not in err

    # An environment variable wins over the saved key.
    monkeypatch.setenv("OPENAI_API_KEY", OTHER)
    assert cfg.api_key("openai") == OTHER
    assert cfg.api_key_source("openai") == "OPENAI_API_KEY"
    assert cfg.api_key_origin("openai") == "environment"
    assert "available here (from $OPENAI_API_KEY)" in "\n".join(selected_key_report(cfg, None, None))
    monkeypatch.delenv("OPENAI_API_KEY")

    # Saving again replaces the value.
    key_store.save("OPENAI_API_KEY", OTHER)
    assert key_store.load("OPENAI_API_KEY") == OTHER
    assert key_store.delete("OPENAI_API_KEY") is True
    assert key_store.load("OPENAI_API_KEY") is None
    assert cfg.api_key("openai") is None and cfg.api_key_source("openai") is None
    assert cfg.api_key_origin("openai") is None

    # Saving a key the config maps a vendor to under another env var name.
    key_store.save("MY_OPENAI_KEY", KEY)
    try:
        custom = Config(provider="openai:gpt-6-luna", decider="local")
        custom.key_envs["openai"] = ["MY_OPENAI_KEY"]
        assert custom.api_key("openai") == KEY
        assert custom.api_key_source("openai") == "MY_OPENAI_KEY"
    finally:
        key_store.delete("MY_OPENAI_KEY")


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager")
def test_keys_cli_saves_lists_and_removes_without_echoing(monkeypatch, capsys):
    class _TTY(io.StringIO):
        def isatty(self):
            return True

    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    key_store.delete("OPENAI_API_KEY")
    try:
        # --stdin reads one line and prints only names and status.
        monkeypatch.setattr(sys, "stdin", io.StringIO(f"{KEY}\n"))
        assert main(["keys", "set", "openai", "--stdin"]) == 0
        out = capsys.readouterr()
        assert "Saved OPENAI_API_KEY" in out.out and KEY not in out.out + out.err
        assert key_store.load("OPENAI_API_KEY") == KEY

        assert main(["keys", "list"]) == 0
        out = capsys.readouterr()
        assert "OPENAI_API_KEY" in out.out and "saved in Windows Credential Manager" in out.out
        assert KEY not in out.out + out.err and "openai" in out.out

        # Without a terminal hidden typing is refused rather than echoed.
        monkeypatch.setattr(sys, "stdin", io.StringIO(f"{OTHER}\n"))
        assert main(["keys", "set", "openai"]) == 2
        err = capsys.readouterr().err
        assert "hidden typing needs a terminal" in err and OTHER not in err
        assert key_store.load("OPENAI_API_KEY") == KEY

        # Hidden typing path: getpass asks without showing the key.
        asked = []
        import getpass

        def hidden(prompt):
            asked.append(prompt)
            return f"  {OTHER}  "

        monkeypatch.setattr(sys, "stdin", _TTY())
        monkeypatch.setattr(getpass, "getpass", hidden)
        assert main(["keys", "set", "OPENAI_API_KEY"]) == 0
        out = capsys.readouterr()
        assert asked and "typing is hidden" in asked[0]
        assert key_store.load("OPENAI_API_KEY") == OTHER
        assert OTHER not in out.out + out.err

        # Removing names the env var and is idempotent.
        assert main(["keys", "remove", "openai"]) == 0
        out = capsys.readouterr()
        assert "Removed OPENAI_API_KEY" in out.out and key_store.load("OPENAI_API_KEY") is None
        assert main(["keys", "remove", "openai"]) == 1
        assert "No saved key for OPENAI_API_KEY" in capsys.readouterr().out

        # Bad input saves nothing and never echoes anything.
        assert main(["keys", "set", "no-such-vendor", "--stdin"]) == 2
        err = capsys.readouterr().err
        assert "unknown key name" in err
        monkeypatch.setattr(sys, "stdin", io.StringIO("\n"))
        assert main(["keys", "set", "openai", "--stdin"]) == 2
        assert "empty" in capsys.readouterr().err
    finally:
        key_store.delete("OPENAI_API_KEY")
        key_store.delete("MY_OPENAI_KEY")


@pytest.mark.skipif(sys.platform == "win32", reason="checks Windows-only wording refusal off Windows")
def test_keys_cli_is_windows_only(capsys):
    assert main(["keys", "list"]) == 2
    assert "only available on Windows" in capsys.readouterr().err


@pytest.mark.skipif(sys.platform != "win32", reason="Windows Credential Manager")
def test_doctor_and_notes_see_a_saved_key(monkeypatch, capsys):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    key_store.delete("OPENAI_API_KEY")
    try:
        # Without a saved key, doctor's note points at the save command.
        note = doctor_notes(Config(provider="fake:demo", decider="openai:gpt-6-luna"))[0]
        assert "freefall keys set OPENAI_API_KEY" in note and KEY not in note
        key_store.save("OPENAI_API_KEY", KEY)
        assert doctor_notes(Config(provider="fake:demo", decider="openai:gpt-6-luna")) == []
        notes = selected_key_report(Config(provider="openai:gpt-6-luna", decider="local"), None, None)
        assert "available here (from Windows Credential Manager)" in notes[0]
        assert KEY not in "\n".join(notes)
    finally:
        key_store.delete("OPENAI_API_KEY")
