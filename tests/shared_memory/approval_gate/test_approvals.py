import json
import sys

import pytest

from shared_memory.approval_gate import ProposalError, cli
from shared_memory.approval_gate import native as native_transport
from shared_memory.approval_gate.proposals import create_or_reuse, load_proposal, save_proposal
from tests.shared_memory.approval_gate.support import DURABLE, LISTING, PROJECT_ID, make_config


def test_integration_approval_reports_a_failed_final_save(tmp_path, native):
    config = make_config(tmp_path, native[0])
    arguments = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
    proposal, _ = create_or_reuse(config, arguments, LISTING)
    blocked = config.proposals_dir / f"{proposal.id}.json"
    config = config.model_copy(update={"env": {"APPROVAL_GATE_FAKE_BLOCK_PATH": str(blocked)}})

    with pytest.raises(ProposalError, match="note was written.*stays applying"):
        cli.command_approve(config, proposal.id, confirm=lambda _: True)

    assert (tmp_path / "decision.md").read_text() == DURABLE
    events = [json.loads(line)["event"] for line in config.audit_log.read_text().splitlines()]
    assert events[-1] == "proposal_applying"


def test_integration_owner_cli_approves_exact_arguments_through_native(tmp_path, native, monkeypatch):
    native_command, log = native
    monkeypatch.setenv("UNRELATED_CLIENT_SETTING", "synthetic-value")
    monkeypatch.setenv("BASIC_MEMORY_AUTO_UPDATE", "true")
    monkeypatch.setenv("BASIC_MEMORY_CONFIG_DIR", str(tmp_path / "inherited"))
    monkeypatch.setenv("TMPDIR", str(tmp_path))
    config = make_config(tmp_path, native_command).model_copy(
        update={
            "env": {
                "APPROVAL_GATE_FAKE_MODE": "approval_env",
                "BASIC_MEMORY_CONFIG_DIR": str(tmp_path / "configured"),
                "BASIC_MEMORY_SEMANTIC_EMBEDDING_PROVIDER": "openai",
                "BASIC_MEMORY_DEFAULT_SEARCH_TYPE": "text",
                "BASIC_MEMORY_FORCE_LOCAL": "false",
                "HF_HUB_OFFLINE": "0",
            }
        }
    )
    arguments = {
        "content": DURABLE,
        "project": "personal",
        "identifier": "personal/decisions/decision",
        "expected_checksum": "sha256:abc",
    }
    proposal, _ = create_or_reuse(config, arguments, LISTING)

    assert cli.command_approve(config, proposal.id, confirm=lambda _: True) == 0

    stored = load_proposal(config, proposal.id)
    assert stored.status == "approved" and stored.approved_at
    calls = [json.loads(line) for line in log.read_text().splitlines()]
    assert calls[0]["env"] == {
        "UNRELATED_CLIENT_SETTING": None,
        "BASIC_MEMORY_AUTO_UPDATE": "false",
        "BASIC_MEMORY_CONFIG_DIR": str(tmp_path / "configured"),
        "BASIC_MEMORY_SEMANTIC_EMBEDDING_PROVIDER": "fastembed",
        "BASIC_MEMORY_DEFAULT_SEARCH_TYPE": "text",
        "BASIC_MEMORY_FORCE_LOCAL": "true",
        "HF_HUB_OFFLINE": "1",
        "TMPDIR": str(tmp_path),
    }
    written = [entry["arguments"] for entry in calls if "call" in entry and entry["call"] == "bm_write"]
    assert written == [
        arguments | {"project": PROJECT_ID, "identifier": "decisions/decision.md", "output_format": "json"}
    ]
    assert (tmp_path / "decisions/decision.md").read_text() == DURABLE
    events = [json.loads(line)["event"] for line in config.audit_log.read_text().splitlines()]
    assert "proposal_created" in events and "proposal_approved" in events


def test_integration_approval_can_be_retried_after_audit_failure(tmp_path, native):
    config = make_config(tmp_path, native[0])
    arguments = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
    proposal, _ = create_or_reuse(config, arguments, LISTING)
    saved_audit = config.audit_log.rename(tmp_path / "saved-audit.jsonl")
    config.audit_log.mkdir()

    with pytest.raises(ProposalError, match="Could not record approval") as failure:
        cli.command_approve(config, proposal.id, confirm=lambda _: True)

    assert isinstance(failure.value.__cause__, IsADirectoryError)
    assert load_proposal(config, proposal.id).status == "pending"
    assert not (tmp_path / "decision.md").exists()

    config.audit_log.rmdir()
    saved_audit.rename(config.audit_log)

    assert cli.command_approve(config, proposal.id, confirm=lambda _: True) == 0
    assert load_proposal(config, proposal.id).status == "approved"
    assert (tmp_path / "decision.md").read_text() == DURABLE


def test_integration_approval_succeeds_when_final_audit_append_fails(tmp_path, native):
    config = make_config(tmp_path, native[0])
    config = config.model_copy(update={"env": {"APPROVAL_GATE_FAKE_BLOCK_PATH": str(config.audit_log)}})
    arguments = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
    proposal, _ = create_or_reuse(config, arguments, LISTING)

    assert cli.command_approve(config, proposal.id, confirm=lambda _: True) == 0

    assert config.audit_log.is_dir()
    assert load_proposal(config, proposal.id).status == "approved"
    assert (tmp_path / "decision.md").read_text() == DURABLE


@pytest.mark.parametrize(
    ("mode", "expected_status", "expected_error"),
    [
        ("bm_project", "pending", "bm_project timed out"),
        ("bm_write", "outcome_unknown", "bm_write timed out"),
        ("unknown", "outcome_unknown", "Check the native store.*OUTCOME_UNKNOWN"),
        ("exit", "outcome_unknown", "Check the native store.*closed before replying"),
        ("shutdown", "outcome_unknown", "timed out during graceful shutdown"),
        ("stale", "outcome_unknown", "does not match the accepted revision"),
    ],
)
def test_integration_native_approval_failure(tmp_path, native, monkeypatch, mode, expected_status, expected_error):
    config = make_config(tmp_path, native[0]).model_copy(update={"env": {"APPROVAL_GATE_FAKE_MODE": mode}})
    arguments = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
    proposal, _ = create_or_reuse(config, arguments, LISTING)
    monkeypatch.setattr(native_transport, "REQUEST_TIMEOUT", 1)
    monkeypatch.setattr(native_transport, "SHUTDOWN_TIMEOUT", 1)

    with pytest.raises(ProposalError, match=expected_error):
        cli.command_approve(config, proposal.id, confirm=lambda _: True)

    stored = load_proposal(config, proposal.id)
    assert stored.status == expected_status
    assert (tmp_path / "decision.md").exists() is (mode in {"bm_write", "stale"})


def test_integration_approval_preserves_native_error_when_audit_fails(tmp_path, native, monkeypatch):
    config = make_config(tmp_path, native[0])
    config = config.model_copy(
        update={"env": {"APPROVAL_GATE_FAKE_MODE": "bm_write", "APPROVAL_GATE_FAKE_BLOCK_PATH": str(config.audit_log)}}
    )
    arguments = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
    proposal, _ = create_or_reuse(config, arguments, LISTING)
    monkeypatch.setattr(native_transport, "REQUEST_TIMEOUT", 1)

    with pytest.raises(ProposalError, match="Check the native store.*Native bm_write timed out") as failure:
        cli.command_approve(config, proposal.id, confirm=lambda _: True)

    assert "Could not finish recording the failure" in str(failure.value)
    assert "outcome_unknown" in str(failure.value)
    assert isinstance(failure.value.__cause__, ProposalError)
    assert load_proposal(config, proposal.id).status == "outcome_unknown"
    assert (tmp_path / "decision.md").read_text() == DURABLE


def test_integration_legacy_proposal_without_pinned_project_requires_resubmission(tmp_path, native):
    config = make_config(tmp_path, native[0])
    arguments = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
    legacy, _ = create_or_reuse(config, arguments, LISTING)
    stored = legacy.model_dump(mode="json", exclude_unset=True)
    del stored["project_external_id"]
    stored["arguments"]["project"] = "personal"
    (config.proposals_dir / f"{legacy.id}.json").write_text(json.dumps(stored))

    with pytest.raises(ProposalError, match="no pinned project UUID"):
        cli.command_approve(config, legacy.id, confirm=lambda _: True)

    proposal, created = create_or_reuse(config, arguments, LISTING)
    assert created and proposal.id != legacy.id
    assert proposal.arguments["project"] == PROJECT_ID


def test_integration_owner_cli_rejects_and_keeps_proposal(tmp_path, native):
    config = make_config(tmp_path, native[0])
    proposal, _ = create_or_reuse(config, {"content": DURABLE, "project": "personal"}, LISTING)
    assert cli.command_reject(config, proposal.id) == 0
    assert load_proposal(config, proposal.id).status == "rejected"
    with pytest.raises(ProposalError, match="already rejected"):
        cli.command_approve(config, proposal.id)


@pytest.mark.parametrize("change", ["reject", "expire", "approve"])
def test_integration_owner_cli_rechecks_proposal_after_confirmation(tmp_path, native, change):
    config = make_config(tmp_path, native[0])
    arguments = {"content": DURABLE, "project": "personal", "identifier": "decision.md"}
    proposal_id = create_or_reuse(config, arguments, LISTING)[0].id

    def confirm(_prompt):
        if change == "reject":
            cli.command_reject(config, proposal_id)
        elif change == "expire":
            proposal = load_proposal(config, proposal_id)
            proposal.expires_at = "2026-01-01T00:00:00Z"
            save_proposal(config, proposal)
        else:
            assert cli.command_approve(config, proposal_id, confirm=lambda _: True) == 0
        return True

    with pytest.raises(ProposalError, match={"reject": "rejected", "expire": "expired", "approve": "approved"}[change]):
        cli.command_approve(config, proposal_id, confirm=confirm)

    calls = [json.loads(line) for line in native[1].read_text().splitlines()]
    assert sum(entry.get("call") == "bm_write" for entry in calls) == int(change == "approve")


def test_integration_approval_requires_a_terminal(tmp_path, native, capsys, monkeypatch):
    config = make_config(tmp_path, native[0])
    arguments = {"content": DURABLE, "project": "personal", "identifier": "other.md", "expected_checksum": "revision"}
    proposal_id = create_or_reuse(config, arguments, LISTING)[0].id
    monkeypatch.setattr(sys.stdin, "isatty", lambda: False)

    with pytest.raises(ProposalError, match="interactive terminal"):
        cli.command_approve(config, proposal_id)

    preview = capsys.readouterr().out
    assert '"identifier": "other.md"' in preview
    assert '"expected_checksum": "revision"' in preview
    assert native[1].read_text() == ""
