"""File-backed approval proposals and their audit log."""

import fcntl
import hashlib
import json
import os
import tempfile
import uuid
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterator, Literal

from pydantic import BaseModel, ConfigDict, ValidationError

from . import ProposalError, warn
from .config import Config
from .writes import ProjectListing, ToolArguments, effective_metadata, pin_durable_target

type ProposalStatus = Literal[
    "pending", "applying", "approved", "rejected", "refused", "outcome_unknown", "closed_by_recovery"
]


class Proposal(BaseModel):
    """A durable write bound to the owner's decision, stored as ``<id>.json`` in the proposals directory."""

    # Strict so a damaged file is refused instead of coerced into an approvable write.
    # Unknown fields are kept rather than dropped, so a re-save never loses approval evidence.
    model_config = ConfigDict(strict=True, validate_assignment=True, extra="allow")

    id: str
    status: ProposalStatus
    created_at: str
    expires_at: str
    project: str
    # Proposals from before project pinning lack it; approval asks for resubmission.
    project_external_id: str | None = None
    content: str
    content_hash: str
    source: str | None
    arguments: ToolArguments
    approved_at: str | None = None
    closed_from_status: str | None = None
    closed_at: str | None = None


# Recovery closes restored pending proposals directly in the snapshot, outside this table.
TRANSITIONS: dict[ProposalStatus, frozenset[ProposalStatus]] = {
    "pending": frozenset({"applying", "rejected"}),
    # Back to pending only when the native session failed before the write was submitted.
    "applying": frozenset({"pending", "refused", "outcome_unknown", "approved"}),
}


def advance(proposal: Proposal, status: ProposalStatus) -> None:
    if status not in TRANSITIONS.get(proposal.status, frozenset()):
        raise ProposalError(f"Proposal is already {proposal.status}")
    proposal.status = status


def prepare(config: Config) -> None:
    config.proposals_dir.mkdir(mode=0o700, parents=True, exist_ok=True)
    config.proposals_dir.chmod(0o700)
    config.audit_log.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    if config.audit_log.exists():
        config.audit_log.chmod(0o600)


def audit(config: Config, event: str, **fields: Any) -> None:
    record = {"timestamp": utc_now(), "event": event, **fields}
    payload = (json.dumps(record, ensure_ascii=False, sort_keys=True) + "\n").encode("utf-8")
    fd = os.open(config.audit_log, os.O_WRONLY | os.O_APPEND | os.O_CREAT, 0o600)
    with os.fdopen(fd, "ab") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        stream.write(payload)
        stream.flush()


@contextmanager
def proposal_lock(config: Config) -> Iterator[None]:
    prepare(config)
    with (config.proposals_dir / ".lock").open("a+") as stream:
        fcntl.flock(stream, fcntl.LOCK_EX)
        yield


def utc_now(now: datetime | None = None) -> str:
    return (now or datetime.now(timezone.utc)).replace(microsecond=0).isoformat().replace("+00:00", "Z")


def content_hash(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def _proposal_path(config: Config, proposal_id: str) -> Path:
    if not proposal_id or "/" in proposal_id or "\\" in proposal_id or proposal_id in {".", ".."}:
        raise ProposalError(f"Unsafe proposal id: {proposal_id!r}")
    return config.proposals_dir / f"{proposal_id}.json"


def save_proposal(config: Config, proposal: Proposal) -> None:
    path = _proposal_path(config, proposal.id)
    handle, temporary = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=config.proposals_dir)
    try:
        with os.fdopen(handle, "w") as stream:
            # Unset optional fields stay absent so the stored JSON keeps only what was recorded.
            json.dump(proposal.model_dump(mode="json", exclude_unset=True), stream, indent=2, sort_keys=True)
            stream.write("\n")
        Path(temporary).chmod(0o600)
        Path(temporary).replace(path)
    except BaseException:
        Path(temporary).unlink(missing_ok=True)
        raise


def load_proposal(config: Config, proposal_id: str) -> Proposal:
    path = _proposal_path(config, proposal_id)
    try:
        return Proposal.model_validate_json(path.read_text())
    except FileNotFoundError as error:
        raise ProposalError(f"Unknown proposal: {proposal_id}") from error
    except (OSError, UnicodeDecodeError, ValidationError) as error:
        raise ProposalError(f"Unreadable proposal {proposal_id}: {error}") from error


def list_proposals(config: Config) -> list[Proposal]:
    proposals = []
    for path in sorted(config.proposals_dir.glob("*.json")):
        try:
            proposals.append(load_proposal(config, path.stem))
        except ProposalError as error:
            # One damaged file must not block every durable write and the owner's listing.
            warn(f"Skipping {error}")
    return proposals


def expired(proposal: Proposal, *, now: datetime | None = None) -> bool:
    # The expiry stays a string so a proposal with a damaged one is still listed, as INVALID.
    try:
        deadline = datetime.fromisoformat(proposal.expires_at.replace("Z", "+00:00"))
    except ValueError as error:
        raise ProposalError(f"Proposal {proposal.id} has an invalid expiry: {error}") from error
    return (now or datetime.now(timezone.utc)) >= deadline


def create_or_reuse(
    config: Config, arguments: ToolArguments, listing: ProjectListing, *, now: datetime | None = None
) -> tuple[Proposal, bool]:
    """Bind a durable write to a proposal, reusing an identical open one."""
    content = arguments.get("content")
    if not isinstance(content, str):
        raise ProposalError("A durable write requires string content.")
    project, arguments = pin_durable_target(arguments, listing)
    payload = json.dumps(arguments, sort_keys=True)
    digest = content_hash(content)
    source = effective_metadata(arguments).get("source")
    with proposal_lock(config):
        current_time = now or datetime.now(timezone.utc)
        for proposal in list_proposals(config):
            if (
                proposal.status == "pending"
                and proposal.project_external_id == arguments["project"]
                and json.dumps(proposal.arguments, sort_keys=True) == payload
            ):
                try:
                    if not expired(proposal, now=current_time):
                        return proposal, False
                except ProposalError as error:
                    warn(f"Not reusing proposal: {error}")
        expires = current_time + timedelta(hours=config.ttl_hours)
        proposal = Proposal(
            id=uuid.uuid4().hex,
            status="pending",
            created_at=utc_now(current_time),
            expires_at=utc_now(expires),
            project=project,
            project_external_id=arguments["project"],
            content=content,
            content_hash=digest,
            source=None if source is None else str(source),
            arguments=arguments,
        )
        save_proposal(config, proposal)
        try:
            audit(
                config,
                "proposal_created",
                proposal_id=proposal.id,
                project=project,
                content_hash=digest,
                source=proposal.source,
            )
        except OSError:
            _proposal_path(config, proposal.id).unlink()
            raise
        return proposal, True


ARCHIVE_DIRECTORY = "archive"
# Proposals in applying or outcome_unknown stay visible until the owner has checked the store.
FINISHED: frozenset[ProposalStatus] = frozenset({"approved", "rejected", "refused", "closed_by_recovery"})


def archive_finished(config: Config, *, now: datetime | None = None) -> list[str]:
    """Move finished and expired pending proposals out of the directory that every durable write scans."""
    archive = config.proposals_dir / ARCHIVE_DIRECTORY
    archived = []
    with proposal_lock(config):
        for proposal in list_proposals(config):
            try:
                if proposal.status not in FINISHED and not (
                    proposal.status == "pending" and expired(proposal, now=now)
                ):
                    continue
            except ProposalError as error:
                warn(f"Not archiving: {error}")
                continue
            archive.mkdir(mode=0o700, exist_ok=True)
            _proposal_path(config, proposal.id).rename(archive / f"{proposal.id}.json")
            audit(config, "proposal_archived", proposal_id=proposal.id, status=proposal.status)
            archived.append(proposal.id)
    return archived
