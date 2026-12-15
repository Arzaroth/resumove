#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import hashlib
import os

import pytest

from resumove import transport
from resumove.errors import MoveError
from resumove.shell import SshShell


@pytest.fixture
def shell(tools):
    return SshShell("box")


@pytest.fixture
def archive_file(tmp_path):
    path = tmp_path / "session.tar.xz"
    path.write_bytes(os.urandom(20_000))
    return path, hashlib.sha256(path.read_bytes()).hexdigest()


def send(shell, archive_file, tmp_path, **kwargs):
    path, digest = archive_file
    dest = tmp_path / "out" / "a.tar.xz"
    dest.parent.mkdir(exist_ok=True)
    result = transport.send(path, str(dest), shell, sha256=digest, **kwargs)
    return result, dest


def test_prefers_wyrm(shell, archive_file, tmp_path):
    result, dest = send(shell, archive_file, tmp_path)
    assert result.used == "wyrm" and result.warnings == []
    assert dest.read_bytes() == archive_file[0].read_bytes()


def test_without_tools_uses_ssh(shell, archive_file, tmp_path):
    seen = []
    result, dest = send(
        shell, archive_file, tmp_path, which=lambda name: None, progress=lambda *a: seen.append(a)
    )
    assert result.used == "ssh" and seen and dest.read_bytes() == archive_file[0].read_bytes()


def test_falls_back_when_a_peer_to_peer_transfer_fails(shell, archive_file, tmp_path):
    (tmp_path / "spool" / "FAIL_RECEIVE").touch()
    result, dest = send(shell, archive_file, tmp_path)
    assert result.used == "ssh"
    assert [w.split(":")[0] for w in result.warnings] == ["wyrm", "wormhole"]
    assert "receive broke" in result.warnings[0]


def test_falls_back_on_a_corrupt_delivery(shell, archive_file, tmp_path):
    (tmp_path / "spool" / "CORRUPT").touch()
    result, _ = send(shell, archive_file, tmp_path)
    assert result.used == "ssh" and "does not match" in result.warnings[0]


@pytest.mark.parametrize(
    ("variable", "message"), [("FAIL_SEND_CODE", "printed no code"), ("SEND_EXIT", "failed")]
)
def test_forced_transport_does_not_fall_back(
    shell, archive_file, tmp_path, monkeypatch, variable, message
):
    monkeypatch.setenv(variable, "1")
    with pytest.raises(MoveError, match=f"wormhole send {message}"):
        send(shell, archive_file, tmp_path, requested="wormhole")


def test_forced_transport_must_exist(shell, archive_file, tmp_path):
    with pytest.raises(
        MoveError, match=r"transport wyrm is not available on both sides \(available: ssh\)"
    ):
        send(shell, archive_file, tmp_path, requested="wyrm", which=lambda name: None)


def test_every_transport_failing(shell, archive_file, tmp_path):
    path, digest = archive_file
    with pytest.raises(MoveError, match="ssh: "):
        transport.send(
            path, str(tmp_path / "missing" / "a"), shell, sha256=digest, which=lambda name: None
        )


def test_a_failed_receive_stops_the_local_sender(shell, archive_file, tmp_path, monkeypatch):
    (tmp_path / "spool" / "FAIL_RECEIVE").touch()
    monkeypatch.setenv("SEND_WAITS", "1")
    with pytest.raises(MoveError, match="receive broke"):
        send(shell, archive_file, tmp_path, requested="wyrm")


def test_names_and_another_direct_transport(shell, archive_file, tmp_path):
    assert transport.names() == ("wyrm", "wormhole", "ssh")
    assert transport.names("channel")[-1] == "channel"
    result, _ = send(shell, archive_file, tmp_path, which=lambda name: None, direct="channel")
    assert result.used == "channel"


def test_a_sender_that_never_prints_a_code(shell, archive_file, tmp_path, monkeypatch):
    monkeypatch.setattr(transport, "CODE_TIMEOUT", 0.3)
    monkeypatch.setenv("SEND_STALLS", "1")
    with pytest.raises(MoveError, match="wyrm send printed no code within 0.3s"):
        send(shell, archive_file, tmp_path, requested="wyrm")


def test_a_sender_that_does_not_exit_after_the_transfer(shell, archive_file, tmp_path, monkeypatch):
    monkeypatch.setattr(transport, "FINISH_TIMEOUT", 0.3)
    monkeypatch.setenv("SEND_WAITS", "1")
    with pytest.raises(MoveError, match="wyrm send did not finish after the transfer"):
        send(shell, archive_file, tmp_path, requested="wyrm")
