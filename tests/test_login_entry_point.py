"""``hermes proton login``, the plugin's own door into the same sign-in.

The library's CLI has its own cover; this is the entry point the README sends
people to, and it carries its own copy of the verification flow. Both open
reports of a refused login came through a terminal, so this one is worth its
own tests.
"""

from __future__ import annotations

import argparse
import importlib.util
import os
import sys
import tempfile
import time
from pathlib import Path

import pytest

from protonlite.accounts import ROOT_ENV

# Hermes loads the plugin's __init__.py by path rather than as a package, and the
# repository root is the package itself, so the tests load it the same way.
_spec = importlib.util.spec_from_file_location(
    "hermes_proton_entry", Path(__file__).resolve().parents[1] / "__init__.py"
)
entry = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(entry)

INFO = ("POST", "/auth/v4/info")
AUTH = ("POST", "/auth/v4")


class _Stdin:
    def __init__(self, tty: bool) -> None:
        self._tty = tty

    def isatty(self) -> bool:
        return self._tty


@pytest.fixture
def store_root():
    holder = tempfile.TemporaryDirectory()
    saved = os.environ.get(ROOT_ENV)
    os.environ[ROOT_ENV] = holder.name
    yield Path(holder.name)
    if saved is None:
        os.environ.pop(ROOT_ENV, None)
    else:
        os.environ[ROOT_ENV] = saved
    holder.cleanup()


def _login(monkeypatch, answers, *, tty=True, token=""):
    asked = []

    def fake_input(prompt=""):
        asked.append(prompt)
        return answers.pop(0) if answers else ""

    monkeypatch.setattr("builtins.input", fake_input)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "pw")
    monkeypatch.setattr(sys, "stdin", _Stdin(tty))
    args = argparse.Namespace(
        proton_command="login", user="me@proton.me", account="",
        verification_token=token, totp_code="",
    )
    return entry._handle_cli(args), asked


def _auth_posts(server):
    return [item for item in server.log if item[:2] == AUTH]


def test_the_check_is_settled_on_one_handshake(
    make_server, monkeypatch, store_root, capsys
):
    server = make_server(bind_tokens=True)
    status, _ = _login(monkeypatch, ["", server.totp_code])
    assert status == 0
    assert "logged in as me@proton.me" in capsys.readouterr().out
    # The restart both reports describe would ask for a second handshake and
    # present the token in one it was not issued for.
    assert server.srp_sessions == 1
    assert server.accepted == ["tok-1"]


def test_it_stops_asking_when_proton_keeps_refusing(
    make_server, monkeypatch, store_root, capsys
):
    server = make_server(reject_always=True)
    rounds = {"n": 0}

    def answer(prompt=""):
        if prompt.startswith("Press Enter"):
            rounds["n"] += 1
            assert rounds["n"] <= 4, "the login never stopped asking"
        return ""

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "pw")
    monkeypatch.setattr(sys, "stdin", _Stdin(True))
    args = argparse.Namespace(
        proton_command="login", user="me@proton.me", account="",
        verification_token="", totp_code="",
    )
    assert entry._handle_cli(args) == 1
    assert "did not accept" in capsys.readouterr().out
    assert len(_auth_posts(server)) <= 4


def test_the_deadline_reaches_the_reader(
    make_server, monkeypatch, store_root, capsys
):
    server = make_server(bind_tokens=True, expires_in=90)
    status, _ = _login(monkeypatch, ["", server.totp_code])
    assert status == 0
    assert "expires in about" in capsys.readouterr().out.lower()


def test_a_check_completed_too_late_is_named(
    make_server, monkeypatch, store_root, capsys
):
    server = make_server(bind_tokens=True, expires_in=1)

    def answer(prompt=""):
        if prompt.startswith("Press Enter"):
            # Slower than Proton's window, which is what a reader opening the
            # page on another machine runs into.
            time.sleep(1.1)
        return server.totp_code

    monkeypatch.setattr("builtins.input", answer)
    monkeypatch.setattr("getpass.getpass", lambda prompt="": "pw")
    monkeypatch.setattr(sys, "stdin", _Stdin(True))
    args = argparse.Namespace(
        proton_command="login", user="me@proton.me", account="",
        verification_token="", totp_code="",
    )
    assert entry._handle_cli(args) == 1
    assert "expired" in capsys.readouterr().out.lower()
    assert server.accepted == []


def test_without_a_terminal_it_prints_the_token_and_stops(
    make_server, monkeypatch, store_root, capsys
):
    server = make_server(bind_tokens=True)
    status, asked = _login(monkeypatch, [], tty=False)
    assert status == 1
    out = capsys.readouterr().out
    assert "--verification-token tok-1" in out
    assert asked == []
    assert len(_auth_posts(server)) == 1
