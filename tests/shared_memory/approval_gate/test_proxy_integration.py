import json
import os
import signal
import subprocess
import sys
from pathlib import Path
from queue import Queue
from threading import Thread

import pytest

from shared_memory.approval_gate.proposals import list_proposals
from tests.shared_memory.approval_gate.support import DURABLE, PROJECT_ID, make_config, temporary_content


def read_reply(replies, expected_id):
    while True:
        line = replies.get(timeout=25)
        assert line, "proxy closed before replying"
        reply = json.loads(line)
        if reply.get("id") == expected_id:
            return reply


def test_integration_proxy_gates_writes_and_allows_only_supported_tools(tmp_path, native):
    native_command, log = native
    config = make_config(tmp_path, native_command)
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "native_command": native_command,
                "proposals_dir": config.proposals_dir.name,
                "audit_log": config.audit_log.name,
                "ttl_hours": 24,
            }
        )
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "shared_memory.approval_gate.proxy", "--config", str(config_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1,
        cwd=Path(__file__).resolve().parents[3],
    )
    assert process.stdin is not None and process.stdout is not None
    replies: Queue[str] = Queue()

    def receive():
        assert process.stdout is not None
        for line in process.stdout:
            replies.put(line)
        replies.put("")

    Thread(target=receive, daemon=True).start()
    try:

        def send(message):
            process.stdin.write(json.dumps(message) + "\n")
            process.stdin.flush()

        send({"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
        assert "result" in read_reply(replies, 1)

        durable_args = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
        send(
            {
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": "bm_write", "arguments": durable_args},
            }
        )
        reply = read_reply(replies, 2)
        assert not reply["result"]["isError"]
        assert "shared_memory.approval_gate.cli" in reply["result"]["content"][0]["text"]

        send({"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "bm_search", "arguments": {}}})
        assert "result" in read_reply(replies, 3)

        edit = {"jsonrpc": "2.0", "id": 10, "method": "tools/call", "params": {"name": "bm_edit", "arguments": {}}}
        send(edit)
        assert read_reply(replies, 10)["result"]["isError"]
        send(
            {
                "jsonrpc": "2.0",
                "id": 11,
                "method": "tools/call",
                "params": {"name": "bm_project", "arguments": {"command": "create"}},
            }
        )
        assert read_reply(replies, 11)["result"]["isError"]

        temporary_args = {"content": temporary_content(), "project": "personal", "identifier": "temporary/handover.md"}
        send(
            {
                "jsonrpc": "2.0",
                "id": 4,
                "method": "tools/call",
                "params": {"name": "bm_write", "arguments": temporary_args},
            }
        )
        assert "result" in read_reply(replies, 4)

        batched_write = {
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "bm_write", "arguments": durable_args},
        }
        legit = {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "bm_search", "arguments": {}}}
        send([batched_write, edit | {"id": 12}, legit])
        assert read_reply(replies, 5)["result"]["isError"]
        assert read_reply(replies, 12)["result"]["isError"]
        assert "result" in read_reply(replies, 6)

        send(
            {
                "jsonrpc": "2.0",
                "id": 7,
                "method": "tools/call",
                "params": {"name": "bm_write", "arguments": temporary_args | {"expected_checksum": "revision"}},
            }
        )
        failure = read_reply(replies, 7)["result"]
        assert failure["isError"]
        assert "Handover lookup failed" in failure["content"][0]["text"]

        config.audit_log.unlink()
        config.audit_log.mkdir()
        send(
            {
                "jsonrpc": "2.0",
                "id": 8,
                "method": "tools/call",
                "params": {"name": "bm_write", "arguments": durable_args | {"identifier": "another.md"}},
            }
        )
        failure = read_reply(replies, 8)["result"]
        assert failure["isError"]
        assert config.audit_log.name in failure["content"][0]["text"]

        send({"jsonrpc": "2.0", "id": 9, "method": "tools/call", "params": {"name": "bm_search", "arguments": {}}})
        assert not read_reply(replies, 9)["result"]["isError"]
    finally:
        process.stdin.close()
        try:
            process.wait(timeout=15)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=5)

    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert not any(entry.get("call") == "bm_edit" for entry in calls)
    assert all(entry["arguments"]["command"] == "list" for entry in calls if entry.get("call") == "bm_project")
    written = [entry["arguments"] for entry in calls if "call" in entry and entry["call"] == "bm_write"]
    assert written == [temporary_args | {"project": PROJECT_ID, "overwrite": False}]
    (proposal,) = list_proposals(config)
    assert proposal.arguments["identifier"] == "decision.md"


def test_integration_pending_write_does_not_hold_up_later_messages(tmp_path, native):
    native_command, log = native
    config = make_config(tmp_path, native_command)
    config_path = tmp_path / "config.json"
    config_path.write_text(
        json.dumps(
            {
                "native_command": native_command,
                "proposals_dir": config.proposals_dir.name,
                "audit_log": config.audit_log.name,
                "env": {"APPROVAL_GATE_FAKE_MODE": "bm_project"},
            }
        )
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "shared_memory.approval_gate.proxy", "--config", str(config_path)],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        text=True,
        bufsize=1,
        cwd=Path(__file__).resolve().parents[3],
    )
    assert process.stdin is not None and process.stdout is not None
    replies: Queue[str] = Queue()
    Thread(target=lambda: [*map(replies.put, process.stdout), replies.put("")], daemon=True).start()
    temporary_args = {
        "content": temporary_content(),
        "project": "personal",
        "identifier": "temporary/handover.md",
        "expected_checksum": "revision",
    }
    messages = [
        {
            "jsonrpc": "2.0",
            "id": 1,
            "method": "tools/call",
            "params": {"name": "bm_write", "arguments": temporary_args},
        },
        {"jsonrpc": "2.0", "id": 2, "method": "tools/call", "params": {"name": "bm_search", "arguments": {}}},
    ]
    try:
        for message in messages:
            process.stdin.write(json.dumps(message) + "\n")
        process.stdin.flush()

        first = json.loads(replies.get(timeout=10))
    finally:
        process.kill()
        process.wait(timeout=5)

    assert first["id"] == 2 and not first["result"]["isError"]


@pytest.mark.parametrize("mode", ["normal", "proxy_shutdown", "bm_project"])
def test_integration_proxy_shutdown_on_client_eof(tmp_path, native, mode):
    config = make_config(tmp_path, native[0]).model_copy(update={"env": {"APPROVAL_GATE_FAKE_MODE": mode}})
    config_path = tmp_path / "config.json"
    config_path.write_text(config.model_dump_json())
    identifier = "temporary/handover.md"
    content = temporary_content()
    request = {
        "jsonrpc": "2.0",
        "id": 1,
        "method": "tools/call",
        "params": {
            "name": "bm_write",
            "arguments": {"content": content, "identifier": identifier, "project": "personal"},
        },
    }
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            "from shared_memory.approval_gate import native, proxy; "
            "native.SHUTDOWN_TIMEOUT = 1; raise SystemExit(proxy.main())",
            "--config",
            str(config_path),
        ],
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        start_new_session=True,
    )
    try:
        stdout, stderr = process.communicate(json.dumps(request) + "\n", timeout=10)
    except subprocess.TimeoutExpired:
        os.killpg(process.pid, signal.SIGKILL)
        process.communicate(timeout=5)
        raise

    if mode == "bm_project":
        assert process.returncode != 0
        assert not stdout
        assert "Timed out draining pending writes" in stderr
        return

    assert not json.loads(stdout)["result"]["isError"]
    if mode == "normal":
        assert process.returncode == 0
        assert (tmp_path / identifier).read_text() == content
    else:
        assert process.returncode != 0
        assert "timed out during graceful shutdown" in stderr
