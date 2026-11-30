"""The only place this repository imports Basic Memory internals.

These modules are not a public API and can change in any release. Keeping the
imports here lets `tests/shared_memory/approval_gate/test_basic_memory_api.py` pin the
behavior the gate and `memory-ops` rely on, so an upgrade fails there with a targeted test.
"""

from basic_memory.file_utils import ParseError, has_frontmatter, parse_frontmatter
from basic_memory.ignore_utils import DEFAULT_IGNORE_PATTERNS
from basic_memory.ignore_utils import _parse_ignore_pattern_line as parse_ignore_pattern_line
from basic_memory.index.local_project import scan_local_project_index_files
from basic_memory.mcp.project_context_identifiers import split_project_permalink_prefix
from basic_memory.mcp.tool_params import ProjectById, parse_project
from basic_memory.runtime.storage import RUNTIME_MARKDOWN_FILE_SUFFIXES, runtime_file_path_is_markdown_note
from basic_memory.schemas.memory import memory_url_path
from basic_memory.utils import coerce_dict, generate_permalink, resolve_path_within_root, valid_project_path_value

__all__ = [
    "DEFAULT_IGNORE_PATTERNS",
    "RUNTIME_MARKDOWN_FILE_SUFFIXES",
    "ParseError",
    "ProjectById",
    "coerce_dict",
    "generate_permalink",
    "has_frontmatter",
    "memory_url_path",
    "parse_frontmatter",
    "parse_ignore_pattern_line",
    "parse_project",
    "resolve_path_within_root",
    "runtime_file_path_is_markdown_note",
    "scan_local_project_index_files",
    "split_project_permalink_prefix",
    "valid_project_path_value",
]
