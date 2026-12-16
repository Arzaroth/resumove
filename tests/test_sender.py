#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import json
import sys
from pathlib import Path

import pytest

from resumove import __version__, sender
from resumove.cli import main, report_sent
from resumove.errors import MoveError
from resumove.paths import project_name
from resumove.receiver import Received
from resumove.sender import Remote, SendOptions
from resumove.shell import SshShell
from tests.gitrepo import commit, git, isolated_git, origin_and_clone  # noqa: F401

from .conftest import SESSION_ID, fake_process, register

pytestmark = pytest.mark.usefixtures("tools", "isolated_git")


class Box:
    def __init__(self, tmp_path: Path, tools: Path, monkeypatch: pytest.MonkeyPatch) -> None:
        self.tmp = tmp_path
        self.config = tmp_path / "here"
        (self.config / "projects").mkdir(parents=True)
        (self.config / "sessions").mkdir()
        self.remote_config = tmp_path / "there"
        (self.remote_config / "projects").mkdir(parents=True)
        self.proc = tmp_path / "proc"
        self.proc.mkdir()
        self.tools = tools
        self.install_resumove()
        monkeypatch.setattr(sender, "RECEIVES_SINCE", (0, 1, 0))
        monkeypatch.setenv("HOME", str(tmp_path / "home"))
        monkeypatch.setenv("CLAUDE_CONFIG_DIR", str(self.config))

    def install_resumove(self, script: str | None = None) -> None:
        tool = self.tools / "resumove"
        here = f"CLAUDE_CONFIG_DIR={self.remote_config} exec {sys.executable} -m resumove"
        tool.write_text(script or f'#!/bin/sh\n{here} "$@"\n')
        tool.chmod(0o755)

    def session(self, cwd: Path, branch: str | None = None) -> Path:
        project = self.config / "projects" / project_name(cwd)
        project.mkdir(parents=True, exist_ok=True)
        artifact = project / SESSION_ID / "tool-results" / "r.txt"
        artifact.parent.mkdir(parents=True)
        artifact.write_text("result")
        entries = [
            {"type": "user", "cwd": str(cwd), "gitBranch": branch or ""},
            {"type": "tool", "path": str(artifact)},
        ]
        transcript = project / f"{SESSION_ID}.jsonl"
        transcript.write_text("".join(json.dumps(e, separators=(",", ":")) + "\n" for e in entries))
        return transcript

    def send(self, remote: Remote, options: SendOptions | None = None) -> sender.SendResult:
        return sender.send(
            self.config, SESSION_ID, remote, options or SendOptions(), proc_root=self.proc
        )

    def placed(self, cwd: Path) -> Path:
        return self.remote_config / "projects" / project_name(cwd) / f"{SESSION_ID}.jsonl"


@pytest.fixture
def box(tmp_path: Path, tools: Path, monkeypatch: pytest.MonkeyPatch) -> Box:
    return Box(tmp_path, tools, monkeypatch)


def test_send_moves_a_session_outside_git(box: Box) -> None:
    plain = box.tmp / "plain"
    plain.mkdir()
    transcript = box.session(plain)
    result = box.send(Remote("box"))
    assert result.removed and result.transport == "wyrm" and result.warnings == []
    assert result.received.cwd == str(plain)
    assert not transcript.exists() and not transcript.parent.exists()
    placed = box.placed(plain)
    assert (placed.with_suffix("") / "tool-results" / "r.txt").read_text() == "result"
    assert str(placed.with_suffix("")) in placed.read_text()
    assert list((box.tmp / "home" / ".cache" / "resumove" / "incoming").iterdir()) == []


def test_send_copy_keeps_the_session(box: Box) -> None:
    plain = box.tmp / "plain"
    plain.mkdir()
    transcript = box.session(plain)
    target = box.tmp / "there-dir"
    target.mkdir()
    result = box.send(Remote("box", str(target)), SendOptions(copy=True, transport="ssh"))
    assert not result.removed and result.transport == "ssh" and transcript.exists()
    assert box.placed(target).exists()


def test_send_refuses_unpushed_work_without_dirty(box: Box) -> None:
    _, local = origin_and_clone(box.tmp / "local")
    commit(local, "later.txt")
    box.session(local, branch="main")
    with pytest.raises(MoveError, match="1 unpushed commits: push them, or send with --dirty"):
        box.send(Remote("box"))
    (local / "README").write_text("edit")
    with pytest.raises(MoveError, match="1 unpushed commits and uncommitted changes"):
        box.send(Remote("box"))


def test_send_dirty_work_into_another_checkout(box: Box) -> None:
    origin, local = origin_and_clone(box.tmp / "local")
    remote = box.tmp / "remote" / "app"
    git(box.tmp, "clone", "-q", str(origin), str(remote))
    git(local, "checkout", "-q", "-b", "topic")
    commit(local, "topic.txt", "work")
    (local / "README").write_text("edit")
    box.session(local, branch="topic")
    result = box.send(Remote("box", str(remote)), SendOptions(dirty=True))
    target = remote.parent / "app.worktrees" / "topic"
    assert result.received.cwd == str(target) and result.received.worktree_created
    assert (target / "topic.txt").read_text() == "work"
    assert (target / "README").read_text() == "edit"


def test_send_clones_a_missing_checkout(box: Box) -> None:
    _, local = origin_and_clone(box.tmp / "local")
    box.session(local, branch="main")
    fresh = box.tmp / "remote" / "fresh"
    with pytest.raises(MoveError, match="resumove receive failed: .*no checkout at"):
        box.send(Remote("box", str(fresh)))
    assert box.send(Remote("box", str(fresh)), SendOptions(clone=True)).received.cloned


def test_send_refuses_an_open_session(box: Box) -> None:
    box.session(box.tmp)
    fake_process(box.proc, 4242, 99)
    register(box.config, 4242, procStart=99)
    with pytest.raises(MoveError, match="open in a running claude"):
        box.send(Remote("box"))


def test_send_needs_a_recorded_directory(box: Box) -> None:
    project = box.config / "projects" / "-x"
    project.mkdir()
    (project / f"{SESSION_ID}.jsonl").write_text('{"type":"user"}\n')
    with pytest.raises(MoveError, match="records no working directory"):
        box.send(Remote("box"))


@pytest.mark.parametrize(
    ("script", "message"),
    [
        ("#!/bin/sh\nexit 127\n", "resumove is not installed there"),
        ("#!/bin/sh\necho resumove 0.0.9\n", r"resumove 0.0.9 cannot receive, upgrade it to 0.1.0"),
    ],
)
def test_send_needs_a_recent_resumove_there(box: Box, script: str, message: str) -> None:
    box.session(box.tmp)
    box.install_resumove(script)
    with pytest.raises(MoveError, match=message):
        box.send(Remote("box"))


def test_send_keeps_the_session_when_receive_fails(box: Box) -> None:
    transcript = box.session(box.tmp)
    (box.remote_config / "projects" / "-x").mkdir()
    (box.remote_config / "projects" / "-x" / f"{SESSION_ID}.jsonl").write_text("{}\n")
    with pytest.raises(MoveError, match="box: resumove receive failed: .*already here"):
        box.send(Remote("box"))
    assert transcript.exists()


def test_parse_received() -> None:
    received = Received("/c", "/c/t.jsonl", True, False)
    assert sender.parse_received(f"noise\n{received.to_json()}\n") == received
    with pytest.raises(MoveError, match="printed no result: nothing"):
        sender.parse_received('nothing\n{"transcript": "x", "bogus": 1}\n[1]')


@pytest.mark.parametrize(
    ("target", "remote"),
    [
        ("box:", Remote("box")),
        ("me@box:/srv/app", Remote("me@box", "/srv/app")),
        ("box:~/app", Remote("box", "~/app")),
        ("./box:x", None),
        ("/tmp/a:b", None),
        (":x", None),
        ("plain", None),
    ],
)
def test_parse_remote(target: str, remote: Remote | None) -> None:
    assert sender.parse_remote(target) == remote


def test_remote_prints_like_its_target() -> None:
    assert str(Remote("box")) == "box:" and str(Remote("box", "/a")) == "box:/a"


def test_receive_command() -> None:
    assert sender.receive_command("/in/a b", Remote("box"), False) == "resumove receive '/in/a b'"
    assert (
        sender.receive_command("/in/a", Remote("box", "~/x"), True)
        == "resumove receive /in/a --root '~/x' --clone"
    )


def test_send_connects_with_ssh_by_default(box: Box, monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[str] = []

    def connect(host: str) -> SshShell:
        seen.append(host)
        return SshShell(host)

    box.session(box.tmp)
    sender.send(box.config, SESSION_ID, Remote("box"), SendOptions(), connect=connect)
    assert seen == ["box"]


def test_cli_sends(box: Box, capsys: pytest.CaptureFixture[str]) -> None:
    box.session(box.tmp)
    assert main([SESSION_ID, "box:", "--transport", "ssh"]) == 0
    out = capsys.readouterr().out
    assert out.startswith(f"moved {SESSION_ID}\n") and "  over ssh\n" in out
    assert f"resume with: ssh -t box 'cd {box.tmp} && claude --resume {SESSION_ID}'" in out
    assert main([SESSION_ID, "box:"]) == 1
    assert "no session" in capsys.readouterr().err


def test_cli_refuses_remote_flags_for_a_local_target(capsys: pytest.CaptureFixture[str]) -> None:
    with pytest.raises(SystemExit) as exit_info:
        main([SESSION_ID, "/tmp", "--copy"])
    assert exit_info.value.code == 2
    assert "need a HOST:[DIR] target" in capsys.readouterr().err


def test_report_sent_details(box: Box) -> None:
    box.session(box.tmp)
    result = box.send(Remote("box"), SendOptions(copy=True))
    result.received = Received("/there", "/t", worktree_created=True, cloned=True)
    result.warnings = ["wyrm: broke; trying the next transport"]
    text = report_sent(result, Remote("box"))
    assert text.startswith(f"copied {SESSION_ID}")
    assert "  to   box:/there (new worktree, cloned)" in text
    assert "note: wyrm: broke; trying the next transport" in text


def test_send_reports_an_unreachable_host(box: Box) -> None:
    box.session(box.tmp)
    (box.tmp / "spool" / "SSH_DOWN").touch()
    with pytest.raises(MoveError, match="cannot reach the host: ssh: connect to host"):
        box.send(Remote("box"))


def test_this_version_can_receive_from_itself() -> None:
    assert tuple(int(part) for part in __version__.split(".")) >= sender.RECEIVES_SINCE
