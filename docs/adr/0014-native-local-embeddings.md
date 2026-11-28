# Use native local embeddings for topic recall

Use Basic Memory's FastEmbed provider and hybrid search so topic queries can
find relevant notes phrased differently. This supersedes the text-only rollout
in [ADR 0007](0007-model-independent-storage-and-text-search.md), which still
defines Markdown as authoritative and embeddings as a rebuildable index.
Use text search for exact terms, metadata-only handover inventory and the
read-only recall experiment.

Use the official Basic Memory wheel. The MCP approval gate controls project
creation independently of the search runtime. Historical text-only checks can be
reproduced from the revision recorded in the
[model-free operation report](https://github.com/simonsilie/harness-independent-shared-memory/blob/0825c022482c2b91a638c9301de64825209350b7/docs/archive/model-free-operation.md).
