#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import io
import json
import os
import shutil
import tarfile
import tempfile
from pathlib import Path

import pytest

from resumove import archive, checkout, codex, gitstate, receiver, sender
from resumove.archive import Manifest
from resumove.errors import MoveError
from resumove.paths import project_name
from resumove.receiver import receive
from tests.fakes import WT
from tests.gitrepo import commit, git, isolated_git, origin_and_clone  # noqa: F401

from .codexhome import AGENT_ID, CODEX_ID, CodexHome, rollout

pytestmark = pytest.mark.usefixtures("isolated_git")

SID = "33333333-3333-4333-8333-333333333333"


def no_wt(name: str) -> str | None:
    return None


class Setup:
    def __init__(self, tmp_path: Path) -> None:
        self.tmp = tmp_path
        self.origin, self.local = origin_and_clone(tmp_path / "local")
        self.remote = tmp_path / "remote" / "app"
        git(tmp_path, "clone", "-q", str(self.origin), str(self.remote))
        self.config = tmp_path / "claude"
        (self.config / "projects").mkdir(parents=True)

    def source(self, cwd: Path) -> Path:
        path = self.tmp / "src-claude" / "proj" / f"{SID}.jsonl"
        path.parent.mkdir(parents=True, exist_ok=True)
        artifacts = path.with_suffix("")
        records = [
            {"type": "user", "cwd": str(cwd), "message": "hello"},
            {"type": "user", "cwd": str(cwd), "message": f"see {artifacts}/tool-results/r.txt"},
        ]
        path.write_text("".join(json.dumps(r, separators=(",", ":")) + "\n" for r in records))
        (artifacts / "tool-results").mkdir(parents=True, exist_ok=True)
        (artifacts / "tool-results" / "r.txt").write_text("result")
        return path

    def archive(self, cwd: Path, *, dirty_ok: bool = True, branch: str | None = None) -> Path:
        transcript = self.source(cwd)
        state = gitstate.inspect(str(cwd), branch=branch)
        payload = gitstate.payload(state) if state and dirty_ok else {}
        manifest = Manifest(
            SID,
            str(cwd),
            str(transcript.with_suffix("")),
            archive.sha256(transcript.read_bytes()),
            git=state.as_dict() if state else None,
            payload=sorted(payload),
        )
        path = self.tmp / "incoming.tar.xz"
        path.write_bytes(archive.build(transcript, manifest, payload))
        return path

    def receive(
        self, path: Path, root: Path | None = None, clone: bool = False, which=no_wt
    ) -> receiver.Received:
        return receiver.receive(path, self.config, root=root, clone=clone, which=which)

    def placed(self, cwd: Path) -> Path:
        return self.config / "projects" / project_name(cwd.resolve()) / f"{SID}.jsonl"


@pytest.fixture
def setup(tmp_path: Path) -> Setup:
    return Setup(tmp_path)


def fake_wt(tmp_path: Path, script: str = WT):
    tool = tmp_path / "bin" / "wt"
    tool.parent.mkdir(exist_ok=True)
    tool.write_text(script)
    tool.chmod(0o755)
    os.environ["PATH"] = f"{tool.parent}:{os.environ['PATH']}"
    return lambda name: str(tool)


def make_feature(setup: Setup, name: str = "feature/x") -> Path:
    worktree = setup.local.parent / "app.worktrees" / name
    git(setup.local, "worktree", "add", "-q", "-b", name, str(worktree))
    commit(worktree, "feature.txt", "work")
    (worktree / "README").write_text("edited")
    (worktree / "notes").mkdir()
    (worktree / "notes" / "n.txt").write_text("untracked")
    return worktree


def test_receive_into_the_checkout_root(setup: Setup) -> None:
    result = setup.receive(setup.archive(setup.local), root=setup.remote)
    assert result.cwd == str(setup.remote) and not result.worktree_created and not result.cloned
    placed = Path(result.transcript)
    assert placed == setup.placed(setup.remote)
    text = placed.read_text()
    assert f'"cwd":"{setup.remote}"' in text and str(setup.local) not in text
    assert f"{placed.with_suffix('')}/tool-results/r.txt" in text
    assert (placed.with_suffix("") / "tool-results" / "r.txt").read_text() == "result"
    assert json.loads(result.to_json())["cwd"] == str(setup.remote)


def test_receive_defaults_to_the_same_checkout_path(setup: Setup) -> None:
    result = setup.receive(setup.archive(setup.local))
    assert result.cwd == str(setup.local)


def test_receive_from_a_subfolder_of_the_checkout(setup: Setup) -> None:
    (setup.local / "sub").mkdir()
    result = setup.receive(setup.archive(setup.local / "sub"), root=setup.remote / ".")
    assert result.cwd == str(setup.remote / "sub") and (setup.remote / "sub").is_dir()


@pytest.mark.parametrize("with_wt", [False, True])
def test_receive_unpushed_work_into_a_new_worktree(setup: Setup, with_wt: bool) -> None:
    worktree = make_feature(setup)
    which = fake_wt(setup.tmp) if with_wt else no_wt
    result = setup.receive(setup.archive(worktree / "notes"), root=setup.remote, which=which)
    target = setup.remote.parent / "app.worktrees" / "feature" / "x"
    assert result.worktree_created and result.cwd == str(target / "notes")
    assert (target / "feature.txt").read_text() == "work"
    assert (target / "README").read_text() == "edited"
    assert (target / "notes" / "n.txt").read_text() == "untracked"


def test_receive_through_a_linked_worktree_path(setup: Setup) -> None:
    linked = setup.remote.parent / "linked"
    git(setup.remote, "worktree", "add", "-q", "-b", "other", str(linked))
    result = setup.receive(setup.archive(setup.local), root=linked)
    assert result.cwd == str(setup.remote)


def test_receive_reuses_a_worktree_at_the_same_commit(setup: Setup) -> None:
    worktree = make_feature(setup)
    git(worktree, "checkout", "-q", "--", "README")
    (worktree / "notes" / "n.txt").unlink()
    git(worktree, "push", "-q", "origin", "feature/x")
    git(setup.remote, "fetch", "-q", "origin")
    existing = setup.remote.parent / "app.worktrees" / "feature" / "x"
    git(setup.remote, "worktree", "add", "-q", "-b", "feature/x", str(existing), "origin/feature/x")
    result = setup.receive(setup.archive(worktree), root=setup.remote)
    assert result.cwd == str(existing) and not result.worktree_created


def test_receive_refuses_a_worktree_elsewhere(setup: Setup) -> None:
    worktree = make_feature(setup)
    git(setup.remote, "worktree", "add", "-q", "-b", "feature/x", str(setup.remote.parent / "e"))
    with pytest.raises(MoveError, match="is not at"):
        setup.receive(setup.archive(worktree), root=setup.remote)


@pytest.mark.parametrize("with_wt", [False, True])
def test_receive_fast_forwards_an_idle_branch(setup: Setup, with_wt: bool) -> None:
    worktree = make_feature(setup)
    git(setup.remote, "branch", "feature/x")
    which = fake_wt(setup.tmp) if with_wt else no_wt
    assert setup.receive(setup.archive(worktree), root=setup.remote, which=which).worktree_created
    head = git(worktree, "rev-parse", "HEAD").strip()
    assert git(setup.remote, "rev-parse", "feature/x").strip() == head


def test_receive_refuses_a_diverged_branch(setup: Setup) -> None:
    worktree = make_feature(setup)
    git(setup.remote, "checkout", "-q", "-b", "feature/x")
    commit(setup.remote, "other.txt")
    git(setup.remote, "checkout", "-q", "main")
    with pytest.raises(MoveError, match="does not contain"):
        setup.receive(setup.archive(worktree), root=setup.remote)


def test_receive_needs_the_commit(setup: Setup) -> None:
    worktree = make_feature(setup)
    with pytest.raises(MoveError, match="lacks commit"):
        setup.receive(setup.archive(worktree, dirty_ok=False), root=setup.remote)


def test_receive_on_another_branch_of_the_main_checkout(setup: Setup) -> None:
    git(setup.local, "checkout", "-q", "-b", "topic")
    git(setup.local, "push", "-q", "origin", "topic")
    result = setup.receive(setup.archive(setup.local), root=setup.remote)
    assert result.worktree_created and result.cwd.endswith("app.worktrees/topic")


def test_receive_detached(setup: Setup) -> None:
    git(setup.local, "checkout", "-q", "--detach")
    assert setup.receive(setup.archive(setup.local), root=setup.remote).cwd == str(setup.remote)


def test_receive_detached_elsewhere(setup: Setup) -> None:
    commit(setup.local, "later.txt")
    git(setup.local, "push", "-q", "origin", "main")
    git(setup.local, "checkout", "-q", "--detach")
    with pytest.raises(MoveError, match="detached"):
        setup.receive(setup.archive(setup.local), root=setup.remote)


def test_receive_the_branch_the_session_last_ran_on(setup: Setup) -> None:
    git(setup.local, "checkout", "-q", "-b", "topic")
    tip = commit(setup.local, "topic.txt", "topic work")
    git(setup.local, "checkout", "-q", "main")
    result = setup.receive(setup.archive(setup.local, branch="topic"), root=setup.remote)
    target = setup.remote.parent / "app.worktrees" / "topic"
    assert result.cwd == str(target) and result.worktree_created
    assert git(target, "rev-parse", "HEAD").strip() == tip


def test_receive_fast_forwards_a_checkout_root_behind(setup: Setup) -> None:
    tip = commit(setup.local, "later.txt")
    git(setup.local, "push", "-q", "origin", "main")
    result = setup.receive(setup.archive(setup.local), root=setup.remote)
    assert result.cwd == str(setup.remote) and not result.worktree_created
    assert git(setup.remote, "rev-parse", "HEAD").strip() == tip


def test_receive_will_not_fast_forward_a_changed_root(setup: Setup) -> None:
    commit(setup.local, "later.txt")
    git(setup.local, "push", "-q", "origin", "main")
    (setup.remote / "README").write_text("local edit")
    with pytest.raises(MoveError, match="behind the session on main and has local changes"):
        setup.receive(setup.archive(setup.local), root=setup.remote)


def test_receive_will_not_move_a_diverged_root(setup: Setup) -> None:
    commit(setup.local, "later.txt")
    git(setup.local, "push", "-q", "origin", "main")
    commit(setup.remote, "own.txt")
    with pytest.raises(MoveError, match="does not contain"):
        setup.receive(setup.archive(setup.local), root=setup.remote)


def test_receive_refuses_mixing_with_local_changes(setup: Setup) -> None:
    (setup.local / "README").write_text("session edit")
    (setup.remote / "README").write_text("local edit")
    with pytest.raises(MoveError, match="has local changes"):
        setup.receive(setup.archive(setup.local), root=setup.remote)
    assert (setup.remote / "README").read_text() == "local edit"


def test_apply_payload_refuses_untracked_clashes(setup: Setup, tmp_path: Path) -> None:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        info = tarfile.TarInfo("README")
        info.size = 1
        tar.addfile(info, io.BytesIO(b"x"))
    (tmp_path / "payload").mkdir()
    (tmp_path / "payload" / "untracked").write_bytes(buffer.getvalue())
    with pytest.raises(MoveError, match="untracked files already exist"):
        checkout.apply_payload(str(setup.remote), tmp_path / "payload", ["untracked"])


def test_receive_reports_wt_failures(setup: Setup) -> None:
    worktree = make_feature(setup)
    broken = fake_wt(setup.tmp, "#!/bin/sh\necho broken >&2\nexit 1\n")
    with pytest.raises(MoveError, match="wt switch feature/x failed: broken"):
        setup.receive(setup.archive(worktree), root=setup.remote, which=broken)
    silent = fake_wt(setup.tmp, "#!/bin/sh\nexit 0\n")
    with pytest.raises(MoveError, match="no worktree for feature/x"):
        setup.receive(setup.archive(worktree), root=setup.remote, which=silent)


def test_receive_without_git(setup: Setup) -> None:
    plain = setup.tmp / "plain"
    plain.mkdir()
    result = setup.receive(setup.archive(plain))
    assert result.cwd == str(plain) and Path(result.transcript) == setup.placed(plain)
    elsewhere = setup.tmp / "elsewhere"
    elsewhere.mkdir()
    Path(result.transcript).unlink()
    assert setup.receive(setup.archive(plain), root=elsewhere).cwd == str(elsewhere)


def test_receive_without_git_needs_the_folder(setup: Setup) -> None:
    plain = setup.tmp / "plain"
    plain.mkdir()
    with pytest.raises(MoveError, match="no folder"):
        setup.receive(setup.archive(plain), root=setup.tmp / "missing")


def test_receive_refuses_a_session_already_here(setup: Setup) -> None:
    (setup.config / "projects" / "-elsewhere").mkdir()
    (setup.config / "projects" / "-elsewhere" / f"{SID}.jsonl").write_text("{}\n")
    with pytest.raises(MoveError, match="already here"):
        setup.receive(setup.archive(setup.local), root=setup.remote)


def test_receive_refuses_a_checkout_of_another_repository(setup: Setup) -> None:
    _, other = origin_and_clone(setup.tmp / "other", "other")
    with pytest.raises(MoveError, match="is not a checkout of"):
        setup.receive(setup.archive(setup.local), root=other)
    with pytest.raises(MoveError, match="is not a git checkout"):
        setup.receive(setup.archive(setup.local), root=setup.tmp)


def test_receive_into_a_checkout_without_remotes(setup: Setup) -> None:
    git(setup.local, "remote", "remove", "origin")
    git(setup.remote, "remote", "remove", "origin")
    assert setup.receive(setup.archive(setup.local), root=setup.remote).cwd == str(setup.remote)


def test_receive_clones_a_missing_checkout(setup: Setup) -> None:
    fresh = setup.tmp / "remote" / "fresh"
    with pytest.raises(MoveError, match="no checkout at"):
        setup.receive(setup.archive(setup.local), root=fresh)
    result = setup.receive(setup.archive(setup.local), root=fresh, clone=True)
    assert result.cloned and result.cwd == str(fresh) and (fresh / "README").exists()


def test_clone_refuses(setup: Setup) -> None:
    state = gitstate.inspect(str(setup.local))
    assert state is not None
    with pytest.raises(MoveError, match="already exists"):
        checkout.clone(state, setup.remote)
    git(setup.local, "remote", "remove", "origin")
    state = gitstate.inspect(str(setup.local))
    assert state is not None
    with pytest.raises(MoveError, match="needs a session that ran in a checkout with an origin"):
        checkout.clone(state, setup.tmp / "x")


def test_receive_cleans_its_staging_on_failure(setup: Setup, monkeypatch) -> None:
    staging = setup.tmp / "t"
    staging.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(staging))
    with pytest.raises(MoveError):
        setup.receive(setup.archive(setup.local), root=setup.tmp / "missing")
    assert list(staging.iterdir()) == []


def test_receive_a_session_without_a_companion_folder(setup: Setup) -> None:
    path = setup.archive(setup.local)
    shutil.rmtree(setup.tmp / "src-claude" / "proj" / SID)
    transcript = setup.tmp / "src-claude" / "proj" / f"{SID}.jsonl"
    manifest = archive.extract(path, setup.tmp / "x")
    path.write_bytes(archive.build(transcript, manifest, {}))
    placed = Path(setup.receive(path, root=setup.remote).transcript)
    assert placed.exists() and not placed.with_suffix("").exists()


def untracked_payload(tmp_path: Path, info: tarfile.TarInfo, data: bytes = b"") -> Path:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w") as tar:
        tar.addfile(info, io.BytesIO(data))
    payload = tmp_path / "payload"
    payload.mkdir(exist_ok=True)
    (payload / "untracked").write_bytes(buffer.getvalue())
    (payload / "diff").write_text("--- a/README\n+++ b/README\n@@ -1 +1 @@\n-hello\n+changed\n")
    return payload


def test_apply_payload_checks_untracked_files_before_the_diff(setup: Setup, tmp_path: Path) -> None:
    info = tarfile.TarInfo("README")
    info.size = 1
    payload = untracked_payload(tmp_path, info, b"x")
    with pytest.raises(MoveError, match="untracked files already exist"):
        checkout.apply_payload(str(setup.remote), payload, ["diff", "untracked"])
    assert (setup.remote / "README").read_text() == "hello"


def test_apply_payload_refuses_links_out_of_the_checkout(setup: Setup, tmp_path: Path) -> None:
    info = tarfile.TarInfo("escape")
    info.type = tarfile.SYMTYPE
    info.linkname = "/etc/passwd"
    payload = untracked_payload(tmp_path, info)
    with pytest.raises(MoveError, match="refusing the session's untracked files"):
        checkout.apply_payload(str(setup.remote), payload, ["diff", "untracked"])
    assert (setup.remote / "README").read_text() == "hello"


def test_receive_without_remotes_needs_the_checkout_itself(setup: Setup) -> None:
    git(setup.local, "remote", "remove", "origin")
    git(setup.remote, "remote", "remove", "origin")
    (setup.remote / "sub").mkdir()
    with pytest.raises(MoveError, match="has no remote to tell whether it is the same one"):
        setup.receive(setup.archive(setup.local), root=setup.remote / "sub")


def test_receive_refuses_a_leftover_companion_folder(setup: Setup) -> None:
    leftover = setup.placed(setup.remote).with_suffix("")
    leftover.mkdir(parents=True)
    with pytest.raises(MoveError, match="is already here"):
        setup.receive(setup.archive(setup.local), root=setup.remote)


def test_place_rolls_back_a_failed_write(setup: Setup, monkeypatch) -> None:
    def full(self: Path, data: bytes) -> int:
        raise OSError("disk full")

    sent = setup.archive(setup.local)
    monkeypatch.setattr(Path, "write_bytes", full)
    with pytest.raises(OSError, match="disk full"):
        setup.receive(sent, root=setup.remote)
    monkeypatch.undo()
    assert not setup.placed(setup.remote).with_suffix("").exists()


@pytest.fixture
def codex_archive(tmp_path: Path) -> tuple[Path, CodexHome]:
    source = CodexHome(tmp_path / "source")
    cwd = tmp_path / "work"
    cwd.mkdir()
    source.family(cwd)
    codex.add_thread_name(source.path, CODEX_ID, "My thread")
    session = codex.find_session(source.path, CODEX_ID)
    assert session is not None
    path = tmp_path / "codex.tar.xz"
    path.write_bytes(sender.prepare_codex(session).data)
    return path, CodexHome(tmp_path / "destination")


def test_receive_codex(codex_archive: tuple[Path, CodexHome], config: Path, target: Path) -> None:
    path, home = codex_archive
    received = receive(path, config, target, codex_home=home.path)
    assert received.transcript == str(home.file(CODEX_ID))
    assert codex.recorded_cwd(home.file(AGENT_ID)) == received.cwd == str(target)
    assert codex.thread_name(home.path, CODEX_ID) == "My thread"


def test_place_codex_without_a_name(
    codex_archive: tuple[Path, CodexHome], tmp_path: Path, target: Path
) -> None:
    path, home = codex_archive
    staging = tmp_path / "staging"
    manifest = archive.extract(path, staging)
    assert manifest.codex is not None
    manifest.codex["name"] = None
    receiver.place_codex(manifest, staging, target, home.path)
    assert not (home.path / "session_index.jsonl").exists()


def test_receive_codex_refusals(codex_archive: tuple[Path, CodexHome], config: Path) -> None:
    path, home = codex_archive
    with pytest.raises(MoveError, match="no codex home"):
        receive(path, config)
    home.session("/x", AGENT_ID)
    with pytest.raises(MoveError, match=f"session {AGENT_ID} is already here"):
        receive(path, config, codex_home=home.path)


def test_receive_codex_cleans_up_after_a_failure(
    codex_archive: tuple[Path, CodexHome], config: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    path, home = codex_archive
    home.file(AGENT_ID).parent.mkdir(parents=True)
    write = Path.write_bytes

    def fail(self: Path, data: bytes) -> int:
        write(self, data[:9])
        if AGENT_ID in self.name:
            raise OSError("disk full")
        return len(data)

    monkeypatch.setattr(Path, "write_bytes", fail)
    with pytest.raises(OSError, match="disk full"):
        receive(path, config, codex_home=home.path)
    assert list(home.file(AGENT_ID).parent.iterdir()) == []


def test_codex_archive_must_hold_its_own_rollout(tmp_path: Path) -> None:
    manifest = Manifest(CODEX_ID, "/x", "", "0", codex={"rollout": rollout(AGENT_ID)})
    with pytest.raises(MoveError, match="the archive's rollout is not session"):
        receiver.codex_session(tmp_path, manifest)
