# Client connections

Codex, OpenCode and Claude Code connect to the native Basic Memory service and
the external store at `$HOME/SharedMemory` through the approval gate.

## Configuration

This checkout is all a client connection needs. Follow the
[quick start](../README.md#quick-start): run `uv sync --locked`, create the
store with `uv run --locked --no-sync memory-ops init`, copy
`shared_memory/approval_gate/config.example.json` to
`shared_memory/approval_gate/config.json` and generate each client's entry with the
[snippet generator](../README.md#generate-codex-and-opencode-snippets). Verify the proxy against
disposable stores with
`uv run --locked --no-sync pytest -m integration tests/shared_memory/approval_gate`.

Check the effective server entry, including any project-local override, to see
which command a client will use. Switching productive clients requires explicit
owner approval. After a switch,
restart each affected client and check that `bm_project` with `command="list"`
returns the expected projects. To verify the gate, propose a synthetic durable
note in a disposable project. Check that the client receives a proposal and the
note is absent while approval is pending.

## Launchers

`uv sync --locked` installs two commands into the checkout's `.venv/bin`.
`shared-memory-approval-gate` starts the gate in front of the native server and
requires terminal approval for durable writes. The snippet generator uses it.
`shared-memory-mcp` is an alias for the same gate. The launcher reads
`shared_memory/approval_gate/config.json` or the file given with `--config` or
`SHARED_MEMORY_APPROVAL_CONFIG`. It sets private file permissions and requires
an existing store configuration. It enforces local routing and
FastEmbed, leaving search mode to Basic Memory. With no configured default,
Basic Memory uses hybrid search when the vector runtime is available and text
search otherwise. The launcher disables reranking, automatic updates and
Logfire and uses polling-based file watching.

The native process inherits only `HOME`, `PATH`, `TMPDIR`, `LANG`, `LC_ALL`
and `LC_CTYPE` from the launcher or owner CLI. Set any additional settings the
native process needs, such as `BASIC_MEMORY_CONFIG_DIR`, in the gate
configuration's `env` object. Do not put model credentials there.

## Build embeddings for an existing store

When moving a text-only store to hybrid search, remove `default_search_type`
(previously `"text"`) from the store's `state/config.json` and
`BASIC_MEMORY_DEFAULT_SEARCH_TYPE` from the launcher configuration's `env`
object if set there. Leave the mode unset rather than setting it to `hybrid`
so the native text fallback still works.

Build the missing vectors from the checkout root. FastEmbed can download the
model on first use and caches it under the store's state directory by default.
The owner approval process uses local model files only, so a cold cache cannot
start a download while the CLI waits for the write reply.

```sh
BASIC_MEMORY_CONFIG_DIR="$HOME/SharedMemory/state" \
BASIC_MEMORY_FORCE_LOCAL=true \
BASIC_MEMORY_SEMANTIC_EMBEDDING_PROVIDER=fastembed \
BASIC_MEMORY_RERANKER_ENABLED=false \
  uv run --locked --no-sync basic-memory reindex --embeddings
```

Restart the client to pick up the new launcher settings. Use a scoped
`bm_search` without `mode` for topic recall and `mode="text"` for exact terms
or to retry a query when semantic search is unavailable.

## Optional dotfiles configuration

Client configuration and shared instructions can live in a personal dotfiles
repository, shown here as `/path/to/dotfiles`. Other setups do not need it.

| File | Purpose |
| --- | --- |
| `/path/to/dotfiles/agents/AGENTS.md` | One set of recall, project-scope, source, approval and conflict instructions, linked to both clients |
| `/path/to/dotfiles/opencode/opencode.jsonc` | Global OpenCode connection and tool permissions, linked from `~/.config/opencode/opencode.jsonc` |
| `/path/to/dotfiles/codex/shared-memory.toml` | Mergeable Codex server template; replace its absolute-path placeholder before use |
| `$CODEX_HOME/config.toml`, normally `~/.codex/config.toml` | Actual Codex connection, merged without replacing unrelated machine settings |

OpenCode expands `{env:HOME}` in the launcher command using its
[configuration substitution](https://opencode.ai/docs/config/#env-vars).
Codex receives the resolved absolute launcher path. Its server is optional
(`required=false`) so memory startup failure does not block other work; tool
approval mode remains `approve`. Memory content, SQLite state and model caches
stay outside the dotfiles repository and Git.

## Tool surface and instructions

Clients expose exactly these Basic Memory tools for ordinary sessions:
`bm_project`, `bm_search`, `bm_read`, `bm_write`. Native checksum-conditional
updates use `bm_write`; delete and other native tools are not exposed.
OpenCode keeps a wildcard deny and allows only these four exceptions. Ordinary
coding tools remain available.

The shared instructions require project discovery, personal plus current-project
recall at startup and as new topics arise, explicit active scopes, reading
relevant hits, sources and conflict reporting, and visible nonblocking outages.
Topic queries use hybrid search and exact lookups use text search.
Durable findings and preferences require presenting concrete content and receiving
explicit owner approval before saving. Temporary saves need no individual approval.
The gate enforces terminal approval on its MCP write path.
Seven-day inactivity and archive rules are caller responsibilities; see the
[handover lifecycle](shared-memory-lifecycle.md).
