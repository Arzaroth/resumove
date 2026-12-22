#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import argparse
import os
import shlex
import sys
from collections.abc import Sequence
from pathlib import Path

from . import __version__, codex
from .errors import MoveError
from .mover import (
    CodexMovePlan,
    MovePlan,
    execute,
    execute_codex,
    plan_codex_move,
    plan_move,
)
from .paths import config_dir
from .receiver import receive
from .sender import Remote, SendOptions, SendResult, parse_remote, send
from .transport import names as transport_names

PROG = "resumove"


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=PROG,
        description="Move a Claude Code or Codex conversation so it resumes from a new folder.",
    )
    parser.add_argument("session_id", help="id of the conversation to move")
    parser.add_argument(
        "target",
        help="folder to resume the conversation from, or HOST:[DIR] on another machine "
        "(DIR defaults to the same path there)",
    )
    remote = parser.add_argument_group("to another machine (HOST:[DIR])")
    remote.add_argument(
        "--dirty", action="store_true", help="carry unpushed commits and uncommitted changes"
    )
    remote.add_argument("--copy", action="store_true", help="keep the conversation here too")
    remote.add_argument("--clone", action="store_true", help="clone origin there if DIR is missing")
    remote.add_argument(
        "--transport",
        choices=transport_names(),
        help="force a transport (default: the fastest both sides have)",
    )
    parser.add_argument("--version", action="version", version=f"%(prog)s {__version__}")
    return parser


def build_receive_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog=f"{PROG} receive",
        description="Unpack a session archive sent by `resumove ID HOST:` (run over ssh).",
    )
    parser.add_argument("archive", type=Path, help="the session archive")
    parser.add_argument("--root", type=Path, help="checkout (or folder) to resume the session in")
    parser.add_argument("--clone", action="store_true", help="clone origin at the root if missing")
    return parser


def resume_command(session_id: str, is_codex: bool) -> str:
    return f"codex resume {session_id}" if is_codex else f"claude --resume {session_id}"


def report(plan: MovePlan | CodexMovePlan) -> str:
    is_codex = isinstance(plan, CodexMovePlan)
    origin = plan.old_cwd if is_codex else plan.old_cwd or str(plan.source.project_dir)
    resume = resume_command(plan.source.id, is_codex)
    return (
        f"moved {plan.source.id}\n"
        f"  from {origin}\n"
        f"  to   {plan.target}\n"
        f"resume with: cd {shlex.quote(str(plan.target))} && {resume}"
    )


def report_sent(result: SendResult, remote: Remote) -> str:
    session_id = result.prepared.manifest.session_id
    received = result.received
    how = [] if not received.worktree_created else ["new worktree"]
    if received.cloned:
        how.append("cloned")
    detail = f" ({', '.join(how)})" if how else ""
    command = resume_command(session_id, result.prepared.manifest.codex is not None)
    resume = f"cd {shlex.quote(received.cwd)} && {command}"
    lines = [
        f"{'moved' if result.removed else 'copied'} {session_id}",
        f"  from {result.prepared.manifest.source_cwd}",
        f"  to   {remote.host}:{received.cwd}{detail}",
        f"  over {result.transport}",
        *(f"note: {warning}" for warning in result.warnings),
        f"resume with: ssh -t {shlex.quote(remote.host)} {shlex.quote(resume)}",
    ]
    return "\n".join(lines)


def main_receive(argv: Sequence[str]) -> int:
    args = build_receive_parser().parse_args(argv)
    try:
        received = receive(
            args.archive,
            config_dir(os.environ),
            args.root,
            args.clone,
            codex_home=codex.codex_home(os.environ),
        )
    except MoveError as error:
        print(f"{PROG}: {error}", file=sys.stderr)
        return 1
    print(received.to_json())
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    argv = sys.argv[1:] if argv is None else list(argv)
    if argv[:1] == ["receive"]:
        return main_receive(argv[1:])
    parser = build_parser()
    args = parser.parse_args(argv)
    remote = parse_remote(args.target)
    codex_home = codex.codex_home(os.environ)
    plan: MovePlan | CodexMovePlan
    try:
        if remote is not None:
            options = SendOptions(args.dirty, args.copy, args.clone, args.transport)
            result = send(
                config_dir(os.environ), args.session_id, remote, options, codex_home=codex_home
            )
            print(report_sent(result, remote))
            return 0
        if args.dirty or args.copy or args.clone or args.transport:
            parser.error("--dirty, --copy, --clone and --transport need a HOST:[DIR] target")
        if session := codex.find_session(codex_home, args.session_id):
            plan = plan_codex_move(session, Path(args.target))
            execute_codex(plan)
        else:
            plan = plan_move(config_dir(os.environ), args.session_id, Path(args.target))
            execute(plan)
    except MoveError as error:
        print(f"{PROG}: {error}", file=sys.stderr)
        return 1
    print(report(plan))
    return 0
