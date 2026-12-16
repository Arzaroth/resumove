#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

from pathlib import Path

import pytest

from resumove.errors import MoveError
from resumove.shell import SshShell

pytestmark = pytest.mark.usefixtures("tools")


def test_run_and_check(tmp_path: Path) -> None:
    shell = SshShell("box")
    assert shell.run("echo out; echo err >&2; exit 3").output == "out\nerr\n"
    assert not shell.run("exit 3").ok
    assert shell.check("printf hi") == "hi"
    with pytest.raises(MoveError, match=r"box: `exit 3` failed \(3\): "):
        shell.check("exit 3")


def test_upload_and_sha256(tmp_path: Path) -> None:
    shell = SshShell("box")
    seen: list[tuple[int, int]] = []
    shell.upload(b"data", str(tmp_path / "it"), lambda sent, total: seen.append((sent, total)))
    shell.upload(b"more", str(tmp_path / "quiet"))
    assert (tmp_path / "it").read_bytes() == b"data" and seen == [(4, 4)]
    assert shell.sha256(str(tmp_path / "it")).startswith("3a6eb079")
    with pytest.raises(MoveError, match=r"failed \(\d+\)"):
        shell.upload(b"x", str(tmp_path / "missing" / "it"))


def test_unreachable_host(tmp_path: Path) -> None:
    (tmp_path / "spool" / "SSH_DOWN").touch()
    result = SshShell("box").run("true")
    assert result.code == 255 and "Connection refused" in result.output


def test_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("SSH_SLEEPS", "1")
    with pytest.raises(MoveError, match="box: remote command timed out: true"):
        SshShell("box").run("true", timeout=0.2)


@pytest.mark.parametrize("host", ["", "-oProxyCommand=x"])
def test_refuses_option_like_hosts(host: str) -> None:
    with pytest.raises(MoveError, match="not a host"):
        SshShell(host)


def test_upload_has_no_time_limit(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("SSH_SLEEPS", "1")
    shell = SshShell("box", timeout=0.2)
    shell.upload(b"slow", str(tmp_path / "it"))
    assert (tmp_path / "it").read_bytes() == b"slow"


def test_remote_commands_do_not_read_the_terminal() -> None:
    assert SshShell("box").check("cat; echo done") == "done\n"
