# resumove

Move a Claude Code or Codex conversation to another folder or machine, so
`claude --resume <id>` or `codex resume <id>` continues it there.

Claude Code files each conversation under `~/.claude/projects/<folder>/`, where
`<folder>` is the working directory with every non-alphanumeric character turned
into `-`. `claude --resume` only lists conversations of the current folder. This
tool moves the transcript (`<id>.jsonl`) and its companion directory (tool
results, subagent logs) to the target folder's project, and rewrites the recorded
`cwd` and the paths into that companion directory.

Codex keeps every conversation under `~/.codex/sessions/<date>/` and records its
folder inside. For those, the tool rewrites the recorded folder and workspace roots,
in the conversation and in the subagents it spawned, and updates Codex's own index.
The id tells which of the two a conversation belongs to.

## Usage

```bash
resumove <session-id> <target-dir>
cd <target-dir> && claude --resume <session-id>
```

### To another machine

```bash
resumove <session-id> <host>:[<dir>]
ssh -t <host> 'cd <dir> && claude --resume <session-id>'
```

A target with a colon before any slash is a host, as with scp; `./a:b` stays
local. `<dir>` defaults to the path the session ran in, which is right when both
machines share a home layout. resumove 0.2.0 or later must be installed there,
on the PATH ssh commands get.

The session is packed with its companion directory into an archive, carried by
wyrm or wormhole when both machines have one, else through ssh, checked against
its sha256, and unpacked there by `resumove receive`. The local copy is removed
once the far side reports success.

A session that ran in git lands in a checkout of the same repository, on the
branch it last ran on: the main checkout when it is on that branch (fast-forwarded
if it is behind), the worktree already on it when that one is at the session's
commit, else a new worktree, made with `wt` when it is installed and under
`<repo>.worktrees/<branch>` otherwise. Nothing is applied over local changes.
Codex does not record a branch change, so its conversations go with the branch their
checkout is on now. Sending one needs resumove 0.3.0 or later on both machines.

| Flag | Effect |
| --- | --- |
| `--dirty` | carry unpushed commits and uncommitted changes (refused otherwise) |
| `--clone` | clone the checkout from origin when `<dir>` is missing there |
| `--copy` | keep the conversation here too |
| `--transport wyrm\|wormhole\|ssh` | force a transport |

Locally, it refuses to move a conversation that is still open in a running `claude`
(read from `~/.claude/sessions/`), to overwrite anything at the destination, or to
encode a target path longer than 200 characters. `CLAUDE_CONFIG_DIR` is honoured.

For Codex, it refuses a conversation that a running `codex` has open (including the one
behind T3 Code), one that is archived or compressed, and one that shares its history with
another after a rewind. A session that goes on while it is being sent stays on both machines, and
the report says so. A subagent only moves with its parent. A thread's name goes to
`session_index.jsonl` on the other machine, but Codex may still show the first message
as its title there. `CODEX_HOME` is honoured.

File paths mentioned inside the conversation itself are left untouched.

## Install

```bash
uv tool install git+https://github.com/Arzaroth/resumove@v0.1.0
```

Or, from a clone:

```bash
mise run install-tool    # uv tool install --editable, so edits to the repo apply immediately
```

## Development

```bash
mise run install     # uv sync
mise run test        # fails under 100% line and branch coverage
mise run check       # ty + ruff
mise run fmt
```

## Releasing

Bump `__version__` in `resumove/__init__.py`, move the `Unreleased` entries of
`CHANGELOG.md` under the new version, then push a `v<version>` tag. The release
workflow checks the tag against the built version and publishes the wheel and
sdist to a GitHub release, with that version's changelog section as its notes.

## License

MIT, see [LICENSE](LICENSE).
