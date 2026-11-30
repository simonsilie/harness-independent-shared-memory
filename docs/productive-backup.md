# Backup and restoration

Back up the store to a destination outside repositories and indexed note roots,
and restore into a separate directory. This implements the local recovery
requirement in
[ADR 0006](adr/0006-local-memory-outside-version-control.md); portable export
is covered separately in [portable export](portable-export.md).

## Procedure

Use the locked Basic Memory 1.0.0 project environment. From this checkout,
choose a fresh identifier for each backup and run:

```sh
uv run --locked memory-ops backup \
  "$HOME/SharedMemory" "$HOME/SharedMemoryBackups/<identifier>"
```

On success, `ops` prints the destination path as the last stdout line.

This is an on-demand local procedure: take a new snapshot after meaningful memory
updates and before changing the installed memory software. No scheduler or
retention deletion is installed. A copy on the same computer does not protect
against loss of that computer or its disk.

Backup, restore and [portable export](portable-export.md) are bundled as the
three stable commands of the [``ops`` package](../shared_memory/ops). The
[implementation](../shared_memory/ops/recovery.py) uses SQLite's online
backup API, including committed WAL data, rather than copying a live database
file. It copies all configured local project trees, empty directories, the
ignore rules, configuration, observation log and the approval gate's state. The
observation log is read under a shared lock compatible with the writers'
exclusive locks. Its snapshot is independent of the database transaction;
observations do not participate in native note transactions. Runtime logs,
watcher status and SQLite sidecars are excluded.

A damaged observation log produces a warning. The snapshot preserves its
original bytes. Restore moves the damaged log to
`state/observations-damaged/damaged-*/observations.jsonl` and starts a fresh
log at the usual path. Subsequent backups retain the quarantined log.

In a private directory next to the destination, it verifies database integrity,
foreign keys, project associations and each indexed note against its canonical
database content and checksum. It also rejects unindexed Markdown that the native
scanner would index using the snapshot's `.bmignore` and each project's
`.gitignore`. Ignored files are still copied. Concurrent note or configuration
changes that cause disagreement fail the backup. Retry with the same destination
once the writes have settled. The backup appears at its final path after
validation and manifest creation. Publication fails if the destination appears
while the backup is running. The manifest lists SHA-256 digests of all payload
files. Files are private (`0600`), directories `0700`.

The snapshot database uses rollback-journal mode so later read-only inspection
cannot mutate WAL/SHM files covered by the manifest. Project paths in its database
and effective configuration are relative to the snapshot root; the original
configuration is retained separately as `state/config.original.json`. All native
tables, identities, history and lifecycle frontmatter are retained. The snapshot
is for same-version recovery. Use OKF for portable export across implementations.

## Approval state

Backup reads the gate's default configuration
(`shared_memory/approval_gate/config.json`) when it points to the source store.
For a gate configured from a different file, use `backup --approval-config <path>`
or set `SHARED_MEMORY_APPROVAL_CONFIG` to the same file used by the gate.
Backup rejects an explicitly selected configuration that points to a different
store. Without a matching default configuration or an explicit selection, it
uses the standard paths `<store-root>/approvals` and
`<store-root>/approval-audit.jsonl`.
Use `backup --no-default-approval-config` to skip automatic discovery if the
default configuration is damaged. A configuration selected with
`--approval-config` or `SHARED_MEMORY_APPROVAL_CONFIG` still takes precedence.

Snapshots store proposals and the audit log at those standard relative paths,
regardless of their source paths. Backup takes the gate's proposal and audit locks when
present and checks the JSON records before publication. A damaged proposal or
audit record produces a warning, and the snapshot preserves its original bytes.
If the gate creates its proposal lock while backup is copying approval state,
backup aborts so the operator can retry. The manifest covers the approval files
like every other payload file.

Restore retains a healthy audit log unchanged. It moves damaged proposal files
and a damaged audit log into an `approvals/damaged-*` directory and reports that
location. The CLI does not load proposals from that directory. The next approval
event creates a fresh audit log if the previous one was moved. Subsequent
snapshots include the quarantined evidence.

Restore closes each valid `pending` proposal as `closed_by_recovery` and records
`closed_from_status` and `closed_at`. The approval CLI accepts only `pending`, so a recovered proposal
cannot be approved. Proposals in `applying` or `outcome_unknown` keep that status
and also cannot be approved; check the restored store before submitting the write
again. Approved, rejected, refused and closed proposals remain as history until
the owner runs the approval CLI's `prune` command, which moves them and expired
pending proposals into `approvals/archive/`. Snapshots include that directory. If a
write is still wanted after recovery, submit a new proposal.

The gate configuration is outside the snapshot. During activation, point it at
the restored paths: `BASIC_MEMORY_CONFIG_DIR` to `<destination>/state`,
`proposals_dir` to `<destination>/approvals`, and `audit_log` to
`<destination>/approval-audit.jsonl`. The decision is recorded in
[ADR 0015](adr/0015-recovery-retains-approval-evidence.md).

Restore only into a new, separate destination:

```sh
uv run --locked memory-ops restore \
  "$HOME/SharedMemoryBackups/<identifier>" \
  "$HOME/SharedMemoryRecovery/<identifier>"
```

Restore requires a new destination. It checks the complete backup manifest on a
private copy of the files, before any project paths are rewritten, and sets the
final project paths in both SQLite and the configuration. After validating the
staged files, it publishes the directory atomically and refuses to replace an
existing destination. Never start native Basic
Memory on the backup itself. If a snapshot came back from mutable external
storage, obtain the SHA-256 of its `manifest.json` over a trusted channel and
pass it so the restored copy is checked against that value as well:

```sh
uv run --locked memory-ops restore \
  --expected-manifest-digest <digest> \
  "$HOME/SharedMemoryBackups/<identifier>" \
  "$HOME/SharedMemoryRecovery/<identifier>"
```

To rebuild and check the restored text index, scope every native command to
that destination, for example:

```sh
BASIC_MEMORY_CONFIG_DIR="$HOME/SharedMemoryRecovery/<identifier>/state" \
BASIC_MEMORY_HOME="$HOME/SharedMemoryRecovery/<identifier>/notes/personal" \
BASIC_MEMORY_FORCE_LOCAL=true \
uv run --locked --no-sync basic-memory reindex --full --search
```

The snapshot retains the store's persisted search settings and any existing
vectors. For an older text-only snapshot, follow the
[embedding rebuild steps](client-connections.md#build-embeddings-for-an-existing-store)
with `BASIC_MEMORY_CONFIG_DIR` pointing to the restored `state` directory.
Indexing refreshes technical database timestamps, including
`note_content.updated_at`, and preserves note bodies, checksums, revision
counters and authored lifecycle metadata such as `last_activity`.

## Activate the restored store

Close the affected client sessions and point their approval gate at the
[restored configuration](#approval-state). Update the shared client instructions
that invoke the [observation append recipe](shared-memory-observations.md#append-recipe)
to pass the absolute path `<destination>/observations/observations.jsonl`.
Replace the old observation write permission in each client's sandbox with
exactly `<destination>/observations`. Keep the store root, notes, state and
approval paths outside the writable roots.

Start fresh client sessions so they use both new paths. When a client next
records a real handover observation, confirm that it appears in the restored
log and in the next backup of `<destination>`.

## Tests

[Isolated integration tests](../tests/shared_memory/ops/test_recovery_integration.py)
cover active and archived fixtures, WAL-only committed data and two successive
restores. They preserve ignored Markdown in a natively indexed store and reject
unindexed Markdown eligible for indexing, corrupted payloads and existing restore
destinations. The approval-state cases preserve and quarantine damaged records,
retain the healthy audit log and terminal proposals, close a pending proposal as
`closed_by_recovery`, and confirm that neither it nor an `outcome_unknown`
proposal reaches confirmation after recovery.
Resubmitting the same write creates a new proposal instead of reusing either one.
