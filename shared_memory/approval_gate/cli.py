"""Owner CLI for listing, approving, rejecting and archiving durable-write proposals."""

import json
import sys
from collections.abc import Callable
from typing import Any

import configargparse
from loguru import logger

from . import ProposalError
from .approvals import approve, reject
from .config import Config, add_config_argument, load_config
from .proposals import ARCHIVE_DIRECTORY, Proposal, archive_finished, expired, list_proposals


def show(proposal: Proposal, arguments: dict[str, Any]) -> None:
    content = arguments["content"]
    visible_content = "".join(
        character if character.isprintable() or character in "\n\t" else ascii(character)[1:-1] for character in content
    )
    options = {key: value for key, value in arguments.items() if key != "content"}
    sys.stdout.write(
        f"Proposal: {proposal.id}\n"
        f"Project:  {json.dumps(proposal.project)}\n"
        f"Source:   {json.dumps(proposal.source)}\n"
        f"Expires:  {proposal.expires_at}\n"
        f"Hash:     {proposal.content_hash}\n"
        f"Write arguments: {json.dumps(options, indent=2, sort_keys=True)}\n"
        f"--- content ---\n{visible_content}\n--- end ---\n"
    )
    sys.stdout.flush()


def confirm_in_terminal(prompt: str) -> bool:
    if not (sys.stdin.isatty() and sys.stdout.isatty()):
        raise ProposalError("Approval requires an interactive terminal for input and output.")
    return input(prompt).strip().lower() in {"y", "yes"}


def command_list(config: Config) -> int:
    proposals = [p for p in list_proposals(config) if p.status in {"pending", "applying", "outcome_unknown"}]
    if not proposals:
        sys.stdout.write("No pending proposals.\n")
        return 0
    for proposal in sorted(proposals, key=lambda p: p.created_at):
        state: str = proposal.status
        if state == "pending":
            try:
                if expired(proposal):
                    state = "EXPIRED"
            except ProposalError:
                state = "INVALID"
        sys.stdout.write(f"{proposal.id}  {proposal.project}  {state}  expires {proposal.expires_at}\n")
    return 0


def command_approve(config: Config, proposal_id: str, confirm: Callable[[str], bool] | None = None) -> int:
    decide = confirm or confirm_in_terminal

    def review(proposal: Proposal, arguments: dict[str, Any]) -> bool:
        show(proposal, arguments)
        return decide("Approve this exact write? [y/N] ")

    if not approve(config, proposal_id, review):
        logger.info("Not approved; nothing was written.")
        return 1
    logger.info("Approved and written: {}", proposal_id)
    return 0


def command_reject(config: Config, proposal_id: str) -> int:
    reject(config, proposal_id)
    logger.info("Rejected: {}", proposal_id)
    return 0


def command_prune(config: Config) -> int:
    archived = archive_finished(config)
    logger.info("Archived {} proposal(s) to {}", len(archived), config.proposals_dir / ARCHIVE_DIRECTORY)
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = configargparse.ArgumentParser(description=__doc__)
    add_config_argument(parser)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("list")
    approve_parser = commands.add_parser("approve")
    approve_parser.add_argument("proposal_id")
    reject_parser = commands.add_parser("reject")
    reject_parser.add_argument("proposal_id")
    commands.add_parser("prune", help="Move finished and expired proposals into the archive directory")
    args = parser.parse_args(argv)
    try:
        config = load_config(args.config)
        if args.command == "list":
            return command_list(config)
        if args.command == "approve":
            return command_approve(config, args.proposal_id)
        if args.command == "prune":
            return command_prune(config)
        return command_reject(config, args.proposal_id)
    except (OSError, ProposalError) as error:
        logger.error("{}", error)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
