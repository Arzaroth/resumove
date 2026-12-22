#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import json
import runpy
import sys
from pathlib import Path

import pytest

from resumove import __version__, codex
from resumove.archive import Manifest, build, sha256
from resumove.cli import main, report
from resumove.mover import MovePlan
from resumove.store import Session

from .codexhome import CODEX_ID, CodexHome
from .conftest import OLD_CWD, SESSION_ID, make_session


@pytest.fixture(autouse=True)
def isolated_config(config: Path, tmp_path: Path, monkeypatch) -> None:
    monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(config))
    monkeypatch.setenv("CODEX_HOME", str(tmp_path / "codex"))


def test_main_moves_session(config: Path, target: Path, capsys) -> None:
    make_session(config)
    assert main([SESSION_ID, str(target)]) == 0
    out = capsys.readouterr().out
    assert f"from {OLD_CWD}" in out
    assert f"claude --resume {SESSION_ID}" in out


def test_main_moves_a_codex_session(target: Path, tmp_path: Path, capsys) -> None:
    home = CodexHome(tmp_path / "codex")
    home.session("/old")
    assert main([CODEX_ID, str(target)]) == 0
    out = capsys.readouterr().out
    assert "from /old" in out and f"codex resume {CODEX_ID}" in out
    assert codex.recorded_cwd(home.file(CODEX_ID)) == str(target)


def test_main_reports_errors(capsys, target: Path) -> None:
    assert main([SESSION_ID, str(target)]) == 1
    captured = capsys.readouterr()
    assert captured.out == ""
    assert captured.err.startswith("resumove: no session")


def test_main_requires_both_arguments(capsys) -> None:
    with pytest.raises(SystemExit) as caught:
        main([SESSION_ID])
    assert caught.value.code == 2
    assert "target" in capsys.readouterr().err


def test_version(capsys) -> None:
    with pytest.raises(SystemExit) as caught:
        main(["--version"])
    assert caught.value.code == 0
    assert capsys.readouterr().out.strip() == f"resumove {__version__}"


def test_report_quotes_target_and_falls_back_to_project_dir() -> None:
    plan = MovePlan(
        source=Session(SESSION_ID, Path("/p/-old")),
        destination=Session(SESSION_ID, Path("/p/-new-dir")),
        target=Path("/new dir"),
        old_cwd=None,
    )
    assert report(plan) == (
        f"moved {SESSION_ID}\n"
        "  from /p/-old\n"
        "  to   /new dir\n"
        f"resume with: cd '/new dir' && claude --resume {SESSION_ID}"
    )


def test_module_entry_point(monkeypatch, capsys) -> None:
    monkeypatch.setattr(sys, "argv", ["resumove", "--version"])
    with pytest.raises(SystemExit) as caught:
        runpy.run_module("resumove", run_name="__main__")
    assert caught.value.code == 0
    assert __version__ in capsys.readouterr().out


def test_main_receive(config: Path, tmp_path: Path, capsys) -> None:
    project_dir = make_session(config, cwd=str(tmp_path))
    transcript = project_dir / f"{SESSION_ID}.jsonl"
    manifest = Manifest(
        SESSION_ID, str(tmp_path), str(project_dir / SESSION_ID), sha256(transcript.read_bytes())
    )
    sent = tmp_path / "sent.tar.xz"
    sent.write_bytes(build(transcript, manifest, {}))
    assert main(["receive", str(sent)]) == 1
    assert "is already here" in capsys.readouterr().err
    transcript.unlink()
    target = tmp_path / "there"
    target.mkdir()
    assert main(["receive", str(sent), "--root", str(target)]) == 0
    assert json.loads(capsys.readouterr().out)["cwd"] == str(target)
