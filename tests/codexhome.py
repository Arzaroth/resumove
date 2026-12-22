#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import json
import sqlite3
from contextlib import closing
from pathlib import Path

CODEX_ID = "01a293f7-ba9d-7510-b526-463450220139"
AGENT_ID = "01a293f8-0000-7510-b526-463450220139"
NESTED_ID = "01a293f9-0000-7510-b526-463450220139"
OTHER_ID = "01a29400-0000-7510-b526-463450220139"
DAY = "2026/12/20"


def rollout(session_id: str) -> str:
    return f"{DAY}/rollout-2026-12-20T16-00-15-{session_id}.jsonl"


def spawned_by(parent: str) -> dict:
    return {"source": {"subagent": {"thread_spawn": {"parent_thread_id": parent, "depth": 1}}}}


class CodexHome:
    def __init__(self, path: Path) -> None:
        self.path = path
        path.mkdir(parents=True)
        self._create(
            "state_5",
            "CREATE TABLE threads (id TEXT PRIMARY KEY, cwd TEXT);"
            "CREATE TABLE thread_spawn_edges (parent_thread_id TEXT, child_thread_id TEXT);"
            "CREATE TABLE thread_dynamic_tools (thread_id TEXT REFERENCES threads(id)"
            " ON DELETE CASCADE);",
        )
        self._create(
            "thread_history_1",
            "CREATE TABLE thread_turns (thread_id TEXT, rollout_byte_offset INTEGER);",
        )

    def _create(self, name: str, schema: str) -> None:
        with closing(sqlite3.connect(self.path / f"{name}.sqlite")) as con:
            con.executescript(schema)

    def rows(self, name: str, query: str) -> list[tuple]:
        with closing(sqlite3.connect(self.path / f"{name}.sqlite")) as con, con:
            return con.execute(query).fetchall()

    def threads(self) -> list[tuple]:
        return self.rows("state_5", "SELECT id, cwd FROM threads ORDER BY id")

    def turns(self) -> list[tuple]:
        return self.rows("thread_history_1", "SELECT thread_id FROM thread_turns ORDER BY 1")

    def file(self, session_id: str) -> Path:
        return self.path / "sessions" / rollout(session_id)

    def session(self, cwd: Path | str, session_id: str = CODEX_ID, **meta: object) -> Path:
        cwd = str(cwd)
        records = [
            {"type": "session_meta", "payload": {"id": session_id, "cwd": cwd, **meta}},
            {
                "type": "turn_context",
                "payload": {
                    "cwd": cwd,
                    "runtime_workspace_roots": [cwd, "/elsewhere"],
                    "entries": [{"path": {"type": "path", "path": cwd}, "access": "write"}],
                },
            },
            {"type": "event_msg", "payload": {"item": {"cwd": Path(cwd).as_uri()}}},
            {"type": "response_item", "payload": {"text": f'"cwd":"{cwd}" and {cwd}'}},
        ]
        path = self.file(session_id)
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            "".join(
                json.dumps(r, ensure_ascii=False, separators=(",", ":")) + "\n" for r in records
            )
        )
        self.rows("state_5", f"INSERT INTO threads VALUES ('{session_id}', '{cwd}')")
        self.rows("state_5", f"INSERT INTO thread_dynamic_tools VALUES ('{session_id}')")
        self.rows("thread_history_1", f"INSERT INTO thread_turns VALUES ('{session_id}', 7)")
        return path

    def family(self, cwd: Path | str) -> None:
        self.session(cwd)
        self.session(cwd, AGENT_ID, **spawned_by(CODEX_ID))
        self.session(cwd, NESTED_ID, **spawned_by(AGENT_ID))
        self.session(cwd, OTHER_ID)
        self.rows("state_5", f"INSERT INTO thread_spawn_edges VALUES ('{CODEX_ID}', '{AGENT_ID}')")
