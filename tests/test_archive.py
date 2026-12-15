#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import io
import json
import tarfile
from pathlib import Path

import pytest

from resumove import archive
from resumove.archive import Manifest
from resumove.errors import MoveError


def manifest_for(
    data: bytes, payload: list[str] | None = None, extra: dict | None = None
) -> Manifest:
    return Manifest(
        "sid", "/src", "/projects/x/sid", archive.sha256(data), None, payload or [], extra or {}
    )


def write_archive(path: Path, entries: dict[str, bytes]) -> Path:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz") as tar:
        for name, data in entries.items():
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    path.write_bytes(buffer.getvalue())
    return path


def test_round_trip(tmp_path: Path) -> None:
    transcript = tmp_path / "sid.jsonl"
    transcript.write_bytes(b'{"cwd":"/src"}\n')
    (tmp_path / "sid" / "tool-results").mkdir(parents=True)
    (tmp_path / "sid" / "tool-results" / "r.txt").write_text("result")
    manifest = manifest_for(
        transcript.read_bytes(), payload=["diff"], extra={"t3cc": {"environment": "box"}}
    )
    data = archive.build(transcript, manifest, {"diff": b"patch"})
    (tmp_path / "a.tar.xz").write_bytes(data)
    out = tmp_path / "out"
    assert archive.extract(tmp_path / "a.tar.xz", out) == manifest
    assert (out / "artifacts" / "tool-results" / "r.txt").read_text() == "result"
    assert (out / "payload" / "diff").read_bytes() == b"patch"


def test_round_trip_without_artifacts(tmp_path: Path) -> None:
    transcript = tmp_path / "sid.jsonl"
    transcript.write_bytes(b"{}\n")
    (tmp_path / "a.tar.xz").write_bytes(archive.build(transcript, manifest_for(b"{}\n"), {}))
    archive.extract(tmp_path / "a.tar.xz", tmp_path / "out")
    assert not (tmp_path / "out" / "artifacts").exists()


def test_extract_rejects_a_tampered_transcript(tmp_path: Path) -> None:
    transcript = tmp_path / "sid.jsonl"
    transcript.write_bytes(b"{}\n")
    (tmp_path / "a.tar.xz").write_bytes(archive.build(transcript, manifest_for(b"other"), {}))
    with pytest.raises(MoveError, match="does not match"):
        archive.extract(tmp_path / "a.tar.xz", tmp_path / "out")


def test_extract_rejects_garbage(tmp_path: Path) -> None:
    (tmp_path / "bad.tar.xz").write_bytes(b"nope")
    with pytest.raises(MoveError, match="could not read the session archive"):
        archive.extract(tmp_path / "bad.tar.xz", tmp_path / "out")


def test_extract_rejects_an_archive_without_a_manifest(tmp_path: Path) -> None:
    write_archive(tmp_path / "a.tar.xz", {"transcript.jsonl": b"{}\n"})
    with pytest.raises(MoveError, match="could not read the session archive"):
        archive.extract(tmp_path / "a.tar.xz", tmp_path / "out")


@pytest.mark.parametrize(
    ("manifest", "message"),
    [
        ({"format": 1}, "unsupported session archive format 1"),
        ([2], "unsupported session archive format None"),
        ({"format": 2, "session_id": "sid"}, "malformed session archive manifest"),
    ],
)
def test_from_json_rejects_other_formats(manifest: object, message: str) -> None:
    with pytest.raises(MoveError, match=message):
        Manifest.from_json(json.dumps(manifest))


def test_extract_refuses_paths_outside(tmp_path: Path) -> None:
    write_archive(tmp_path / "evil.tar.xz", {"../escape": b"x"})
    with pytest.raises(MoveError, match="could not read"):
        archive.extract(tmp_path / "evil.tar.xz", tmp_path / "out")
