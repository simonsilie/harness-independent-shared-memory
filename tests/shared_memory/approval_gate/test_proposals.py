import json
import stat
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest

from shared_memory.approval_gate import ProposalError, cli
from shared_memory.approval_gate.config import Config
from shared_memory.approval_gate.proposals import (
    ARCHIVE_DIRECTORY,
    Proposal,
    archive_finished,
    audit,
    create_or_reuse,
    expired,
    list_proposals,
    prepare,
    save_proposal,
)
from tests.shared_memory.approval_gate.support import DURABLE, LISTING, STAMP, make_config


def test_integration_explicit_project_required_for_durable(tmp_path, native):
    config = make_config(tmp_path, native[0])
    with pytest.raises(ProposalError, match="explicit project"):
        create_or_reuse(config, {"content": DURABLE, "identifier": "decision.md"}, LISTING)


def test_integration_dedupe_matches_the_exact_write(tmp_path, native):
    config = make_config(tmp_path, native[0])
    args = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
    first, created = create_or_reuse(config, args, LISTING)
    second, reused = create_or_reuse(config, args, LISTING)
    assert created and not reused
    assert first.id == second.id
    for change in (
        {"identifier": "other.md"},
        {"project": "alpha"},
        {"metadata": {"tag": "other"}},
        {"expected_checksum": "another revision"},
    ):
        distinct, created = create_or_reuse(config, args | change, LISTING)
        assert created and distinct.id != first.id
    assert first.source == "session 42"
    assert first.content_hash


def test_integration_concurrent_identical_writes_share_one_proposal(tmp_path, native):
    import threading

    config = make_config(tmp_path, native[0])
    args = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
    ids = []
    errors = []

    def create():
        try:
            ids.append(create_or_reuse(config, args, LISTING)[0].id)
        except Exception as error:  # noqa: BLE001 - collected for assertion
            errors.append(error)

    threads = [threading.Thread(target=create) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()

    assert errors == []
    assert len(set(ids)) == 1


def test_integration_expired_proposals_are_not_reused(tmp_path, native):
    config = make_config(tmp_path, native[0])
    args = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    proposal, _ = create_or_reuse(config, args, LISTING, now=now)
    deadline = now + timedelta(hours=config.ttl_hours)

    fresh, created = create_or_reuse(config, args, LISTING, now=deadline)

    assert expired(proposal, now=deadline)
    assert created and fresh.id != proposal.id


def test_invalid_expiry_is_reported():
    with pytest.raises(ProposalError, match="invalid expiry"):
        expired(
            Proposal(
                id="broken",
                status="pending",
                created_at=STAMP,
                expires_at="never",
                project="personal",
                content=DURABLE,
                content_hash="unused",
                source=None,
                arguments={},
            )
        )


@pytest.mark.parametrize("damage", ["{not json", "[]", b"\xff"])
def test_damaged_proposal_does_not_block_new_proposals(tmp_path, damage) -> None:
    config = make_config(tmp_path, ["unused"])
    broken = config.proposals_dir / "broken.json"
    broken.write_bytes(damage if isinstance(damage, bytes) else damage.encode())
    args = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}

    proposal, created = create_or_reuse(config, args, LISTING)

    assert created
    assert list_proposals(config) == [proposal]
    assert cli.command_list(config) == 0


def test_pending_proposal_with_invalid_expiry_is_not_reused(tmp_path, capsys) -> None:
    config = make_config(tmp_path, ["unused"])
    args = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
    proposal, _ = create_or_reuse(config, args, LISTING)
    save_proposal(config, proposal.model_copy(update={"expires_at": "never"}))

    fresh, created = create_or_reuse(config, args, LISTING)

    assert created and fresh.id != proposal.id
    assert cli.command_list(config) == 0
    assert f"{proposal.id}  personal  INVALID" in capsys.readouterr().out


def test_integration_audit_log_is_jsonl(tmp_path, native):
    config = make_config(tmp_path, native[0])
    audit(config, "first", proposal_id="a")
    audit(config, "second", proposal_id="b")
    records = [json.loads(line) for line in config.audit_log.read_text().splitlines()]
    assert [record["event"] for record in records] == ["first", "second"]
    assert all(record["timestamp"].endswith("Z") for record in records)


def test_integration_prepare_enforces_private_permissions(tmp_path, native):
    config = make_config(tmp_path, native[0])
    config.proposals_dir.chmod(0o755)
    config.audit_log.write_text("")
    config.audit_log.chmod(0o644)
    parent_mode = stat.S_IMODE(config.audit_log.parent.stat().st_mode)

    prepare(config)

    assert config.proposals_dir.stat().st_mode & 0o777 == 0o700
    assert config.audit_log.stat().st_mode & 0o777 == 0o600
    assert stat.S_IMODE(config.audit_log.parent.stat().st_mode) == parent_mode


def test_integration_audit_preserves_working_directory_permissions(tmp_path, native, monkeypatch):
    working_directory = tmp_path / "workspace"
    working_directory.mkdir()
    working_directory.chmod(0o750)
    monkeypatch.chdir(working_directory)
    config = Config(native_command=native[0], proposals_dir=Path("proposals"), audit_log=Path("audit.jsonl"))

    prepare(config)
    audit(config, "first")

    assert stat.S_IMODE(working_directory.stat().st_mode) == 0o750
    assert stat.S_IMODE(config.proposals_dir.stat().st_mode) == 0o700
    assert stat.S_IMODE(config.audit_log.stat().st_mode) == 0o600


def test_integration_proposal_refuses_unconditional_overwrite(tmp_path, native):
    config = make_config(tmp_path, native[0])
    with pytest.raises(ProposalError, match="expected_checksum"):
        create_or_reuse(config, {"content": DURABLE, "project": "personal", "overwrite": True}, LISTING)


def test_prune_archives_finished_and_expired_proposals(tmp_path) -> None:
    config = make_config(tmp_path, ["unused"])
    now = datetime(2030, 1, 1, tzinfo=timezone.utc)
    statuses = {}
    for index, status in enumerate(["pending", "approved", "rejected", "refused", "applying", "outcome_unknown"]):
        args = {"content": DURABLE, "project": "personal", "identifier": f"note-{index}.md"}
        proposal, _ = create_or_reuse(config, args, LISTING, now=now)
        save_proposal(config, proposal.model_copy(update={"status": status}))
        statuses[proposal.id] = status
    expired_args = {"content": DURABLE, "project": "personal", "identifier": "old.md"}
    stale, _ = create_or_reuse(config, expired_args, LISTING, now=now - timedelta(hours=config.ttl_hours))

    archived = archive_finished(config, now=now)

    finished = {id for id, status in statuses.items() if status in {"approved", "rejected", "refused"}}
    assert set(archived) == finished | {stale.id}
    assert {p.id for p in list_proposals(config)} == set(statuses) - finished
    assert {path.stem for path in (config.proposals_dir / ARCHIVE_DIRECTORY).glob("*.json")} == set(archived)
    events = [json.loads(line) for line in config.audit_log.read_text().splitlines()]
    assert {e["proposal_id"] for e in events if e["event"] == "proposal_archived"} == set(archived)
