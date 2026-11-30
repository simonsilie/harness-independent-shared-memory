"""Reserve and apply owner decisions on durable-write proposals."""

from collections.abc import Callable
from typing import Any, NoReturn

from . import ProposalError, warn
from .config import Config
from .native import NativePreflightError, NativeWriteRefused, native_write
from .proposals import (
    Proposal,
    ProposalStatus,
    advance,
    audit,
    expired,
    load_proposal,
    proposal_lock,
    save_proposal,
    utc_now,
)
from .writes import write_arguments


def _require_pending(proposal: Proposal) -> None:
    if proposal.status != "pending":
        raise ProposalError(f"Proposal is already {proposal.status}")
    if expired(proposal):
        raise ProposalError("Proposal has expired")


def _reserve(config: Config, proposal: Proposal) -> None:
    try:
        with proposal_lock(config):
            current = load_proposal(config, proposal.id)
            _require_pending(current)
            if current != proposal:
                raise ProposalError("Proposal changed during confirmation.")
            # Audit first so an audit I/O failure leaves an unsubmitted proposal retryable.
            audit(config, "proposal_applying", proposal_id=proposal.id, project=proposal.project)
            # Reserve before calling the native server. A lost reply can follow a committed write.
            advance(proposal, "applying")
            save_proposal(config, proposal)
    except OSError as error:
        raise ProposalError(f"Could not record approval for {proposal.id}: {error}") from error


def _failure_outcome(error: Exception) -> tuple[ProposalStatus, str, str]:
    if isinstance(error, NativePreflightError):
        return "pending", "proposal_preflight_failed", str(error)
    if isinstance(error, NativeWriteRefused):
        return "refused", "proposal_refused", str(error)
    return (
        "outcome_unknown",
        "proposal_outcome_unknown",
        f"Check the native store before proposing another write: {error}",
    )


def _record_failure(config: Config, proposal: Proposal, error: Exception) -> NoReturn:
    status, event, message = _failure_outcome(error)
    recorded_status = proposal.status
    try:
        with proposal_lock(config):
            advance(proposal, status)
            save_proposal(config, proposal)
            recorded_status = status
            audit(config, event, proposal_id=proposal.id, project=proposal.project)
    except OSError as record_error:
        message += (
            f" Could not finish recording the failure for proposal {proposal.id} ({recorded_status}): {record_error}"
        )
    else:
        if isinstance(error, (NativePreflightError, NativeWriteRefused)):
            raise error
    raise ProposalError(message) from error


def _record_approval(config: Config, proposal: Proposal) -> None:
    try:
        with proposal_lock(config):
            advance(proposal, "approved")
            proposal.approved_at = utc_now()
            save_proposal(config, proposal)
            try:
                audit(
                    config,
                    "proposal_approved",
                    proposal_id=proposal.id,
                    project=proposal.project,
                    content_hash=proposal.content_hash,
                )
            except OSError as error:
                warn(f"Could not record the final audit event for approved proposal {proposal.id}: {error}")
    except OSError as error:
        raise ProposalError(
            f"The note was written, but proposal {proposal.id} could not be marked approved and stays applying: {error}"
        ) from error


def approve(
    config: Config,
    proposal_id: str,
    confirm: Callable[[Proposal, dict[str, Any]], bool],
) -> bool:
    proposal = load_proposal(config, proposal_id)
    _require_pending(proposal)
    arguments = write_arguments(proposal.arguments)
    if not proposal.project_external_id or proposal.project_external_id != arguments.get("project"):
        raise ProposalError("This proposal has no pinned project UUID. Submit the write again for approval.")
    if not confirm(proposal, arguments):
        audit(config, "approval_declined", proposal_id=proposal_id, project=proposal.project)
        return False
    _reserve(config, proposal)
    try:
        native_write(config, arguments)
    # A bare ValueError is a gate bug, not a write outcome; it propagates and leaves the proposal applying.
    except (OSError, ProposalError) as error:
        _record_failure(config, proposal, error)
    _record_approval(config, proposal)
    return True


def reject(config: Config, proposal_id: str) -> None:
    with proposal_lock(config):
        proposal = load_proposal(config, proposal_id)
        advance(proposal, "rejected")
        save_proposal(config, proposal)
        audit(config, "proposal_rejected", proposal_id=proposal_id, project=proposal.project)
