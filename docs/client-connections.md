# Client connections

Codex, OpenCode and Claude Code reach Basic Memory and the store at
`$HOME/SharedMemory` through the approval gate. Set up each client as described
in the [quick start](../README.md#quick-start).

## Configuration

Check the effective server entry of each client, including project-local
overrides. Switching productive clients requires explicit owner approval. After
a switch, restart the clients and verify the gate as in the quick start, using
a disposable project. The proxy's own tests run against disposable stores:

```sh
uv run --locked --no-sync pytest -m integration tests/shared_memory/approval_gate
```

## Launcher

`shared-memory-approval-gate` reads `shared_memory/approval_gate/config.json`,
or the file given with `--config` or `SHARED_MEMORY_APPROVAL_CONFIG`, and
requires an existing store. It sets private file permissions and starts the
native server with local routing, FastEmbed, polling file watching and no
reranking, automatic updates or Logfire. It leaves the search mode unset, so
Basic Memory uses hybrid search when vectors are available and text otherwise.

The native process inherits only `HOME`, `PATH`, `TMPDIR`, `LANG`, `LC_ALL` and
`LC_CTYPE`. Put any other setting it needs, such as `BASIC_MEMORY_CONFIG_DIR`,
in the `env` object of the gate configuration, but no model credentials.

## Build embeddings for an existing store

To move a text-only store to hybrid search, remove `default_search_type` from
the store's `state/config.json` and `BASIC_MEMORY_DEFAULT_SEARCH_TYPE` from the
gate configuration's `env`. Leave the mode unset rather than `hybrid`, so the
native text fallback keeps working. Then build the vectors from the checkout
root; FastEmbed downloads the model on first use into the store's state
directory:

```sh
BASIC_MEMORY_CONFIG_DIR="$HOME/SharedMemory/state" \
BASIC_MEMORY_FORCE_LOCAL=true \
BASIC_MEMORY_SEMANTIC_EMBEDDING_PROVIDER=fastembed \
BASIC_MEMORY_RERANKER_ENABLED=false \
  uv run --locked --no-sync basic-memory reindex --embeddings
```

Approved writes run with local model files only, so a cold cache cannot start a
download while the owner CLI waits. Restart the clients afterwards.

## Optional dotfiles configuration

Client configuration and shared instructions can live in a personal dotfiles
repository, shown here as `/path/to/dotfiles`. Other setups do not need it.

| File | Purpose |
| --- | --- |
| `/path/to/dotfiles/agents/AGENTS.md` | One set of recall, project-scope, source, approval and conflict instructions, linked to both clients |
| `/path/to/dotfiles/opencode/opencode.jsonc` | Global OpenCode connection and tool permissions, linked from `~/.config/opencode/opencode.jsonc` |
| `/path/to/dotfiles/codex/shared-memory.toml` | Mergeable Codex server template; replace its absolute-path placeholder before use |
| `$CODEX_HOME/config.toml`, normally `~/.codex/config.toml` | Actual Codex connection, merged without replacing unrelated machine settings |

OpenCode expands `{env:HOME}` in the launcher command through its
[configuration substitution](https://opencode.ai/docs/config/#env-vars); Codex
gets the resolved absolute path. The Codex server is optional
(`required=false`), so a memory outage does not block other work, and its tool
approval mode stays `approve`. Memory content, SQLite state and model caches
stay out of the dotfiles repository.

## Tool surface and instructions

Clients expose only `bm_project`, `bm_search`, `bm_read` and `bm_write`;
checksum-conditional updates go through `bm_write`. OpenCode denies
`basic_memory_*` by default and allows exactly these four.

The shared instructions require:

- project discovery, and recall from `personal` plus the current project at
  startup and whenever a new topic comes up, with explicit scopes;
- hybrid search for topics and `mode="text"` for exact terms or when semantic
  search is unavailable;
- reading relevant hits, citing sources, reporting conflicts and reporting
  outages without blocking other work;
- explicit owner approval of concrete content before saving durable findings or
  preferences, which the gate enforces in the terminal; temporary saves need no
  individual approval.

The seven-day inactivity and archive rules are the client's responsibility; see
the [handover lifecycle](shared-memory-lifecycle.md).
