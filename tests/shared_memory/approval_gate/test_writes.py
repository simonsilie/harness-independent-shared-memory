import asyncio
from typing import Any

import pytest

from shared_memory.approval_gate import ProposalError
from shared_memory.approval_gate.writes import (
    DIRECTORY_ALIASES,
    PROJECT_ALIASES,
    NativeCall,
    ProjectListing,
    aliased,
    effective_metadata,
    pin_durable_target,
    temporary_arguments,
)
from tests.shared_memory.approval_gate.support import DURABLE, PROJECT_ID, STAMP, temporary_content


def test_integration_temporary_requires_metadata_and_safe_target(tmp_path):
    listing: ProjectListing = {
        "projects": [{"name": "personal", "external_id": PROJECT_ID, "source": "local", "local_path": str(tmp_path)}]
    }

    async def call_native(_name, _arguments) -> dict[str, Any]:
        return dict(listing)

    args = {"content": temporary_content(), "identifier": "temporary/handover.md", "project": "personal"}
    assert asyncio.run(temporary_arguments(args, listing, call_native))
    assert asyncio.run(temporary_arguments(args | {"identifier": "personal/handovers/note.md"}, listing, call_native))
    assert asyncio.run(
        temporary_arguments(
            args | {"identifier": None, "directory": "temporary", "title": "Note"}, listing, call_native
        )
    )
    for overrides in (
        {"content": DURABLE},
        {"metadata": '{"kind":"durable"}'},
        {"content": temporary_content().replace("status: active", "status: archived")},
        {"content": temporary_content().replace(STAMP, "not-a-date")},
    ):
        assert asyncio.run(temporary_arguments(args | overrides, listing, call_native)) is None
    for target in (
        "durable/temporary/../../durable/decision.md",
        "temporary/../durable/decision.md",
        "/example/temporary/decision.md",
        "durable/x.md",
        "temporary\\handover.md",
        "..",
    ):
        assert asyncio.run(temporary_arguments(args | {"identifier": target}, listing, call_native)) is None, target


RESOLVABLE_TARGETS = [
    ("Team Personal", "temporary/note.md"),
    ("team-personal", "temporary/note.md"),
    (PROJECT_ID, "temporary/note.md"),
    ("personal", "team-personal/temporary/note.md"),
]
UNRESOLVABLE_TARGETS = [
    ("personal", "alpha/temporary/note.md"),
    ("missing", "temporary/note.md"),
]


@pytest.mark.parametrize(("project", "identifier"), RESOLVABLE_TARGETS)
def test_temporary_write_resolves_project(
    listing: ProjectListing, call_native: NativeCall, project: str, identifier: str
) -> None:
    sut = temporary_arguments
    args = {"content": temporary_content(), "identifier": identifier, "project": project}

    forwarded = asyncio.run(sut(args, listing, call_native))

    assert forwarded is not None and forwarded["project"] == PROJECT_ID


@pytest.mark.parametrize(("project", "identifier"), UNRESOLVABLE_TARGETS)
def test_temporary_write_with_unresolvable_project_needs_approval(
    listing: ProjectListing, call_native: NativeCall, project: str, identifier: str
) -> None:
    sut = temporary_arguments
    args = {"content": temporary_content(), "identifier": identifier, "project": project}

    forwarded = asyncio.run(sut(args, listing, call_native))

    assert forwarded is None


@pytest.mark.parametrize(("project", "identifier"), RESOLVABLE_TARGETS)
def test_durable_write_resolves_project(listing: ProjectListing, project: str, identifier: str) -> None:
    sut = pin_durable_target
    args = {"content": DURABLE, "identifier": identifier, "project": project}

    _, pinned = sut(args, listing)

    assert pinned["project"] == PROJECT_ID


@pytest.mark.parametrize(("project", "identifier"), UNRESOLVABLE_TARGETS)
def test_durable_write_refuses_unresolvable_project(listing: ProjectListing, project: str, identifier: str) -> None:
    sut = pin_durable_target
    args = {"content": DURABLE, "identifier": identifier, "project": project}

    with pytest.raises(ProposalError):
        sut(args, listing)


def test_constrained_session_blocks_temporary_writes(listing: ProjectListing, call_native: NativeCall) -> None:
    sut = temporary_arguments
    listing["constrained_project"] = "personal"
    args = {"content": temporary_content(), "identifier": "temporary/note.md", "project": "personal"}

    forwarded = asyncio.run(sut(args, listing, call_native))

    assert forwarded is None


def test_aliased_follows_basic_memory_precedence() -> None:
    assert aliased({"dir": "b", "folder": "a"}, DIRECTORY_ALIASES) == "a"
    assert aliased({"directory": None, "folder": "a"}, DIRECTORY_ALIASES) is None
    assert aliased({}, PROJECT_ALIASES) is None


def test_malformed_frontmatter_is_reported():
    with pytest.raises(ProposalError, match="Malformed note frontmatter"):
        effective_metadata({"content": "---\ntitle: [unclosed\n---\nbody"})
