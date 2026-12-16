#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import subprocess
import tarfile
from collections.abc import Callable, Collection
from pathlib import Path

from .errors import MoveError
from .gitstate import GitState, git

Which = Callable[[str], str | None]


def _worktree_of(root: str, branch: str) -> str | None:
    current = None
    for line in git(root, "worktree", "list", "--porcelain").splitlines():
        if line.startswith("worktree "):
            current = line.removeprefix("worktree ")
        elif line == f"branch refs/heads/{branch}":
            return current
    return None


def _has_commit(root: str, sha: str) -> bool:
    probe = subprocess.run(
        ["git", "-C", root, "cat-file", "-e", f"{sha}^{{commit}}"], capture_output=True, check=False
    )
    return probe.returncode == 0


def _branch_tip(root: str, branch: str) -> str | None:
    probe = subprocess.run(
        ["git", "-C", root, "rev-parse", "--verify", "-q", f"refs/heads/{branch}"],
        capture_output=True,
        text=True,
        check=False,
    )
    return probe.stdout.strip() if probe.returncode == 0 else None


def _create_worktree(root: str, branch: str, head: str, which: Which) -> str:
    tip = _branch_tip(root, branch)
    if tip and tip != head:
        if subprocess.run(
            ["git", "-C", root, "merge-base", "--is-ancestor", tip, head], check=False
        ).returncode:
            raise MoveError(
                f"branch {branch} here is at {tip[:12]}, "
                f"which the session's {head[:12]} does not contain"
            )
        git(root, "branch", "-f", branch, head)
    if which("wt"):
        create = [] if tip else ["--create", "--base", head]
        result = subprocess.run(
            ["wt", "-C", root, "switch", *create, branch, "--no-cd", "--yes"],
            capture_output=True,
            text=True,
            check=False,
        )
        if result.returncode != 0:
            raise MoveError(
                f"wt switch {branch} failed: {(result.stderr or result.stdout).strip()}"
            )
    else:
        path = Path(root).parent / f"{Path(root).name}.worktrees" / branch
        new_branch = [] if tip else ["-b", branch]
        git(root, "worktree", "add", "-q", *new_branch, str(path), branch if tip else head)
    created = _worktree_of(root, branch)
    if created is None:
        raise MoveError(f"no worktree for {branch} after creating it")
    return created


def _fast_forward_root(root: str, branch: str, root_head: str, head: str) -> str:
    if subprocess.run(
        ["git", "-C", root, "merge-base", "--is-ancestor", root_head, head], check=False
    ).returncode:
        raise MoveError(
            f"{root} is on {branch} at {root_head[:12]}, "
            f"which the session's {head[:12]} does not contain"
        )
    if git(root, "status", "--porcelain", "--untracked-files=no").strip():
        raise MoveError(
            f"{root} is behind the session on {branch} and has local changes: commit or stash them"
        )
    git(root, "merge", "-q", "--ff-only", head)
    return head


def checkout(root: str, state: GitState, bundle: Path | None, which: Which) -> tuple[str, bool]:
    subprocess.run(["git", "-C", root, "fetch", "-q", "origin"], capture_output=True, check=False)
    if bundle is not None:
        git(root, "fetch", "-q", str(bundle), state.ref)
    if not _has_commit(root, state.head):
        raise MoveError(
            f"this checkout lacks commit {state.head[:12]}: push it, or send with --dirty"
        )
    root_head = git(root, "rev-parse", "HEAD").strip()
    root_branch = git(root, "branch", "--show-current").strip() or None
    if (
        state.branch is not None
        and not state.linked
        and state.branch == root_branch
        and root_head != state.head
    ):
        root_head = _fast_forward_root(root, root_branch, root_head, state.head)
    if state.branch is None or (
        not state.linked and state.branch == root_branch and root_head == state.head
    ):
        if root_head != state.head:
            raise MoveError(
                f"{root} is at {root_head[:12]}, the session ran at {state.head[:12]} (detached)"
            )
        return root, False
    existing = _worktree_of(root, state.branch)
    if existing:
        if git(existing, "rev-parse", "HEAD").strip() != state.head:
            raise MoveError(
                f"the worktree for {state.branch} at {existing} is not at {state.head[:12]}"
            )
        return existing, False
    return _create_worktree(root, state.branch, state.head, which), True


def _untracked_members(target: str, archive: Path) -> list[tarfile.TarInfo]:
    with tarfile.open(archive) as tar:
        members = tar.getmembers()
    clashes = [member.name for member in members if Path(target, member.name).exists()]
    if clashes:
        raise MoveError(f"untracked files already exist in {target}: {', '.join(clashes)}")
    try:
        return [tarfile.data_filter(member, target) for member in members]
    except tarfile.FilterError as error:
        raise MoveError(f"refusing the session's untracked files: {error}") from None


def apply_payload(target: str, payload: Path, names: Collection[str]) -> None:
    if ("diff" in names or "untracked" in names) and git(target, "status", "--porcelain").strip():
        raise MoveError(
            f"{target} has local changes: the session's uncommitted work would mix with them"
        )
    if "untracked" in names:
        _untracked_members(target, payload / "untracked")
    if "diff" in names:
        git(target, "apply", "--check", "--binary", str(payload / "diff"))
        git(target, "apply", "--binary", str(payload / "diff"))
    if "untracked" in names:
        with tarfile.open(payload / "untracked") as tar:
            tar.extractall(target, filter="data")


def prepare(
    root: str, state: GitState, payload: Path, names: Collection[str], which: Which
) -> tuple[Path, bool]:
    bundle = payload / "bundle" if "bundle" in names else None
    target, created = checkout(root, state, bundle, which)
    apply_payload(target, payload, names)
    cwd = Path(target, state.relative_cwd)
    cwd.mkdir(parents=True, exist_ok=True)
    return cwd, created


def clone(state: GitState, target: Path) -> str:
    if state.origin is None:
        raise MoveError("cloning needs a session that ran in a checkout with an origin")
    if target.exists():
        raise MoveError(f"cannot clone into {target}: it already exists")
    target.parent.mkdir(parents=True, exist_ok=True)
    git(target.parent, "clone", "-q", state.origin, str(target))
    return str(target.resolve())
