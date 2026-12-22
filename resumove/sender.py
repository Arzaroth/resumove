#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import contextlib
import json
import re
import shlex
import shutil
import tempfile
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from . import archive, codex, gitstate, transport
from .archive import Manifest
from .codex import CodexSession
from .errors import MoveError
from .gitstate import GitState
from .receiver import Received
from .registry import PROC_ROOT, session_is_live
from .shell import Progress, Shell, SshShell
from .store import Session, find_session
from .transcript import recorded_branch, recorded_cwd

SSH_FAILED = 255
INCOMING = "$HOME/.cache/resumove/incoming"
RECEIVES_SINCE = (0, 2, 0)
RECEIVES_CODEX_SINCE = (0, 3, 0)
VERSION = re.compile(r"resumove (\d+)\.(\d+)\.(\d+)")


@dataclass(frozen=True)
class Remote:
    host: str
    path: str | None = None

    def __str__(self) -> str:
        return f"{self.host}:{self.path or ''}"


def parse_remote(target: str) -> Remote | None:
    host, sep, path = target.partition(":")
    if not sep or not host or "/" in host:
        return None
    return Remote(host, path or None)


@dataclass(frozen=True)
class SendOptions:
    dirty: bool = False
    copy: bool = False
    clone: bool = False
    transport: str | None = None


@dataclass(frozen=True)
class Prepared:
    session: Session | CodexSession
    state: GitState | None
    manifest: Manifest
    data: bytes


@dataclass
class SendResult:
    prepared: Prepared
    received: Received
    transport: str
    removed: bool
    warnings: list[str] = field(default_factory=list)


def git_state(cwd: str, branch: str | None, dirty: bool) -> GitState | None:
    state = gitstate.inspect(cwd, branch=branch)
    if state and (state.dirty or state.unpushed) and not dirty:
        changes = " and uncommitted changes" if state.dirty else ""
        raise MoveError(
            f"{state.top} has {state.unpushed} unpushed commits{changes}: "
            "push them, or send with --dirty to carry them"
        )
    return state


def prepare_codex(session: CodexSession, dirty: bool = False) -> Prepared:
    codex.refuse_open(session)
    session = session.pinned()
    cwd = codex.recorded_cwd(session.transcript)
    if cwd is None:
        raise MoveError(f"session {session.id} records no working directory")
    state = git_state(cwd, None, dirty)
    payload = gitstate.payload(state) if state and dirty else {}
    manifest = Manifest(
        session_id=session.id,
        source_cwd=cwd,
        source_artifacts="",
        transcript_sha256=archive.sha256(session.transcript.read_bytes()),
        git=state.as_dict() if state else None,
        payload=sorted(payload),
        codex=session.describe(),
    )
    companions = {agent: session.sessions / agent for agent in session.agents}
    data = archive.build(session.transcript, manifest, payload, companions)
    return Prepared(session, state, manifest, data)


def prepare(
    config: Path, session_id: str, dirty: bool = False, proc_root: Path = PROC_ROOT
) -> Prepared:
    session = find_session(config / "projects", session_id)
    if session_is_live(config / "sessions", session_id, proc_root):
        raise MoveError(f"session {session_id} is open in a running claude, quit it first")
    cwd = recorded_cwd(session.transcript)
    if cwd is None:
        raise MoveError(f"session {session_id} records no working directory")
    state = git_state(cwd, recorded_branch(session.transcript), dirty)
    payload = gitstate.payload(state) if state and dirty else {}
    manifest = Manifest(
        session_id=session_id,
        source_cwd=cwd,
        source_artifacts=str(session.artifacts),
        transcript_sha256=archive.sha256(session.transcript.read_bytes()),
        git=state.as_dict() if state else None,
        payload=sorted(payload),
    )
    return Prepared(session, state, manifest, archive.build(session.transcript, manifest, payload))


def remote_version(shell: Shell) -> tuple[int, ...] | None:
    result = shell.run("resumove --version")
    if result.code == SSH_FAILED:
        raise MoveError(f"cannot reach the host: {result.output.strip()}")
    match = VERSION.search(result.output) if result.ok else None
    return tuple(int(part) for part in match.groups()) if match else None


def parse_received(output: str) -> Received:
    for line in reversed(output.strip().splitlines()):
        try:
            data = json.loads(line)
        except ValueError:
            continue
        if isinstance(data, dict) and "transcript" in data:
            with contextlib.suppress(TypeError):
                return Received(**data)
    raise MoveError(f"resumove receive printed no result: {output.strip()}")


def receive_command(dest: str, remote: Remote, clone: bool) -> str:
    command = ["resumove", "receive", dest]
    if remote.path:
        command += ["--root", remote.path]
    if clone:
        command.append("--clone")
    return shlex.join(command)


def deliver(
    prepared: Prepared,
    remote: Remote,
    shell: Shell,
    options: SendOptions,
    which: transport.Which = shutil.which,
    progress: Progress | None = None,
) -> tuple[Received, transport.Transfer]:
    version = remote_version(shell)
    if version is None:
        raise MoveError(f"{remote.host}: resumove is not installed there, or not on ssh's PATH")
    since = RECEIVES_CODEX_SINCE if prepared.manifest.codex else RECEIVES_SINCE
    if version < since:
        found = ".".join(map(str, version))
        wanted = ".".join(map(str, since))
        raise MoveError(f"{remote.host}: resumove {found} cannot receive, upgrade it to {wanted}")
    incoming = shell.check(f'mkdir -p "{INCOMING}" && cd "{INCOMING}" && pwd').strip()
    dest = f"{incoming}/{prepared.manifest.session_id}.tar.xz"
    with tempfile.TemporaryDirectory() as scratch:
        local = Path(scratch, "session.tar.xz")
        local.write_bytes(prepared.data)
        try:
            sent = transport.send(
                local,
                dest,
                shell,
                sha256=archive.sha256(prepared.data),
                requested=options.transport,
                which=which,
                progress=progress,
            )
            result = shell.run(receive_command(dest, remote, options.clone), timeout=1800)
        finally:
            shell.run(f"rm -f {shlex.quote(dest)}")
    if not result.ok:
        raise MoveError(f"{remote.host}: resumove receive failed: {result.output.strip()}")
    return parse_received(result.output), sent


def finish(prepared: Prepared, copy: bool) -> tuple[bool, list[str]]:
    if copy:
        return False, []
    try:
        prepared.session.remove()
    except MoveError as error:
        return False, [f"it is on both machines now, the one here was kept: {error}"]
    return True, []


def send(
    config: Path,
    session_id: str,
    remote: Remote,
    options: SendOptions,
    *,
    connect: Callable[[str], Shell] = SshShell,
    which: transport.Which = shutil.which,
    proc_root: Path = PROC_ROOT,
    progress: Progress | None = None,
    codex_home: Path | None = None,
) -> SendResult:
    session = codex.find_session(codex_home, session_id) if codex_home else None
    if session:
        prepared = prepare_codex(session, options.dirty)
    else:
        prepared = prepare(config, session_id, options.dirty, proc_root)
    received, sent = deliver(prepared, remote, connect(remote.host), options, which, progress)
    removed, kept = finish(prepared, options.copy)
    return SendResult(prepared, received, sent.used, removed, [*sent.warnings, *kept])
