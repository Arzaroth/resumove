#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import fcntl
import json
from pathlib import Path

import pytest

from resumove import codex
from resumove.errors import MoveError
from resumove.mover import execute_codex, plan_codex_move

from .codexhome import AGENT_ID, CODEX_ID, NESTED_ID, OTHER_ID, CodexHome, rollout, spawned_by


@pytest.fixture
def home(tmp_path: Path) -> CodexHome:
    return CodexHome(tmp_path / "codex")


def find(home: CodexHome, session_id: str = CODEX_ID) -> codex.CodexSession:
    session = codex.find_session(home.path, session_id)
    assert session is not None
    return session


def test_codex_home() -> None:
    assert codex.codex_home({"CODEX_HOME": "here"}) == Path.cwd() / "here"
    assert codex.codex_home({"CODEX_HOME": "/x"}) == Path("/x")
    assert codex.codex_home({}) == Path.home() / ".codex"


def test_find_session_with_its_subagents(home: CodexHome) -> None:
    home.family("/old")
    session = find(home)
    assert session.ids == [CODEX_ID, AGENT_ID, NESTED_ID]
    assert session.transcript == home.file(CODEX_ID)
    assert codex.find_session(home.path, "not-an-id") is None
    assert codex.find_session(home.path, NESTED_ID.replace("01a2", "01b2")) is None


def test_find_session_skips_files_it_does_not_know(home: CodexHome) -> None:
    home.session("/old")
    home.file(CODEX_ID).with_name("rollout-odd.jsonl").write_text("{}\n")
    for session_id, first in ((AGENT_ID, "broken"), (NESTED_ID, "[]"), (OTHER_ID, '{"payload":1}')):
        home.file(session_id).write_text(first + "\n")
    assert find(home).ids == [CODEX_ID]


def test_find_session_refuses_what_it_cannot_move(home: CodexHome) -> None:
    home.family("/old")
    with pytest.raises(MoveError, match=f"is a subagent of {CODEX_ID}: move that one"):
        find(home, AGENT_ID)
    path = home.file(OTHER_ID)
    path.rename(path.with_suffix(".jsonl.zst"))
    with pytest.raises(MoveError, match="codex compressed"):
        find(home, OTHER_ID)
    archived = home.path / "archived_sessions" / path.name
    archived.parent.mkdir()
    path.with_suffix(".jsonl.zst").rename(archived)
    with pytest.raises(MoveError, match="is archived: run `codex unarchive`"):
        find(home, OTHER_ID)


@pytest.mark.parametrize("moved", [CODEX_ID, OTHER_ID])
def test_find_session_refuses_shared_history(home: CodexHome, moved: str) -> None:
    home.session("/old")
    home.session("/old", OTHER_ID, history_base={"thread_id": CODEX_ID, "end_byte_offset": 9})
    with pytest.raises(MoveError, match="shares its history"):
        find(home, moved)


def test_recorded_cwd_is_the_latest(tmp_path: Path) -> None:
    path = tmp_path / "r.jsonl"
    lines = [
        {"type": "session_meta", "payload": {"cwd": "/first"}},
        {"type": "turn_context", "payload": {"cwd": "/second"}},
        {"type": "turn_context", "payload": {}},
        {
            "type": "event_msg",
            "payload": {"text": "turn_context", "cwd": "/no"},
            "k": "session_meta",
        },
    ]
    path.write_text("".join(json.dumps(line) + "\n" for line in lines) + 'broken "turn_context"\n')
    assert codex.recorded_cwd(path) == "/second"


def test_thread_name_is_the_newest(home: CodexHome) -> None:
    assert codex.thread_name(home.path, CODEX_ID) is None
    codex.add_thread_name(home.path, CODEX_ID, "One")
    codex.add_thread_name(home.path, OTHER_ID, "Other")
    codex.add_thread_name(home.path, CODEX_ID, "Two é")
    with (home.path / "session_index.jsonl").open("a") as index:
        index.write(f'broken\n[]\n{{"id": "{CODEX_ID}"}}\n')
    assert codex.thread_name(home.path, CODEX_ID) == "Two é"


def test_move_rewrites_the_folder_and_drops_derived_rows(home: CodexHome, target: Path) -> None:
    home.family("/old é")
    before = home.file(OTHER_ID).read_bytes()
    execute_codex(plan_codex_move(find(home), target))
    new = str(target)
    for session_id in (CODEX_ID, AGENT_ID, NESTED_ID):
        meta, turn, event, text = map(json.loads, home.file(session_id).read_text().splitlines())
        assert meta["payload"]["cwd"] == turn["payload"]["cwd"] == new
        assert turn["payload"]["runtime_workspace_roots"] == [new, "/elsewhere"]
        assert turn["payload"]["entries"][0]["path"]["path"] == new
        assert event["payload"]["item"]["cwd"] == target.as_uri()
        assert text["payload"]["text"] == '"cwd":"/old é" and /old é'
    assert home.file(OTHER_ID).read_bytes() == before
    assert home.turns() == [(OTHER_ID,)]
    assert dict(home.threads()) == {
        CODEX_ID: new,
        AGENT_ID: new,
        NESTED_ID: new,
        OTHER_ID: "/old é",
    }


def test_move_refusals(home: CodexHome, target: Path) -> None:
    path = home.session(target)
    session = find(home)
    with pytest.raises(MoveError, match="target is not a directory"):
        plan_codex_move(session, target / "nope")
    with pytest.raises(MoveError, match="session already belongs to"):
        plan_codex_move(session, target)
    path.write_text("{}\n")
    with pytest.raises(MoveError, match="records no working directory"):
        plan_codex_move(session, target)


def test_move_refuses_an_open_session(home: CodexHome, target: Path) -> None:
    home.family("/old")
    lock = home.path / "thread-writer-locks" / f"{AGENT_ID}.lock"
    lock.parent.mkdir()
    lock.touch()
    with lock.open("wb") as held:
        fcntl.flock(held, fcntl.LOCK_EX)
        with pytest.raises(MoveError, match="is open in a running codex"):
            plan_codex_move(find(home), target)
    assert plan_codex_move(find(home), target).old_cwd == "/old"


def test_find_session_refuses_a_subagent_it_cannot_carry(home: CodexHome) -> None:
    home.family("/old")
    path = home.file(AGENT_ID)
    path.rename(path.with_name(f"{path.name}.zst"))
    with pytest.raises(MoveError, match=r"archived or compressed: .*\.zst"):
        find(home)
    path.with_name(f"{path.name}.zst").unlink()
    assert find(home).agents == []


def test_an_older_state_database_does_not_stop_a_move(home: CodexHome, target: Path) -> None:
    home.session("/old")
    home._create("state_3", "CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT);")
    execute_codex(plan_codex_move(find(home), target))
    assert home.threads() == [(CODEX_ID, str(target))]
    find(home).remove()
    assert home.threads() == []


def test_remove_keeps_a_session_that_changed(home: CodexHome) -> None:
    path = home.session("/old")
    pinned = find(home).pinned()
    before = path.read_bytes()
    path.write_bytes(before + b"{}\n")
    with pytest.raises(MoveError, match="changed since it was read"):
        pinned.remove()
    path.write_bytes(before)
    home.session("/old", AGENT_ID, **spawned_by(CODEX_ID))
    with pytest.raises(MoveError, match="changed since it was read"):
        pinned.remove()
    assert path.exists() and len(home.threads()) == 2
    home.file(AGENT_ID).unlink()
    pinned.remove()
    assert not path.exists()


def test_a_session_that_changed_folder_is_listed_under_the_new_one(
    home: CodexHome, target: Path
) -> None:
    path = home.session("/first")
    turn = {"type": "turn_context", "payload": {"cwd": "/second"}}
    with path.open("a") as out:
        out.write(json.dumps(turn, separators=(",", ":")) + "\n")
    execute_codex(plan_codex_move(find(home), target))
    meta, middle, *_, last = map(json.loads, path.read_text().splitlines())
    assert meta["payload"]["cwd"] == last["payload"]["cwd"] == str(target)
    assert middle["payload"]["cwd"] == "/first"
    assert codex.rehome(b"{}\n", target) == b"{}\n"


@pytest.mark.parametrize("by", ["config", "env"])
def test_databases_outside_the_codex_home(
    home: CodexHome, target: Path, by: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    home.family("/old")
    elsewhere = home.path / "db"
    elsewhere.mkdir()
    for database in home.path.glob("*.sqlite"):
        database.rename(elsewhere / database.name)
    if by == "env":
        monkeypatch.setenv("CODEX_SQLITE_HOME", str(elsewhere))
    else:
        (home.path / "config.toml").write_text('sqlite_home = "db"\n')
    execute_codex(plan_codex_move(find(home), target))
    for database in elsewhere.iterdir():
        database.rename(home.path / database.name)
    assert home.turns() == [(OTHER_ID,)]
    assert dict(home.threads())[CODEX_ID] == str(target)
    (home.path / "config.toml").write_text("not toml")
    with pytest.raises(MoveError, match="cannot read"):
        find(home)


def test_a_database_error_leaves_the_rollouts_alone(home: CodexHome, target: Path) -> None:
    home.session("/old")
    plan = plan_codex_move(find(home), target)
    before = home.file(CODEX_ID).read_bytes()
    (home.path / "state_5.sqlite").write_bytes(b"not a database, but long enough" * 40)
    with pytest.raises(MoveError, match="codex's database .*state_5"):
        execute_codex(plan)
    assert home.file(CODEX_ID).read_bytes() == before


def test_remove_forgets_the_session_and_its_subagents(home: CodexHome) -> None:
    home.family("/old")
    find(home).remove()
    assert home.threads() == [(OTHER_ID, "/old")]
    assert home.turns() == [(OTHER_ID,)]
    assert home.rows("state_5", "SELECT * FROM thread_spawn_edges") == []
    assert home.rows("state_5", "SELECT * FROM thread_dynamic_tools") == [(OTHER_ID,)]
    assert not home.file(AGENT_ID).exists() and home.file(OTHER_ID).exists()


def test_rollout_id_rejects_other_paths() -> None:
    assert codex.rollout_id(rollout(CODEX_ID)) == CODEX_ID
    with pytest.raises(MoveError, match="not a codex rollout path"):
        codex.rollout_id(f"../{rollout(CODEX_ID)}")


def test_a_subagent_of_an_unknown_kind_is_a_session(home: CodexHome) -> None:
    home.session("/old", source={"subagent": "review"})
    home.session("/old", AGENT_ID, **spawned_by(OTHER_ID))
    assert find(home).ids == [CODEX_ID]
