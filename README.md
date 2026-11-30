# Harness-independent shared memory

Keep project decisions, personal preferences and work handovers available when
you switch between Codex, OpenCode and Claude Code on one machine. Any coding
agent that supports local MCP servers over stdio can connect.

## What this adds to Basic Memory

[Basic Memory](https://docs.basicmemory.com/start-here/what-is-basic-memory)
provides local Markdown notes, hybrid search with local FastEmbed embeddings and
access from multiple MCP clients. This repository adds:

- **Project-scoped recall and handovers.** Shared client instructions separate
  preferences and decisions from unfinished work, which expires after seven
  days of inactivity.
  [Client instructions](docs/client-connections.md#tool-surface-and-instructions) ·
  [Handover lifecycle](docs/shared-memory-lifecycle.md)
- **Terminal approval.** An MCP gate sends durable writes to the owner for
  confirmation and lets temporary handovers through. It guards only the MCP
  path; shell and filesystem access depend on the client's permissions.
  [Approval policy](docs/adr/0013-technical-approval-for-durable-writes.md)
- **Snapshots and portable export.** `memory-ops` takes validated snapshots for
  same-version recovery and exports every project as readable OKF bundles.
  [Backup and restore](docs/productive-backup.md) ·
  [Portable export](docs/portable-export.md)

## Quick start

On macOS or Linux, sync the locked environment (Python 3.14, pinned Basic
Memory) and create a private store at `~/SharedMemory` with a `personal` and an
`example` project. `init` stops if the store already exists; for an existing
store, [build its embeddings](docs/client-connections.md#build-embeddings-for-an-existing-store).

```sh
uv sync --locked
uv run --locked --no-sync memory-ops init
```

Every command lists its environment variables under `--help`; command-line
arguments take precedence. `LOGURU_LEVEL` controls the status messages on stderr.

### Connect your coding agent

Copy the configuration template and replace its placeholders with absolute
paths to your checkout and store. The gate and the owner CLI share this file.
If you keep it elsewhere, [pass it to backups](docs/productive-backup.md#approval-state).

```sh
cp shared_memory/approval_gate/config.example.json shared_memory/approval_gate/config.json
```

Add further projects through the Basic Memory CLI:

```sh
BASIC_MEMORY_CONFIG_DIR="$HOME/SharedMemory/state" BASIC_MEMORY_FORCE_LOCAL=true \
  uv run --locked --no-sync basic-memory project add my-project \
  "$HOME/SharedMemory/notes/projects/my-project"
```

#### Generate Codex and OpenCode snippets

```sh
uv run --locked --no-sync python -m shared_memory.approval_gate.snippet \
  --client codex --config shared_memory/approval_gate/config.json

uv run --locked --no-sync python -m shared_memory.approval_gate.snippet \
  --client opencode --config shared_memory/approval_gate/config.json
```

Merge the output into `~/.codex/config.toml` or
`~/.config/opencode/opencode.jsonc`. For an existing `basic_memory` entry,
update `command` and `args` (Codex) or `command` and `codemode: false`
(OpenCode), and keep existing tool permissions. Put the OpenCode defaults before
existing permission rules so those still take precedence. A project-local
`basic_memory` entry overrides the global one, so check which entry applies.

**Claude Code**

Register the gate in user scope; remove an existing entry first with
`claude mcp remove --scope user basic_memory`.

```sh
claude mcp add --scope user --transport stdio basic_memory \
  -- "/path/to/uv" run --directory "/path/to/checkout" --locked --no-sync \
    shared-memory-approval-gate --config "/path/to/checkout/shared_memory/approval_gate/config.json"
```

Merge these rules into `~/.claude/settings.json` to match the tool set of the
other clients, and recheck the tool list after Basic Memory updates.

```json
{
  "permissions": {
    "deny": [
      "mcp__basic_memory__bm_context",
      "mcp__basic_memory__bm_delete",
      "mcp__basic_memory__bm_edit",
      "mcp__basic_memory__bm_find",
      "mcp__basic_memory__bm_list",
      "mcp__basic_memory__bm_man",
      "mcp__basic_memory__bm_move",
      "mcp__basic_memory__bm_project_delete",
      "mcp__basic_memory__bm_schema"
    ]
  }
}
```

### Verify

Restart the clients and check that `bm_project` lists `personal` and `example`.
Ask one client to propose a short durable note in `example`: it should return a
proposal and an approval command, and the note must not exist yet. Run the
command in your own terminal, confirm, and ask another client to find the note.
For daily use, give every client the
[shared instructions](docs/client-connections.md#tool-surface-and-instructions)
and the [handover lifecycle rules](docs/shared-memory-lifecycle.md).

## Architecture

`shared_memory/approval_gate/` holds the MCP proxy and the owner approval CLI,
`shared_memory/ops/` holds `memory-ops`, and `tests/` mirrors both.
[Component diagram](docs/component-diagram.md) ·
[Decision records](docs/adr/)
