#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import shlex
import subprocess
from collections.abc import Callable
from dataclasses import dataclass
from typing import Protocol

from .errors import MoveError

Progress = Callable[[int, int], None]


@dataclass(frozen=True)
class Result:
    output: str
    code: int

    @property
    def ok(self) -> bool:
        return self.code == 0


class Shell(Protocol):
    def run(self, command: str, timeout: float | None = None) -> Result: ...

    def check(self, command: str, timeout: float | None = None) -> str: ...

    def upload(self, data: bytes, dest: str, progress: Progress | None = None) -> None: ...

    def sha256(self, path: str) -> str: ...


class SshShell:
    def __init__(self, host: str, timeout: float = 120) -> None:
        if not host or host.startswith("-"):
            raise MoveError(f"not a host: {host!r}")
        self.host = host
        self.timeout = timeout

    def _ssh(
        self, command: str, timeout: float | None, data: bytes | None = None
    ) -> subprocess.CompletedProcess[bytes]:
        try:
            return subprocess.run(
                ["ssh", self.host, command],
                input=data,
                stdin=subprocess.DEVNULL if data is None else None,
                capture_output=True,
                timeout=timeout,
                check=False,
            )
        except subprocess.TimeoutExpired:
            raise MoveError(f"{self.host}: remote command timed out: {command}") from None

    def run(self, command: str, timeout: float | None = None) -> Result:
        proc = self._ssh(command, self.timeout if timeout is None else timeout)
        return Result((proc.stdout + proc.stderr).decode(errors="replace"), proc.returncode)

    def check(self, command: str, timeout: float | None = None) -> str:
        result = self.run(command, timeout)
        if not result.ok:
            raise MoveError(
                f"{self.host}: `{command}` failed ({result.code}): {result.output.strip()}"
            )
        return result.output

    def upload(self, data: bytes, dest: str, progress: Progress | None = None) -> None:
        command = f"cat >{shlex.quote(dest)}"
        proc = self._ssh(command, None, data)
        if proc.returncode != 0:
            output = (proc.stdout + proc.stderr).decode(errors="replace").strip()
            raise MoveError(f"{self.host}: `{command}` failed ({proc.returncode}): {output}")
        if progress:
            progress(len(data), len(data))

    def sha256(self, path: str) -> str:
        quoted = shlex.quote(path)
        output = self.check(f"sha256sum {quoted} 2>/dev/null || shasum -a 256 {quoted}")
        return output.split()[0]
