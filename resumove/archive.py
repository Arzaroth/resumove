#!/usr/bin/env python
# -*- coding: utf-8 -*-
#

from __future__ import annotations

import hashlib
import io
import json
import tarfile
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .errors import MoveError

FORMAT = 2
MANIFEST = "manifest.json"
TRANSCRIPT = "transcript.jsonl"
ARTIFACTS = "artifacts"
PAYLOAD = "payload"


@dataclass(frozen=True)
class Manifest:
    session_id: str
    source_cwd: str
    source_artifacts: str
    transcript_sha256: str
    git: dict | None = None
    payload: list[str] = field(default_factory=list)
    extra: dict = field(default_factory=dict)
    format: int = FORMAT
    codex: dict | None = None

    def to_json(self) -> str:
        data = asdict(self)
        if self.codex is None:
            del data["codex"]
        return json.dumps(data, indent=1)

    @classmethod
    def from_json(cls, text: str) -> Manifest:
        data = json.loads(text)
        if not isinstance(data, dict) or data.get("format") != FORMAT:
            found = data.get("format") if isinstance(data, dict) else None
            raise MoveError(f"unsupported session archive format {found}")
        try:
            return cls(**data)
        except TypeError as error:
            raise MoveError(f"malformed session archive manifest: {error}") from None


def sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _add(tar: tarfile.TarFile, name: str, data: bytes) -> None:
    info = tarfile.TarInfo(name)
    info.size = len(data)
    info.mode = 0o644
    tar.addfile(info, io.BytesIO(data))


def build(
    transcript: Path,
    manifest: Manifest,
    payload: dict[str, bytes],
    companions: Mapping[str, Path] | None = None,
) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:xz") as tar:
        _add(tar, MANIFEST, manifest.to_json().encode())
        _add(tar, TRANSCRIPT, transcript.read_bytes())
        artifacts = transcript.with_suffix("")
        if artifacts.is_dir():
            tar.add(artifacts, arcname=ARTIFACTS)
        for name, companion in (companions or {}).items():
            _add(tar, f"{ARTIFACTS}/{name}", companion.read_bytes())
        for name, data in payload.items():
            _add(tar, f"{PAYLOAD}/{name}", data)
    return buffer.getvalue()


def extract(archive: Path, into: Path) -> Manifest:
    try:
        with tarfile.open(archive, mode="r:xz") as tar:
            tar.extractall(into, filter="data")
        manifest = Manifest.from_json((into / MANIFEST).read_text())
        transcript = (into / TRANSCRIPT).read_bytes()
    except (tarfile.TarError, OSError, EOFError, ValueError) as error:
        raise MoveError(f"could not read the session archive {archive}: {error}") from None
    if sha256(transcript) != manifest.transcript_sha256:
        raise MoveError("the session archive's transcript does not match its manifest")
    return manifest
