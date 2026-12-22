# Changelog

All notable changes to this project will be documented in this file.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [Unreleased]

## [0.3.0] - 2026-12-22

### Added

- Codex conversations, moved to another folder or machine like Claude Code's,
  with the subagents they spawned. The id tells which tool it belongs to.
  Both machines need this version to send one.

## [0.2.0] - 2026-12-16

### Added

- `resumove <session-id> HOST:[DIR]` moves a conversation to another machine
  over ssh. DIR defaults to the path the session ran in. A session that ran in
  git lands in a checkout of the same repository there, on the branch it last
  ran on: in the main checkout (fast-forwarded when it is behind), in the
  worktree already on that branch, or in a new worktree (through `wt` when it is
  installed). `--dirty` carries unpushed commits and uncommitted changes, which
  are refused otherwise; `--clone` clones a missing checkout from origin;
  `--copy` keeps the local copy; `--transport` forces wyrm, wormhole or ssh
  instead of the fastest both sides have.
- `resumove receive ARCHIVE [--root DIR] [--clone]`, the half that runs on the
  receiving machine. resumove 0.2.0 or later must be on ssh's PATH there.
- The session archive, git state, checkout and transport code is now a library
  t3cc builds on (`resumove.archive`, `gitstate`, `checkout`, `receiver`,
  `shell`, `transport`, `sender`).

### Changed

- Python 3.11.4 or later is required.

## [0.1.1] - 2026-11-10

### Changed

- Python 3.11 is supported, and tested in CI alongside 3.12 to 3.14.

## [0.1.0] - 2026-09-25

### Added

- `resumove <session-id> <target-dir>` moves a Claude Code conversation to the
  project of another folder, so `claude --resume <session-id>` finds it when run
  from there. The transcript and its companion directory (tool results,
  subagent logs) move together, and the recorded `cwd` and the paths into the
  companion directory are rewritten.
- It refuses to move a conversation still open in a running `claude`, read from
  `~/.claude/sessions/` and checked against the process start time so a reused
  PID does not block it. It never overwrites anything at the destination, and a
  move that fails partway leaves both projects as they were.
- `CLAUDE_CONFIG_DIR` is honoured.

[Unreleased]: https://github.com/Arzaroth/resumove/compare/v0.3.0...HEAD
[0.3.0]: https://github.com/Arzaroth/resumove/compare/v0.2.0...v0.3.0
[0.2.0]: https://github.com/Arzaroth/resumove/compare/v0.1.1...v0.2.0
[0.1.1]: https://github.com/Arzaroth/resumove/compare/v0.1.0...v0.1.1
[0.1.0]: https://github.com/Arzaroth/resumove/releases/tag/v0.1.0
