#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import json
import shutil
import tempfile
from dataclasses import asdict, dataclass
from pathlib import Path

from . import archive, checkout
from .archive import Manifest
from .checkout import Which
from .errors import MoveError
from .gitstate import GitState, inspect, normalize_origin
from .paths import project_name
from .store import Session
from .transcript import relocate


@dataclass(frozen=True)
class Received:
    cwd: str
    transcript: str
    worktree_created: bool = False
    cloned: bool = False

    def to_json(self) -> str:
        return json.dumps(asdict(self))


def refuse_existing(projects: Path, session_id: str) -> None:
    existing = sorted(projects.glob(f"*/{session_id}.jsonl"))
    if existing:
        raise MoveError(f"session {session_id} is already here: {existing[0]}")


def place(manifest: Manifest, staging: Path, cwd: Path, projects: Path) -> Path:
    refuse_existing(projects, manifest.session_id)
    destination = Session(manifest.session_id, projects / project_name(cwd))
    data = relocate(
        (staging / archive.TRANSCRIPT).read_bytes(),
        Path(manifest.source_artifacts),
        destination.artifacts,
        manifest.source_cwd,
        cwd,
    )
    if destination.artifacts.exists():
        raise MoveError(f"{destination.artifacts} is already here")
    destination.project_dir.mkdir(parents=True, exist_ok=True)
    try:
        if (staging / archive.ARTIFACTS).is_dir():
            shutil.copytree(staging / archive.ARTIFACTS, destination.artifacts)
        destination.transcript.write_bytes(data)
    except BaseException:
        shutil.rmtree(destination.artifacts, ignore_errors=True)
        destination.transcript.unlink(missing_ok=True)
        raise
    return destination.transcript


def checkout_root(base: Path, state: GitState) -> str:
    here = inspect(str(base))
    if here is None:
        raise MoveError(f"{base} is not a git checkout")
    wanted = set(state.remotes) | ({normalize_origin(state.origin)} if state.origin else set())
    if wanted and not wanted & set(here.remotes):
        raise MoveError(f"{base} is not a checkout of {', '.join(sorted(wanted))}")
    if not wanted and base.resolve() != Path(here.top).resolve():
        raise MoveError(
            f"{base} is inside the checkout {here.top}, and the session's repository has no "
            "remote to tell whether it is the same one: give the checkout's own path"
        )
    return here.root


def receive(
    archive_path: Path,
    config: Path,
    root: Path | None = None,
    clone: bool = False,
    which: Which = shutil.which,
) -> Received:
    projects = config / "projects"
    staging = Path(tempfile.mkdtemp(prefix="resumove-receive-"))
    try:
        manifest = archive.extract(archive_path, staging)
        refuse_existing(projects, manifest.session_id)
        state = GitState.from_dict(manifest.git) if manifest.git else None
        cloned = created = False
        if state is None:
            cwd = (root or Path(manifest.source_cwd)).expanduser()
            if not cwd.is_dir():
                raise MoveError(f"no folder {cwd} here: give the folder to resume from")
        else:
            base = (root or Path(state.root)).expanduser()
            if not base.exists():
                if not clone:
                    raise MoveError(f"no checkout at {base}: give the path to one, or clone it")
                checkout.clone(state, base)
                cloned = True
            payload = staging / archive.PAYLOAD
            cwd, created = checkout.prepare(
                checkout_root(base, state), state, payload, manifest.payload, which
            )
        cwd = cwd.resolve()
        placed = place(manifest, staging, cwd, projects)
        return Received(str(cwd), str(placed), created, cloned)
    finally:
        shutil.rmtree(staging, ignore_errors=True)
