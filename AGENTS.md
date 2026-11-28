# Project: harness-independent-shared-memory

Tooling for Basic Memory as shared memory across Codex, OpenCode and Claude
Code. `shared_memory/approval_gate/` is the stdio MCP proxy that requires owner
approval for durable writes; `shared_memory/ops/` provides backup, restore and
portable export through `memory-ops`. The former recall evaluation remains in
the Git history.

For ordinary topic recall in this repository, omit `mode` to use the native
hybrid search default. Use `mode="text"` for exact terms and metadata-only
handover inventory. Keep the existing project scopes and activity filters.

Write all repository documentation in English.
Use synthetic data and placeholder paths in public documentation, tests and
fixtures. Keep live notes, machine configuration and raw run evidence outside
Git. Pass only the settings needed by a test when writing fixture configuration.

## Session Learnings

If you hit a non-obvious problem during a session — something that wasted time,
caused a wrong approach, or revealed a convention not documented here — propose
an update to AGENTS.md or the relevant skill and a concise note for the Basic
Memory shared-memory database before finishing. Include the supporting source
and relevant project context, and check for existing notes before proposing a
new one. Only capture things that would trip up future sessions, not one-off
issues. Frame learnings as positive conventions (what to do) rather than
reactive rules (what not to do). Wait for explicit approval before saving the
proposed updates; approval for one destination does not imply approval for the
others.

- Put the global OpenCode 2.4.1 configuration in
  `~/.config/opencode/opencode.jsonc`, then run `opencode mcp list` from another
  directory and check that `basic_memory` is connected. On 28 November 2026,
  the same snippet in `opencode.json` reported "No MCP servers configured".
- For standalone SQLite backups, close database connections and convert the
  copied snapshot to `journal_mode=DELETE` before computing its manifest.
  Verify that repeated reads and restores leave the backup unchanged: WAL/SHM
  sidecars can change even during read-only inspection (see
  `shared_memory/ops/recovery.py` and
  `tests/shared_memory/ops/test_recovery_integration.py::test_wal_snapshot_remains_reusable_after_reads`).
- Verify that the export reader works without Basic Memory by running it in a
  fresh Python process with imports of `basic_memory` and its submodules blocked.
  A before-and-after comparison of `sys.modules` can miss imports that reuse a
  module already cached by pytest (see `tests/shared_memory/ops/test_export_integration.py`).
- When reviewing MCP permissions, check permitted subcommands as well as tool
  names. In Basic Memory 1.0.0, `bm_project` supports both project discovery and
  project creation (see `basic_memory/mcp/tools/projects.py` in the installed
  package and the productive allowlist in `README.md`).
- When copying from a mutable source, anchor traversal to an open descriptor for
  a trusted root directory. Open children relative to their open parent with
  `O_NOFOLLOW | O_NONBLOCK`, check their type with `fstat()`, and read regular
  files through the same descriptor. Create the destination directory before
  copying entries so empty directories are preserved (see `shared_memory/ops/recovery.py`
  and `tests/shared_memory/ops/test_recovery_integration.py`).
- Verify stdio write gates by sending the request through the actual proxy to a
  disposable native store. Bound reply waits and assert the resulting store
  state (see `tests/shared_memory/approval_gate/test_native_integration.py`).
- After a native Basic Memory write in a short-lived stdio session, close stdin
  and wait for graceful exit with a deadline. Basic Memory drains accepted
  writes during shutdown. Check the Markdown after process exit in integration
  tests (see `shared_memory/approval_gate/native.py` and `tests/shared_memory/approval_gate/test_gate.py`).
- Verify the approved project UUID in the native session that will execute
  the write. `BASIC_MEMORY_MCP_PROJECT` can take precedence over an explicit
  UUID (see `tests/shared_memory/approval_gate/test_native_integration.py`).
- In stdio subprocess tests, set a deadline for each expected reply and
  terminate and reap the child on timeout. A live child can keep stdout open
  without replying. See the bounded reply in
  `tests/shared_memory/approval_gate/test_native_integration.py`.
