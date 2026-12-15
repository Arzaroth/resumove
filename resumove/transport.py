#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import contextlib
import os
import queue
import re
import shlex
import shutil
import signal
import subprocess
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from .errors import MoveError
from .shell import Progress, Shell

DIRECT = "ssh"
CODE_TIMEOUT = 120.0
FINISH_TIMEOUT = 60.0
CODE = re.compile(r"\b(\d+-[A-Za-z0-9]+(?:-[A-Za-z0-9]+)+)\b")
PEER_TO_PEER = {
    "wyrm": (
        "wyrm send --hide-progress",
        "wyrm receive --hide-progress --accept-file -o {dest} {code}",
    ),
    "wormhole": (
        "wormhole send --hide-progress",
        "wormhole receive --hide-progress --accept-file -o {dest} {code}",
    ),
}

Which = Callable[[str], str | None]


@dataclass
class Transfer:
    used: str
    warnings: list[str] = field(default_factory=list)


def names(direct: str = DIRECT) -> tuple[str, ...]:
    return (*PEER_TO_PEER, direct)


def available(shell: Shell, which: Which = shutil.which, direct: str = DIRECT) -> list[str]:
    tools = [name for name in PEER_TO_PEER if which(name) and shell.run(f"command -v {name}").ok]
    return [*tools, direct]


def _read_code(name: str, proc: subprocess.Popen[str]) -> str:
    lines: queue.Queue[str | None] = queue.Queue()

    def pump() -> None:
        assert proc.stdout is not None
        for line in proc.stdout:
            lines.put(line)
        lines.put(None)

    threading.Thread(target=pump, daemon=True).start()
    deadline = time.monotonic() + CODE_TIMEOUT
    while True:
        try:
            line = lines.get(timeout=max(deadline - time.monotonic(), 0))
        except queue.Empty:
            raise MoveError(f"{name} send printed no code within {CODE_TIMEOUT:g}s") from None
        if line is None:
            raise MoveError(f"{name} send printed no code (exit {proc.wait()})")
        if match := CODE.search(line):
            return match.group(1)


def _peer_to_peer(name: str, local: Path, dest: str, shell: Shell, timeout: float) -> None:
    send, receive = PEER_TO_PEER[name]
    with subprocess.Popen(
        [*shlex.split(send), str(local)],
        stdin=subprocess.DEVNULL,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        text=True,
        start_new_session=True,
    ) as proc:
        try:
            code = _read_code(name, proc)
            shell.check(receive.format(dest=shlex.quote(dest), code=code), timeout=timeout)
            try:
                status = proc.wait(timeout=FINISH_TIMEOUT)
            except subprocess.TimeoutExpired:
                raise MoveError(f"{name} send did not finish after the transfer") from None
            if status != 0:
                raise MoveError(f"{name} send failed (exit {status})")
        finally:
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, signal.SIGKILL)


def send(
    local: Path,
    dest: str,
    shell: Shell,
    *,
    sha256: str,
    requested: str | None = None,
    which: Which = shutil.which,
    progress: Progress | None = None,
    timeout: float = 3600,
    direct: str = DIRECT,
) -> Transfer:
    offered = available(shell, which, direct)
    if requested and requested not in offered:
        raise MoveError(
            f"transport {requested} is not available on both sides "
            f"(available: {', '.join(offered)})"
        )
    order = [requested] if requested else offered
    transfer = Transfer(used="")
    for name in order:
        try:
            if name == direct:
                shell.upload(local.read_bytes(), dest, progress)
            else:
                _peer_to_peer(name, local, dest, shell, timeout)
            if shell.sha256(dest) != sha256:
                raise MoveError(f"the archive {name} delivered does not match")
        except MoveError as error:
            if requested:
                raise
            transfer.warnings.append(f"{name}: {error}; trying the next transport")
            continue
        transfer.used = name
        return transfer
    raise MoveError("; ".join(transfer.warnings))
