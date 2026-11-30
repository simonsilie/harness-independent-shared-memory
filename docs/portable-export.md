# Portable export

Export every project into storage outside repositories and indexed note roots,
as plain Markdown and YAML that any reader can open. This implements
[ADR 0009](adr/0009-portable-memory-export.md); for same-version recovery use
the [backup](productive-backup.md) instead.

## Export format

`basic-memory okf export` writes one OKF v0.2 bundle per project:

| Path in the export | Content |
| --- | --- |
| `bundles/<project>/index.md` | Bundle root with `okf_version: "0.2"` and links to the content folders |
| `bundles/<project>/<folder>/index.md` | Folder index listing the notes below it |
| `bundles/<project>/<folder>/<note>.md` | Note body, authored frontmatter and `bm.okf_export` extension |
| `bundles/<project>/log.md` | Best-effort change history |

The directory name and every permalink (`<project>/<folder>/<note>`) carry the
project, so no separate association file is needed. Lifecycle metadata such as
`kind`, `status` and `last_activity` is ordinary frontmatter and is exported
verbatim. Wiki links become standard Markdown links, and non-Markdown assets are
kept. Files are `0600`, directories `0700`.

## Procedure

A single project's bundle is not the complete store, so export all configured
projects at once:

```sh
uv run --locked memory-ops export \
  "$HOME/SharedMemory" "$HOME/SharedMemoryExports/<identifier>"
```

The bundles are staged next to the destination, which appears only after every
project succeeded. A failed export can be retried at the same destination. On
success the destination path is the last line on stdout, after the native
diagnostics.

Validate each bundle with
`uv run --locked --no-sync basic-memory okf check <bundle> --json`. The
[integration test](../tests/shared_memory/ops/test_export_integration.py) also
reads synthetic bundles without importing Basic Memory. Take a new export after
meaningful memory changes; nothing runs on a schedule.

## Limits

The export is a readable copy, not a backup. It has no native IDs, revisions or
database history, and no search indexes; importing it anywhere means rebuilding
them from the notes. Projects are exported one after another, so export while
no writes are in flight. Keep the export private, and remember that a copy on
the same computer does not protect against losing it.
