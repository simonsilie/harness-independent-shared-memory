import asyncio
import json
from pathlib import Path

import pytest

from shared_memory.approval_gate import proxy
from shared_memory.approval_gate.writes import NativeCall, ProjectListing
from tests.shared_memory.approval_gate.support import (
    DURABLE,
    PROJECT_ID,
    make_config,
    project_listing,
    temporary_content,
)


def test_malformed_native_listing_is_a_visible_tool_error(
    tmp_path: Path, listing: ProjectListing, call_native: NativeCall
) -> None:
    sut = proxy.handle_write
    del listing["projects"][0]["external_id"]  # type: ignore[unsupported-delete]
    config = make_config(tmp_path, ["unused"])
    arguments = {"content": temporary_content(), "identifier": "temporary/note.md", "project": "personal"}
    request = {"id": 1, "params": {"name": "bm_write", "arguments": arguments}}

    response = asyncio.run(sut(request, config, tmp_path / "config.json", call_native))

    assert response.message["result"]["isError"]


async def empty_reply(_name, _arguments):
    return {}


def test_integration_malformed_write_is_a_visible_tool_error(tmp_path, native):
    config = make_config(tmp_path, native[0])
    request = {"id": 1, "params": {"arguments": {"content": DURABLE, "identifier": "decision.md"}}}
    response = asyncio.run(proxy.handle_write(request, config, tmp_path / "config.json", empty_reply))
    assert response.message["result"]["isError"]
    assert [json.loads(line)["event"] for line in config.audit_log.read_text().splitlines()] == ["write_refused"]


def test_integration_write_notification_returns_visible_proposal_id(tmp_path, native):
    config = make_config(tmp_path, native[0])
    response = asyncio.run(
        proxy.handle_write(
            {"params": {"arguments": {"content": DURABLE, "project": "personal"}}},
            config,
            tmp_path / "config.json",
            project_listing,
        )
    )
    assert response.message["result"]["isError"]
    assert "Proposal" in response.message["result"]["content"][0]["text"]


@pytest.mark.parametrize(
    ("content", "identifier"), [(DURABLE, "decision.md"), (temporary_content(), "temporary/handover.md")]
)
def test_integration_write_lists_projects_once(tmp_path, native, content, identifier):
    config = make_config(tmp_path, native[0])
    calls = []

    async def call_native(name, arguments):
        calls.append(name)
        return {
            "projects": [
                {"name": "personal", "external_id": PROJECT_ID, "source": "local", "local_path": str(tmp_path)}
            ]
        }

    arguments = {"content": content, "project": "personal", "identifier": identifier}
    request = {"id": 1, "params": {"arguments": arguments}}

    asyncio.run(proxy.handle_write(request, config, tmp_path / "config.json", call_native))

    assert calls == ["bm_project"]
