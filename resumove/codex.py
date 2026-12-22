#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import datetime as dt
import hashlib
import json
import os
import re
import sqlite3
import tomllib
import uuid
from collections.abc import Iterable, Iterator, Mapping
from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass, field, replace
from pathlib import Path

from .errors import MoveError

ROLLOUT = re.compile(
    r"\d{4}/\d{2}/\d{2}/rollout-[0-9T-]+-"
    r"([0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12})\.jsonl"
)
_ROOTS = re.compile(rb'"(?:runtime_)?workspace_roots":\[(?:"(?:[^"\\]|\\.)*",?)*\]')


def codex_home(env: Mapping[str, str]) -> Path:
    configured = env.get("CODEX_HOME")
    if configured:
        return Path(configured).absolute()
    return Path.home() / ".codex"


@dataclass(frozen=True)
class CodexSession:
    id: str
    home: Path
    rollout: str
    agents: list[str] = field(default_factory=list)
    digests: list[str] | None = None

    @property
    def transcript(self) -> Path:
        return self.sessions / self.rollout

    @property
    def sessions(self) -> Path:
        return self.home / "sessions"

    @property
    def rollouts(self) -> list[str]:
        return [self.rollout, *self.agents]

    @property
    def ids(self) -> list[str]:
        return [rollout_id(rollout) for rollout in self.rollouts]

    def describe(self) -> dict:
        return {
            "rollout": self.rollout,
            "agents": self.agents,
            "name": thread_name(self.home, self.id),
        }

    def digest(self) -> list[str]:
        return [
            hashlib.sha256((self.sessions / rollout).read_bytes()).hexdigest()
            for rollout in self.rollouts
        ]

    def pinned(self) -> CodexSession:
        """This session as it is now, which remove() then refuses to delete once it changed."""
        return replace(self, digests=self.digest())

    def _changed(self) -> bool:
        if self.digests is None:
            return False
        now = find_session(self.home, self.id)
        return now is None or now.rollouts != self.rollouts or self.digest() != self.digests

    def remove(self) -> None:
        with held(self):
            if self._changed():
                raise MoveError(f"session {self.id} changed since it was read")
            forget_history(self.home, self.ids)
            forget_threads(self.home, self.ids)
            for rollout in self.rollouts:
                (self.sessions / rollout).unlink()


def rollout_id(rollout: str) -> str:
    match = ROLLOUT.fullmatch(rollout)
    if match is None:
        raise MoveError(f"not a codex rollout path: {rollout}")
    return match[1]


def _meta(transcript: Path) -> dict:
    with transcript.open("rb") as lines:
        try:
            record = json.loads(lines.readline())
        except ValueError:
            return {}
    payload = record.get("payload") if isinstance(record, dict) else None
    return payload if isinstance(payload, dict) else {}


def _parent(meta: dict) -> str | None:
    source = meta.get("source")
    subagent = source.get("subagent") if isinstance(source, dict) else None
    spawn = subagent.get("thread_spawn") if isinstance(subagent, dict) else None
    return spawn.get("parent_thread_id") if isinstance(spawn, dict) else None


def existing(home: Path, session_id: str) -> Path | None:
    found = [
        *home.glob(f"sessions/*/*/*/rollout-*-{session_id}.jsonl*"),
        *home.glob(f"archived_sessions/**/rollout-*-{session_id}.jsonl*"),
    ]
    return found[0] if found else None


def find_session(home: Path, session_id: str) -> CodexSession | None:
    try:
        uuid.UUID(session_id)
    except ValueError:
        return None
    path = existing(home, session_id)
    if path is None:
        return None
    sessions = home / "sessions"
    if not path.is_relative_to(sessions):
        raise MoveError(f"session {session_id} is archived: run `codex unarchive` on it first")
    if path.suffix != ".jsonl":
        raise MoveError(f"codex compressed {path}, which resumove cannot read")

    children: dict[str, list[str]] = {}
    bases: dict[str, str] = {}
    for transcript in sorted(sessions.glob("*/*/*/rollout-*.jsonl")):
        rollout = str(transcript.relative_to(sessions))
        if ROLLOUT.fullmatch(rollout) is None:
            continue
        meta = _meta(transcript)
        if parent := _parent(meta):
            children.setdefault(parent, []).append(rollout)
        if isinstance(base := meta.get("history_base"), dict):
            bases[rollout_id(rollout)] = str(base.get("thread_id"))
    if parent := _parent(_meta(path)):
        raise MoveError(f"session {session_id} is a subagent of {parent}: move that one")
    agents: list[str] = []
    pending = [session_id]
    while pending:
        spawned = children.pop(pending.pop(), [])
        agents += spawned
        pending += [rollout_id(rollout) for rollout in spawned]
    session = CodexSession(session_id, home, str(path.relative_to(sessions)), agents)
    if any(child in session.ids or base in session.ids for child, base in bases.items()):
        raise MoveError(
            f"session {session_id} shares its history with another codex session, "
            "which resumove cannot move"
        )
    for child in _descendants(home, session_id) - set(session.ids):
        if left := existing(home, child):
            raise MoveError(
                f"session {session_id} spawned a subagent that is archived or compressed: {left}"
            )
    return session


def _descendants(home: Path, session_id: str) -> set[str]:
    found: set[str] = set()
    for database in _databases(home, "state_*.sqlite"):
        if not _tables_with(database, "child_thread_id"):
            continue
        with _database(database) as con:
            edges = con.execute(
                "SELECT parent_thread_id, child_thread_id FROM thread_spawn_edges"
            ).fetchall()
        reached = {session_id}
        while new := {child for parent, child in edges if parent in reached} - reached:
            reached |= new
        found |= reached - {session_id}
    return found


def recorded_cwd(transcript: Path) -> str | None:
    cwd = None
    with transcript.open("rb") as lines:
        for line in lines:
            if b'"session_meta"' not in line and b'"turn_context"' not in line:
                continue
            try:
                record = json.loads(line)
            except ValueError:
                continue
            if record.get("type") in ("session_meta", "turn_context"):
                cwd = record["payload"].get("cwd") or cwd
    return cwd


def thread_name(home: Path, session_id: str) -> str | None:
    name = None
    index = home / "session_index.jsonl"
    if not index.is_file():
        return None
    for line in index.read_text(encoding="utf-8").splitlines():
        try:
            entry = json.loads(line)
        except ValueError:
            continue
        if isinstance(entry, dict) and entry.get("id") == session_id:
            name = entry.get("thread_name") or name
    return name


def _quoted(value: str) -> bytes:
    return json.dumps(value, ensure_ascii=False).encode()


def rehome(data: bytes, new_cwd: Path) -> bytes:
    """Set the folder a rollout says it started in, which is the one codex lists it under."""
    first, newline, rest = data.partition(b"\n")
    try:
        started = json.loads(first)["payload"]["cwd"]
    except (ValueError, KeyError, TypeError):
        return data
    first = first.replace(b'"cwd":' + _quoted(started), b'"cwd":' + _quoted(str(new_cwd)), 1)
    return first + newline + rest


def relocate(data: bytes, old_cwd: str, new_cwd: Path) -> bytes:
    old, new = _quoted(old_cwd), _quoted(str(new_cwd))
    old_uri, new_uri = _quoted(Path(old_cwd).as_uri()), _quoted(new_cwd.as_uri())
    data = data.replace(b'"cwd":' + old, b'"cwd":' + new)
    data = data.replace(b'"cwd":' + old_uri, b'"cwd":' + new_uri)
    grant = b'"path":{"type":"path","path":'
    data = data.replace(grant + old, grant + new)
    return _ROOTS.sub(lambda roots: roots[0].replace(old, new), data)


@contextmanager
def held(session: CodexSession) -> Iterator[None]:
    """Hold the locks a running codex takes to write these rollouts, so none can meanwhile."""
    import fcntl

    with ExitStack() as locks:
        for session_id in session.ids:
            path = session.home / "thread-writer-locks" / f"{session_id}.lock"
            if not path.exists():
                continue
            lock = locks.enter_context(path.open("rb"))
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                raise MoveError(
                    f"session {session.id} is open in a running codex, quit it first"
                ) from None
        yield


def refuse_open(session: CodexSession) -> None:
    with held(session):
        pass


def _databases(home: Path, pattern: str) -> list[Path]:
    """Codex's databases, which `sqlite_home` and CODEX_SQLITE_HOME can put outside its home."""
    config = home / "config.toml"
    try:
        settings = tomllib.loads(config.read_text(encoding="utf-8")) if config.is_file() else {}
    except tomllib.TOMLDecodeError as error:
        raise MoveError(f"cannot read {config}: {error}") from None
    configured = [settings.get("sqlite_home"), os.environ.get("CODEX_SQLITE_HOME")]
    folders = [home, *(home / Path(folder).expanduser() for folder in configured if folder)]
    return sorted({path.resolve() for folder in folders for path in folder.glob(pattern)})


@contextmanager
def _database(path: Path) -> Iterator[sqlite3.Connection]:
    try:
        with closing(sqlite3.connect(path, timeout=10)) as con, con:
            yield con
    except sqlite3.Error as error:
        raise MoveError(f"codex's database {path}: {error}") from error


def _delete(database: Path, tables: Iterable[str], column: str, ids: list[str]) -> None:
    marks = ", ".join("?" * len(ids))
    with _database(database) as con:
        con.execute("PRAGMA foreign_keys = ON")
        for table in tables:
            con.execute(f"DELETE FROM {table} WHERE {column} IN ({marks})", ids)


def _tables_with(database: Path, column: str) -> list[str]:
    with _database(database) as con:
        rows = con.execute(
            "SELECT m.name FROM sqlite_master m WHERE m.type = 'table' AND EXISTS "
            "(SELECT 1 FROM pragma_table_info(m.name) c WHERE c.name = ?)",
            (column,),
        ).fetchall()
    return [name for (name,) in rows]


def forget_history(home: Path, ids: list[str]) -> None:
    """Drop the history codex derived from these rollouts: it holds byte offsets into them."""
    for database in _databases(home, "thread_history_*.sqlite"):
        _delete(database, _tables_with(database, "thread_id"), "thread_id", ids)


def forget_threads(home: Path, ids: list[str]) -> None:
    for database in _databases(home, "state_*.sqlite"):
        for column in ("parent_thread_id", "child_thread_id"):
            _delete(database, _tables_with(database, column), column, ids)
        _delete(database, ["threads"], "id", ids)


def set_thread_cwd(session: CodexSession, old_cwd: str, new_cwd: Path) -> None:
    marks = ", ".join("?" * len(session.agents))
    agents = [rollout_id(agent) for agent in session.agents]
    for database in _databases(session.home, "state_*.sqlite"):
        with _database(database) as con:
            con.execute(
                f"UPDATE threads SET cwd = ? WHERE id = ? OR (cwd = ? AND id IN ({marks}))",
                [str(new_cwd), session.id, old_cwd, *agents],
            )


def add_thread_name(home: Path, session_id: str, name: str) -> None:
    now = dt.datetime.now(dt.UTC).isoformat().replace("+00:00", "Z")
    entry = {"id": session_id, "thread_name": name, "updated_at": now}
    with (home / "session_index.jsonl").open("a", encoding="utf-8") as index:
        index.write(json.dumps(entry, ensure_ascii=False) + "\n")
