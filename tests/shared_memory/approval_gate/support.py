"""Shared constants, helpers and the fake native server for the approval gate tests."""

from pathlib import Path
from typing import Any

from shared_memory.approval_gate.config import Config
from shared_memory.approval_gate.proposals import prepare
from shared_memory.approval_gate.writes import ProjectListing

DURABLE = "---\ntitle: Decision\nkind: durable\nstatus: active\nsource: session 42\n---\n\nKeep SQLite local.\n"
STAMP = "2000-01-01T00:00:00Z"
PROJECT_ID = "00000000-0000-4000-8000-000000000001"
OTHER_PROJECT_ID = "00000000-0000-4000-8000-000000000002"


LISTING: ProjectListing = {
    "projects": [
        {"name": "personal", "external_id": PROJECT_ID},
        {"name": "alpha", "external_id": OTHER_PROJECT_ID},
    ]
}


async def project_listing(_name, _arguments) -> dict[str, Any]:
    return dict(LISTING)


def temporary_content() -> str:
    return (
        f"---\ntitle: Handover\nkind: temporary\nstatus: active\nlast_activity: '{STAMP}'\n---\n\nResume this work.\n"
    )


def make_config(tmp_path: Path, native_command: list[str]) -> Config:
    config = Config(
        native_command=native_command,
        proposals_dir=tmp_path / "approvals",
        audit_log=tmp_path / "audit.jsonl",
        ttl_hours=24,
    )
    prepare(config)
    return config


FAKE_NATIVE = r"""
import hashlib
import json
import os
import signal
import sys
import time
from pathlib import Path

log = open(sys.argv[1], "a")
mode = os.getenv("APPROVAL_GATE_FAKE_MODE")
if mode == "approval_env":
    keys = (
        "UNRELATED_CLIENT_SETTING",
        "BASIC_MEMORY_AUTO_UPDATE",
        "BASIC_MEMORY_CONFIG_DIR",
        "BASIC_MEMORY_SEMANTIC_EMBEDDING_PROVIDER",
        "BASIC_MEMORY_DEFAULT_SEARCH_TYPE",
        "BASIC_MEMORY_FORCE_LOCAL",
        "HF_HUB_OFFLINE",
        "TMPDIR",
    )
    log.write(json.dumps({"env": {key: os.getenv(key) for key in keys}}) + "\n")
if mode == "proxy_shutdown":
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
target = None
projects = [{
    "name": "personal",
    "external_id": sys.argv[2],
    "source": "local",
    "local_path": str(Path(sys.argv[1]).parent),
}]
for line in sys.stdin:
    message = json.loads(line)
    method = message.get("method")
    log.write(json.dumps({"method": method, "id": message.get("id")}) + "\n")
    if method == "tools/call":
        params = message.get("params", {})
        log.write(json.dumps({"call": params.get("name"), "arguments": params.get("arguments")}) + "\n")
        result = {"content": [{"type": "text", "text": "ok"}], "isError": False}
        if params.get("name") == "bm_project":
            result["structuredContent"] = {"result": {"projects": projects}}
        if params.get("name") == "bm_read":
            result = {"content": [{"type": "text", "text": "Handover lookup failed"}], "isError": True}
        if params.get("name") == "bm_write" and mode == "unknown":
            result = {
                "content": [{"type": "text", "text": json.dumps({
                    "error": "OUTCOME_UNKNOWN", "message": "The write may have happened."
                })}],
                "isError": True,
            }
        elif params.get("name") == "bm_write":
            arguments = params["arguments"]
            content = arguments["content"].encode()
            target = Path(projects[0]["local_path"]) / arguments["identifier"]
            result["structuredContent"] = {"result": {
                "file_path": arguments["identifier"],
                "checksum": hashlib.sha256(content).hexdigest(),
            }}
            blocked_path = os.getenv("APPROVAL_GATE_FAKE_BLOCK_PATH")
            if blocked_path:
                Path(blocked_path).unlink()
                Path(blocked_path).mkdir()
    elif method == "initialize":
        result = {"protocolVersion": "2024-11-05", "capabilities": {}, "serverInfo": {"name": "fake", "version": "1"}}
    else:
        result = {}
    log.flush()
    if mode == "exit" and message.get("params", {}).get("name") == "bm_write":
        sys.exit(0)
    if mode in (method, message.get("params", {}).get("name")) and mode is not None:
        continue
    if "id" in message:
        sys.stdout.write(json.dumps({"jsonrpc": "2.0", "id": message["id"], "result": result}) + "\n")
        sys.stdout.flush()
if mode == "proxy_shutdown":
    time.sleep(60)
if target is not None:
    if mode == "shutdown":
        time.sleep(60)
    time.sleep(0.05)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_bytes(b"previous revision" if mode == "stale" else content)
"""
