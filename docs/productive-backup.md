# Backup and restoration

Back up the store to a destination outside repositories and indexed note roots,
and restore into a separate directory. This implements the local recovery
requirement of [ADR 0006](adr/0006-local-memory-outside-version-control.md).
Use [portable export](portable-export.md) for a copy that does not depend on
Basic Memory.

## Backup

Choose a fresh identifier for each backup and run from this checkout:

```sh
uv run --locked memory-ops backup \
  "$HOME/SharedMemory" "$HOME/SharedMemoryBackups/<identifier>"
```

On success the destination path is the last line on stdout. Take a snapshot
after meaningful memory updates and before upgrading Basic Memory; nothing runs
on a schedule, and a copy on the same disk does not protect against losing it.

The snapshot contains the SQLite database, taken with the online backup API,
every local project tree, the ignore rules, the configuration, the observation
log and the approval state. Runtime logs, watcher status and SQLite sidecars
are left out. Before publishing, backup checks in a private staging directory
that the database is intact and that every indexed note matches its file. It
also rejects Markdown the native scanner would index but that is missing from
the database. If concurrent writes cause a mismatch, backup fails; retry at the
same destination once the writes have settled.

The finished snapshot appears atomically and never replaces an existing path.
Its `manifest.json` lists the SHA-256 of every file. Files are `0600`,
directories `0700`. Project paths are relative to the snapshot root, the
original configuration is kept as `state/config.original.json`, and the
database uses rollback-journal mode so inspecting it cannot change covered
files. The snapshot is for recovery with the same Basic Memory version only.

A damaged observation log, proposal or audit log produces a warning, and the
snapshot keeps the original bytes.

## Approval state

Backup reads the gate's default configuration,
`shared_memory/approval_gate/config.json`, when it points to the source store.
For a gate configured from another file, pass `--approval-config <path>` or set
`SHARED_MEMORY_APPROVAL_CONFIG`; a selected configuration for a different store
is rejected. Without either, backup uses `<store-root>/approvals` and
`<store-root>/approval-audit.jsonl`. `--no-default-approval-config` skips a
damaged default configuration.

Snapshots always store proposals and the audit log at those standard relative
paths. Backup holds the gate's locks while copying them and aborts if the gate
initializes its state meanwhile.

On restore:

- A healthy audit log stays unchanged. Damaged proposals and a damaged audit log
  move to `approvals/damaged-*`, which the CLI does not read. A damaged
  observation log moves to `state/observations-damaged/damaged-*/`, and a fresh
  log starts at the usual path.
- Every `pending` proposal becomes `closed_by_recovery`, with `closed_from_status`
  and `closed_at`, so it can no longer be approved. Submit the write again if it
  is still wanted.
- `applying` and `outcome_unknown` proposals keep their status and cannot be
  approved either. Check the restored store before resubmitting.
- Other proposals stay as history until the owner CLI's `prune` command moves
  them, along with expired pending ones, to `approvals/archive/`, which snapshots
  include.

The gate configuration is not part of the snapshot. When activating a restored
store, point `BASIC_MEMORY_CONFIG_DIR` to `<destination>/state`, `proposals_dir`
to `<destination>/approvals` and `audit_log` to
`<destination>/approval-audit.jsonl`. See
[ADR 0015](adr/0015-recovery-retains-approval-evidence.md) for the reasoning.

## Restore

Restore only into a new destination, and never start Basic Memory on the
backup itself:

```sh
uv run --locked memory-ops restore \
  "$HOME/SharedMemoryBackups/<identifier>" \
  "$HOME/SharedMemoryRecovery/<identifier>"
```

Restore copies the backup to a private staging directory, verifies the full
manifest there, rewrites the project paths in SQLite and the configuration, and
publishes the result atomically. If the snapshot came back from mutable storage,
also pass the SHA-256 of its `manifest.json` obtained over a trusted channel:

```sh
uv run --locked memory-ops restore \
  --expected-manifest-digest <digest> \
  "$HOME/SharedMemoryBackups/<identifier>" \
  "$HOME/SharedMemoryRecovery/<identifier>"
```

To rebuild the text index, scope every native command to the destination:

```sh
BASIC_MEMORY_CONFIG_DIR="$HOME/SharedMemoryRecovery/<identifier>/state" \
BASIC_MEMORY_HOME="$HOME/SharedMemoryRecovery/<identifier>/notes/personal" \
BASIC_MEMORY_FORCE_LOCAL=true \
uv run --locked --no-sync basic-memory reindex --full --search
```

Snapshots keep the search settings and existing vectors. For an older text-only
snapshot, [build the embeddings](client-connections.md#build-embeddings-for-an-existing-store)
with `BASIC_MEMORY_CONFIG_DIR` set to the restored `state` directory. Reindexing
refreshes technical timestamps but keeps note bodies, checksums, revisions and
lifecycle metadata such as `last_activity`.

## Activate the restored store

Close the affected client sessions and point their gate at the
[restored paths](#approval-state). Pass
`<destination>/observations/observations.jsonl` to the
[observation append recipe](shared-memory-observations.md#append-recipe) in the
shared client instructions. Replace each client's sandbox write permission for
observations with exactly `<destination>/observations`, and keep the store root,
notes, state and approval paths outside the writable roots.

Start fresh sessions. After the next real handover observation, confirm that it
appears in the restored log and in the next backup.
