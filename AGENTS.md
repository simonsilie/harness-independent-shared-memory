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

If you hit a non-obvious problem during a session, propose where to record it
and wait for explicit approval; approval for one destination does not imply
approval for another. Check the docs and existing notes first, and capture only
what would trip up future sessions, framed as a positive convention.

- Record it next to the cause by default: a short comment on why in the code,
  a regression test, or the relevant guide in `docs/`.
- Use a Basic Memory note in this project for knowledge that spans files or
  sessions, with its source and project context.
- Add it to this file only if every session in this repository needs it
  without a lookup. Keep at most ten such learnings; merge or remove one to add
  another, and remove learnings whose referenced files have changed.
