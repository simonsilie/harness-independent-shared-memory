import hashlib
import json
import os
import sqlite3
import subprocess
import sys
from contextlib import closing
from pathlib import Path

import pytest
import sqlite_vec

from shared_memory.approval_gate import ProposalError
from shared_memory.approval_gate.approvals import approve
from shared_memory.approval_gate.config import Config
from shared_memory.approval_gate.proposals import audit, create_or_reuse
from shared_memory.approval_gate.writes import ProjectListing
from shared_memory.ops import backup, inventory, recovery, restore


@pytest.fixture
def note_suffix():
    return ".md"


@pytest.fixture
def store(tmp_path, note_suffix):
    source = tmp_path / "live"
    (source / "state").mkdir(parents=True)
    (source / "notes/personal").mkdir(parents=True)
    (source / "observations").mkdir()
    (source / "observations/observations.jsonl").write_text('{"continuation":"partial"}\n')
    (source / "state/.bmignore").write_text("*.tmp\n")
    config = {
        "projects": {"personal": {"path": str(source / "notes/personal"), "mode": "local"}},
        "database_backend": "sqlite",
        "database_url": None,
        "semantic_search_enabled": False,
    }
    (source / "state/config.json").write_text(json.dumps(config))
    with sqlite3.connect(source / "state/memory.db") as connection:
        connection.execute("CREATE TABLE project (id INTEGER PRIMARY KEY, name TEXT, path TEXT)")
        connection.execute("INSERT INTO project VALUES (1, ?, ?)", ("personal", str(source / "notes/personal")))
        connection.execute(
            "CREATE TABLE note_content (project_id INTEGER, file_path TEXT, markdown_content TEXT, db_checksum TEXT)"
        )
        for status in ["active", "archived"]:
            body = f"---\nkind: temporary\nstatus: {status}\n---\nPending recovery work\n"
            filename = f"{status}{note_suffix}"
            (source / "notes/personal" / filename).write_text(body)
            connection.execute(
                "INSERT INTO note_content VALUES (1, ?, ?, ?)",
                (filename, body, hashlib.sha256(body.encode()).hexdigest()),
            )
    return source


def add_approval_state(store: Path) -> dict[str, str]:
    approvals = store / "approvals"
    approvals.mkdir()
    (approvals / ".lock").touch()
    proposals = {}
    events = []
    for status in ("pending", "applying", "outcome_unknown", "approved"):
        proposal_id = hashlib.sha256(status.encode()).hexdigest()[:32]
        content = f"Proposal content for {status}\n"
        proposal = {
            "id": proposal_id,
            "status": status,
            "created_at": "2026-11-27T10:00:00Z",
            "expires_at": "2099-01-01T00:00:00Z",
            "project": "personal",
            "project_external_id": "00000000-0000-0000-0000-000000000001",
            "content": content,
            "content_hash": hashlib.sha256(content.encode()).hexdigest(),
            "source": None,
            "arguments": {
                "project": "00000000-0000-0000-0000-000000000001",
                "identifier": f"durable/{status}.md",
                "content": content,
                "overwrite": False,
            },
        }
        (approvals / f"{proposal_id}.json").write_text(json.dumps(proposal, indent=2, sort_keys=True) + "\n")
        proposals[status] = proposal_id
        events.append(
            json.dumps(
                {
                    "timestamp": "2026-11-27T10:00:00Z",
                    "event": "proposal_created",
                    "proposal_id": proposal_id,
                    "project": "personal",
                },
                sort_keys=True,
            )
        )
    (store / "approval-audit.jsonl").write_text("\n".join(events) + "\n")
    return proposals


def test_round_trip_retains_approval_evidence_and_closes_pending(store, tmp_path):
    proposal_ids = add_approval_state(store)
    archive, target = tmp_path / "backup", tmp_path / "restored"

    backup(store, archive)
    restore(archive, target)

    assert (target / "approval-audit.jsonl").read_bytes() == (store / "approval-audit.jsonl").read_bytes()
    manifest = json.loads((archive / "manifest.json").read_text())
    assert "approval-audit.jsonl" in manifest["files"]
    assert f"approvals/{proposal_ids['pending']}.json" in manifest["files"]

    restored = {
        status: json.loads((target / "approvals" / f"{proposal_id}.json").read_text())
        for status, proposal_id in proposal_ids.items()
    }
    assert {status: proposal["status"] for status, proposal in restored.items()} == {
        "pending": "closed_by_recovery",
        "applying": "applying",
        "outcome_unknown": "outcome_unknown",
        "approved": "approved",
    }
    assert restored["pending"]["closed_from_status"] == "pending"
    assert restored["pending"]["closed_at"]

    config = Config(
        native_command=["/bin/false"],
        proposals_dir=target / "approvals",
        audit_log=target / "approval-audit.jsonl",
    )

    def must_not_confirm(*_):
        pytest.fail("a recovered proposal must not reach confirmation")

    for status in ("pending", "applying", "outcome_unknown"):
        with pytest.raises(ProposalError, match="already"):
            approve(config, proposal_ids[status], must_not_confirm)
    assert not (target / "notes/personal/durable").exists()


def test_recovery_does_not_reuse_closed_or_uncertain_proposals(store, tmp_path):
    proposal_ids = add_approval_state(store)
    archive, target = tmp_path / "backup", tmp_path / "restored"
    backup(store, archive)
    restore(archive, target)

    config = Config(
        native_command=["/bin/false"],
        proposals_dir=target / "approvals",
        audit_log=target / "approval-audit.jsonl",
    )
    listing: ProjectListing = {
        "projects": [{"name": "personal", "external_id": "00000000-0000-0000-0000-000000000001"}]
    }
    for status in ("pending", "applying", "outcome_unknown"):
        arguments = json.loads((target / "approvals" / f"{proposal_ids[status]}.json").read_text())["arguments"]
        proposal, created = create_or_reuse(config, arguments, listing)
        assert created
        assert proposal.id != proposal_ids[status]
        assert json.loads((target / "approvals" / f"{proposal_ids[status]}.json").read_text())["status"] != "pending"


@pytest.mark.parametrize(
    ("proposal_damage", "audit_damage"),
    [
        (b"{not json", b"not json\n"),
        (b"\xff", b"\xff\n"),
        (b'{"id":"wrong","status":"pending"}', b"[]\n"),
        (b"{not json", b'{"event":"proposal_created"}'),
    ],
)
def test_recovery_preserves_damaged_approval_state(store, tmp_path, proposal_damage, audit_damage):
    pending_id = add_approval_state(store)["pending"]
    (store / "approvals/broken.json").write_bytes(proposal_damage)
    audit_path = store / "approval-audit.jsonl"
    damaged_audit = audit_path.read_bytes() + audit_damage
    audit_path.write_bytes(damaged_audit)
    archive, target = tmp_path / "backup", tmp_path / "restored"

    backup(store, archive)
    restore(archive, target)

    assert (target / "notes/personal/active.md").read_bytes() == (store / "notes/personal/active.md").read_bytes()
    (evidence,) = (target / "approvals").glob("damaged-*")
    for relative in ("approvals/broken.json", "approval-audit.jsonl"):
        original = (store / relative).read_bytes()
        assert (archive / relative).read_bytes() == original
        assert (evidence / Path(relative).name).read_bytes() == original
        assert not (target / relative).exists()

    config = Config(
        native_command=["/bin/false"], proposals_dir=target / "approvals", audit_log=target / "approval-audit.jsonl"
    )

    def must_not_confirm(*_):
        pytest.fail("a recovered proposal must not reach confirmation")

    with pytest.raises(ProposalError, match="Unknown proposal"):
        approve(config, "broken", must_not_confirm)
    with pytest.raises(ProposalError, match="closed_by_recovery"):
        approve(config, pending_id, must_not_confirm)
    audit(config, "proposal_created")
    assert json.loads(config.audit_log.read_bytes())["event"] == "proposal_created"

    next_archive = tmp_path / "next-backup"
    backup(target, next_archive)
    assert (next_archive / evidence.relative_to(target) / "approval-audit.jsonl").read_bytes() == damaged_audit


def test_backup_refuses_first_proposal_created_during_copy(store, tmp_path, monkeypatch):
    config = Config(
        native_command=["/bin/false"],
        proposals_dir=store / "approvals",
        audit_log=store / "approval-audit.jsonl",
    )
    config.proposals_dir.mkdir()
    project_id = "00000000-0000-0000-0000-000000000001"
    listing: ProjectListing = {"projects": [{"name": "personal", "external_id": project_id}]}
    copy_tree = recovery._copy_tree_fd

    def copy_then_submit(fd, destination):
        copy_tree(fd, destination)
        if destination.name == "approvals":
            create_or_reuse(
                config,
                {"project": project_id, "identifier": "durable/example.md", "content": "Synthetic proposal"},
                listing,
            )

    archive = tmp_path / "backup"
    with monkeypatch.context() as patch:
        patch.setattr(recovery, "_copy_tree_fd", copy_then_submit)
        with pytest.raises(ValueError, match="Approval state was initialized during backup"):
            backup(store, archive)
    assert not archive.exists()

    (proposal_path,) = config.proposals_dir.glob("*.json")
    backup(store, archive)
    assert (archive / "approvals" / proposal_path.name).read_bytes() == proposal_path.read_bytes()
    assert (archive / "approval-audit.jsonl").read_bytes() == config.audit_log.read_bytes()


def test_round_trip_preserves_unicode_line_separator_in_audit_record(store, tmp_path):
    config = Config(
        native_command=["/bin/false"],
        proposals_dir=store / "approvals",
        audit_log=store / "approval-audit.jsonl",
    )
    audit(config, "proposal_created", source="First\u2028second")
    archive, target = tmp_path / "backup", tmp_path / "restored"
    backup(store, archive)
    restore(archive, target)

    assert (target / "approval-audit.jsonl").read_bytes() == config.audit_log.read_bytes()


@pytest.mark.parametrize("selection", ["default", "flag", "env"])
def test_backup_uses_the_gate_configuration(store, tmp_path, monkeypatch, selection):
    executable = Path(sys.executable).with_name("memory-ops")
    custom = tmp_path / "custom" / "proposals"
    config_path = tmp_path / "gate.json"
    config_path.write_text(
        json.dumps(
            {
                "native_command": ["/bin/false"],
                "proposals_dir": "custom/proposals",
                "audit_log": "custom/proposals/audit.jsonl",
                "env": {"BASIC_MEMORY_CONFIG_DIR": str(store / "state")},
            }
        )
    )
    project_id = "00000000-0000-0000-0000-000000000001"
    listing: ProjectListing = {"projects": [{"name": "personal", "external_id": project_id}]}
    config = Config(native_command=["/bin/false"], proposals_dir=custom, audit_log=custom / "audit.jsonl")
    proposal, _ = create_or_reuse(
        config, {"project": project_id, "identifier": "durable/example.md", "content": "Synthetic proposal"}, listing
    )
    filename = f"{proposal.id}.json"
    archive, target = tmp_path / "backup", tmp_path / "restored"

    if selection == "default":
        monkeypatch.setattr(recovery, "DEFAULT_CONFIG_PATH", config_path)
        backup(store, archive)
    else:
        env = os.environ.copy()
        env.pop("SHARED_MEMORY_APPROVAL_CONFIG", None)
        command = [str(executable), "backup", str(store), str(archive), "--no-default-approval-config"]
        if selection == "flag":
            command.extend(["--approval-config", str(config_path)])
        else:
            env["SHARED_MEMORY_APPROVAL_CONFIG"] = str(config_path)
        subprocess.run(command, env=env, check=True, capture_output=True, timeout=30)
    restore(archive, target)

    assert (archive / "approvals" / filename).read_bytes() == (custom / filename).read_bytes()
    assert (archive / "approval-audit.jsonl").read_bytes() == config.audit_log.read_bytes()
    assert not (archive / "approvals/audit.jsonl").exists()
    assert (target / "approval-audit.jsonl").read_bytes() == config.audit_log.read_bytes()
    assert json.loads((target / "approvals" / filename).read_bytes())["status"] == "closed_by_recovery"


def test_cli_backup_can_skip_a_broken_default_gate_configuration(store, tmp_path, monkeypatch):
    from shared_memory.ops.__main__ import main

    add_approval_state(store)
    default_config = tmp_path / "broken-gate.json"
    default_config.write_text('{"native_command":')
    archive = tmp_path / "backup"
    monkeypatch.setattr(recovery, "DEFAULT_CONFIG_PATH", default_config)
    monkeypatch.delenv("SHARED_MEMORY_APPROVAL_CONFIG", raising=False)
    monkeypatch.setattr("sys.argv", ["memory-ops", "backup", str(store), str(archive), "--no-default-approval-config"])

    original_umask = os.umask(0o077)
    try:
        main()
    finally:
        os.umask(original_umask)

    assert inventory(archive / "approvals") == inventory(store / "approvals")
    assert (archive / "approval-audit.jsonl").read_bytes() == (store / "approval-audit.jsonl").read_bytes()


def test_backup_rejects_an_explicit_gate_configuration_for_another_store(store, tmp_path):
    config_path = tmp_path / "gate.json"
    config_path.write_text(
        Config(
            native_command=["/bin/false"],
            proposals_dir=tmp_path / "approvals",
            audit_log=tmp_path / "approval-audit.jsonl",
            env={"BASIC_MEMORY_CONFIG_DIR": str(tmp_path / "another-store/state")},
        ).model_dump_json()
    )
    archive = tmp_path / "backup"

    with pytest.raises(ValueError, match="Approval configuration does not point to the source"):
        backup(store, archive, approval_config=config_path)

    assert not archive.exists()


@pytest.mark.parametrize("damage", [b'{"timestamp":"2026-11', b"\xff\n", b"[]\n"])
def test_recovery_preserves_damaged_observations_and_restarts_the_log(store, tmp_path, damage):
    relative_log = Path("observations/observations.jsonl")
    log = store / relative_log
    damaged = log.read_bytes() + damage
    log.write_bytes(damaged)
    archive, target = tmp_path / "backup", tmp_path / "restored"

    backup(store, archive)
    restore(archive, target)

    assert (archive / relative_log).read_bytes() == damaged
    assert log.read_bytes() == damaged
    (evidence,) = (target / "state/observations-damaged").glob("damaged-*/observations.jsonl")
    assert evidence.read_bytes() == damaged
    assert (target / relative_log).read_bytes() == b""
    assert (target / relative_log).stat().st_mode & 0o777 == 0o600

    new_observation = b'{"continuation":"successful"}\n'
    (target / relative_log).write_bytes(new_observation)
    next_archive = tmp_path / "next-backup"
    backup(target, next_archive)
    assert (next_archive / relative_log).read_bytes() == new_observation
    assert (next_archive / evidence.relative_to(target)).read_bytes() == damaged


@pytest.mark.parametrize("terminator", [b"\n", b""])
def test_observation_append_after_restore_is_included_in_next_backup(store, tmp_path, terminator):
    relative_log = Path("observations/observations.jsonl")
    original = (store / relative_log).read_bytes().removesuffix(b"\n") + terminator
    (store / relative_log).write_bytes(original)
    archive, target = tmp_path / "backup", tmp_path / "restored"
    backup(store, archive)
    restore(archive, target)

    guide = Path(__file__).resolve().parents[3] / "docs/shared-memory-observations.md"
    recipe = guide.read_text().split("```python\n", 1)[1].split("```", 1)[0]
    observation = {
        "timestamp": "2026-11-29T08:00:00Z",
        "project": "personal",
        "handover_id": "example-handover",
        "from_client": "opencode",
        "to_client": "codex",
        "found_without_reminder": "yes",
        "continuation": "successful",
        "problem_or_assistance": None,
        "session_reference": None,
        "owner_feedback": None,
    }
    subprocess.run(
        [sys.executable, "-c", recipe, str(target / relative_log)],
        input=json.dumps(observation),
        text=True,
        check=True,
        timeout=10,
    )

    next_archive = tmp_path / "next-backup"
    backup(target, next_archive)
    expected = original.removesuffix(b"\n") + b"\n" + (json.dumps(observation) + "\n").encode()
    assert (target / relative_log).read_bytes() == expected
    assert (next_archive / relative_log).read_bytes() == expected
    assert (store / relative_log).read_bytes() == original


@pytest.mark.parametrize("note_suffix", [".md", ".markdown", ".MARKDOWN"])
def test_round_trip_preserves_content_and_live_store(store, tmp_path, note_suffix):
    before = inventory(store)
    archive, target = tmp_path / "backup", tmp_path / "restored"

    backup(store, archive)
    restore(archive, target)

    assert inventory(store) == before
    for relative in [
        f"notes/personal/active{note_suffix}",
        f"notes/personal/archived{note_suffix}",
        "observations/observations.jsonl",
        "state/.bmignore",
    ]:
        assert (target / relative).read_bytes() == (store / relative).read_bytes()
    with sqlite3.connect(target / "state/memory.db") as connection:
        assert connection.execute("SELECT path FROM project").fetchone()[0] == str(target / "notes/personal")
        assert connection.execute("SELECT count(*) FROM note_content").fetchone()[0] == 2


@pytest.mark.parametrize("missing_suffix", [".md", ".markdown"])
def test_backup_refuses_unindexed_file(store, tmp_path, missing_suffix):
    (store / f"notes/personal/missing{missing_suffix}").write_text("Unsaved knowledge")

    with pytest.raises(ValueError, match="Unindexed"):
        backup(store, tmp_path / "backup")

    assert not (tmp_path / "backup/manifest.json").exists()


@pytest.mark.parametrize(
    ("global_ignore", "project_ignore", "indexed"),
    [
        (b"scratch.md\n", b"/drafts/\n", ["note.md"]),
        (b"scratch.md\n", b"# Caf\xe9\n", ["drafts/draft.md", "note.md"]),
        (b"# Caf\xe9\n", b"/drafts/\n", ["note.md", "scratch.md"]),
    ],
)
def test_backup_matches_native_ignore_rules(tmp_path, global_ignore, project_ignore, indexed):
    source = tmp_path / "live"
    state, notes = source / "state", source / "notes/personal"
    for folder in (state, notes, source / "observations"):
        folder.mkdir(parents=True)
    (source / "observations/observations.jsonl").touch()
    (state / "config.json").write_text(
        json.dumps(
            {
                "projects": {"personal": {"path": str(notes), "mode": "local"}},
                "default_project": "personal",
                "database_backend": "sqlite",
                "default_search_type": "text",
                "auto_update": False,
                "logfire_enabled": False,
            }
        )
    )
    (state / ".bmignore").write_bytes(global_ignore)
    (notes / ".gitignore").write_bytes(project_ignore)
    paths = ("note.md", "scratch.md", "drafts/draft.md", ".hidden/hidden.md")
    for relative in paths:
        path = notes / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(f"# {path.stem}\n\nSynthetic content for {relative}.\n")
    env = os.environ | {
        "BASIC_MEMORY_CONFIG_DIR": str(state),
        "BASIC_MEMORY_HOME": str(notes),
        "BASIC_MEMORY_FORCE_LOCAL": "true",
        "HF_HUB_OFFLINE": "1",
    }
    executable = Path(sys.executable).with_name("basic-memory")
    subprocess.run([executable, "reindex", "--full", "--search"], env=env, check=True, capture_output=True, timeout=60)
    with recovery.read_database(state / "memory.db") as connection:
        assert [
            row["file_path"] for row in connection.execute("SELECT file_path FROM note_content ORDER BY file_path")
        ] == indexed

    archive, target = tmp_path / "backup", tmp_path / "restored"
    backup(source, archive)
    restore(archive, target)
    for relative in paths:
        assert (target / "notes/personal" / relative).read_bytes() == (notes / relative).read_bytes()

    (notes / "unindexed.md").write_text("# An indexable note\n")
    with pytest.raises(ValueError, match="Unindexed"):
        backup(source, tmp_path / "rejected")


def test_round_trip_preserves_vector_index(store, tmp_path):
    config_path = store / "state/config.json"
    config = json.loads(config_path.read_text())
    config_path.write_text(json.dumps(config | {"default_search_type": "hybrid"}))
    with closing(sqlite3.connect(store / "state/memory.db")) as connection, connection:
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
        connection.enable_load_extension(False)
        connection.execute("CREATE VIRTUAL TABLE search_vector_embeddings USING vec0(embedding float[2])")
        connection.execute("INSERT INTO search_vector_embeddings VALUES (1, '[1.0, 2.0]')")

    archive, target = tmp_path / "backup", tmp_path / "restored"
    backup(store, archive)
    restore(archive, target)

    with recovery.read_database(target / "state/memory.db") as connection:
        connection.enable_load_extension(True)
        sqlite_vec.load(connection)
        connection.enable_load_extension(False)
        embedding = connection.execute("SELECT vec_to_json(embedding) FROM search_vector_embeddings").fetchone()[0]
        assert json.loads(embedding) == [1.0, 2.0]
    assert json.loads((target / "state/config.json").read_text())["default_search_type"] == "hybrid"


def test_restore_refuses_corruption(store, tmp_path):
    archive = tmp_path / "backup"
    backup(store, archive)
    (archive / "notes/personal/active.md").write_text("Corrupted")

    with pytest.raises(ValueError, match="manifest mismatch"):
        restore(archive, tmp_path / "restore")

    assert not (tmp_path / "restore").exists()


def test_restore_refuses_existing_destination(store, tmp_path):
    archive = tmp_path / "backup"
    backup(store, archive)
    before = inventory(store)

    with pytest.raises(FileExistsError):
        restore(archive, store)

    assert inventory(store) == before


@pytest.mark.parametrize("operation", [backup, restore])
def test_recovery_refuses_dangling_destination_symlink(store, tmp_path, operation):
    source = store
    if operation is restore:
        source = tmp_path / "backup"
        backup(store, source)
    destination = tmp_path / "destination"
    referent = tmp_path / "missing"
    destination.symlink_to(referent, target_is_directory=True)

    with pytest.raises(FileExistsError):
        operation(source, destination)

    assert destination.readlink() == referent
    assert not referent.exists()


@pytest.mark.parametrize("operation", [backup, restore])
def test_recovery_preserves_destination_created_before_publication(store, tmp_path, monkeypatch, operation):
    source = store
    if operation is restore:
        source = tmp_path / "backup"
        backup(store, source)
    target = tmp_path / "destination"
    publish = recovery.publish

    def publish_after_destination_created(staging, destination):
        destination.mkdir()
        publish(staging, destination)

    monkeypatch.setattr(recovery, "publish", publish_after_destination_created)
    with pytest.raises(FileExistsError):
        operation(source, target)

    assert list(target.iterdir()) == []
    assert not list(tmp_path.glob(f".{target.name}.*.tmp"))


def test_wal_snapshot_remains_reusable_after_reads(store, tmp_path):
    archive = tmp_path / "backup"
    with sqlite3.connect(store / "state/memory.db") as connection:
        connection.execute("PRAGMA journal_mode=WAL")
        connection.execute("CREATE TABLE wal_evidence (value TEXT)")
        connection.execute("INSERT INTO wal_evidence VALUES ('committed in WAL')")
        connection.commit()

        backup(store, archive)
        before = inventory(archive)
        restore(archive, tmp_path / "first")
        restore(archive, tmp_path / "second")

        assert inventory(archive) == before
        assert not list((archive / "state").glob("memory.db-*"))
        with sqlite3.connect(tmp_path / "second/state/memory.db") as recovered:
            assert recovered.execute("SELECT value FROM wal_evidence").fetchone()[0] == "committed in WAL"


def test_backup_with_unexpected_sidecar_can_be_retried(store, tmp_path, monkeypatch):
    archive = tmp_path / "backup"
    before = inventory(store)

    validate = recovery.validate_notes

    def leave_sidecar(root):
        validate(root)
        (root / "state/memory.db-shm").touch()

    with monkeypatch.context() as patch:
        patch.setattr(recovery, "validate_notes", leave_sidecar)
        with pytest.raises(ValueError, match=r"memory\.db-shm"):
            backup(store, archive)

    assert not archive.exists()
    assert not list(tmp_path.glob(f".{archive.name}.*.tmp"))
    assert inventory(store) == before

    backup(store, archive)
    assert (archive / "manifest.json").exists()
    assert inventory(store) == before


def test_failed_restore_leaves_no_destination_and_can_be_retried(store, tmp_path, monkeypatch):
    archive = tmp_path / "backup"
    backup(store, archive)
    target = tmp_path / "restored"
    before = inventory(archive)

    def interrupt_publication(staging, destination):
        assert destination == target and not target.exists()
        expected = str(target / "notes/personal")
        config = json.loads((staging / "state/config.json").read_text())
        assert config["projects"]["personal"]["path"] == expected
        with closing(sqlite3.connect(staging / "state/memory.db")) as connection:
            assert connection.execute("SELECT path FROM project").fetchone()[0] == expected
        raise OSError("interrupted before publication")

    with monkeypatch.context() as patch:
        patch.setattr(recovery, "publish", interrupt_publication)
        with pytest.raises(OSError, match="interrupted before publication"):
            restore(archive, target)

    assert not target.exists()
    assert not list(tmp_path.glob(f".{target.name}.*.tmp"))
    assert inventory(archive) == before

    restore(archive, target)
    assert (target / "manifest.json").exists()
    with sqlite3.connect(target / "state/memory.db") as connection:
        assert connection.execute("SELECT path FROM project").fetchone()[0] == str(target / "notes/personal")


def test_empty_project_survives_round_trip(store, tmp_path):
    empty = store / "notes/empty"
    empty.mkdir()
    config_path = store / "state/config.json"
    config = json.loads(config_path.read_text())
    config["projects"]["empty"] = {"path": str(empty), "mode": "local"}
    config_path.write_text(json.dumps(config))
    with sqlite3.connect(store / "state/memory.db") as connection:
        connection.execute("INSERT INTO project VALUES (2, 'empty', ?)", (str(empty),))
    before = inventory(store)

    archive = tmp_path / "backup"
    target = tmp_path / "restored"
    backup(store, archive)
    restore(archive, target)

    assert inventory(store) == before
    assert (archive / "notes/empty").is_dir()
    assert (target / "notes/empty").is_dir()
    with sqlite3.connect(target / "state/memory.db") as connection:
        assert {row[0] for row in connection.execute("SELECT name FROM project")} == {"personal", "empty"}


def test_restore_refuses_missing_empty_project_root(store, tmp_path):
    empty = store / "notes/empty"
    empty.mkdir()
    config_path = store / "state/config.json"
    config = json.loads(config_path.read_text())
    config["projects"]["empty"] = {"path": str(empty), "mode": "local"}
    config_path.write_text(json.dumps(config))
    with sqlite3.connect(store / "state/memory.db") as connection:
        connection.execute("INSERT INTO project VALUES (2, 'empty', ?)", (str(empty),))

    archive = tmp_path / "backup"
    backup(store, archive)
    expected = hashlib.sha256((archive / "manifest.json").read_bytes()).hexdigest()
    (archive / "notes/empty").rmdir()

    with pytest.raises(ValueError, match="Missing project root"):
        restore(archive, tmp_path / "restore", expected_manifest_digest=expected)

    assert not (tmp_path / "restore").exists()


def test_restore_refuses_symlink_swapped_before_open(store, tmp_path, monkeypatch):
    archive = tmp_path / "backup"
    backup(store, archive)
    victim = archive / "notes/personal/active.md"
    real_open = os.open
    swapped = False

    def swap_then_open(path, flags, *args, **kwargs):
        nonlocal swapped
        if not swapped and path == "active.md" and kwargs.get("dir_fd") is not None:
            swapped = True
            victim.unlink()
            victim.symlink_to(archive / "outside")
        return real_open(path, flags, *args, **kwargs)

    with monkeypatch.context() as patch:
        patch.setattr(os, "open", swap_then_open)
        with pytest.raises(ValueError, match="Link or special file"):
            restore(archive, tmp_path / "restore")

    assert swapped
    assert not (tmp_path / "restore").exists()


def test_restore_refuses_file_symlink(store, tmp_path):
    archive = tmp_path / "backup"
    backup(store, archive)
    (archive / "notes/personal/active.md").unlink()
    (archive / "notes/personal/active.md").symlink_to(store / "notes/personal/active.md")
    before = inventory(store)

    with pytest.raises(ValueError, match="Link or special file"):
        restore(archive, tmp_path / "restore")

    assert not (tmp_path / "restore").exists()
    assert not list(tmp_path.glob(".restore.*.tmp"))
    assert inventory(store) == before


def test_restore_does_not_follow_directory_symlink(store, tmp_path):
    archive = tmp_path / "backup"
    backup(store, archive)
    outside = tmp_path / "outside"
    outside.mkdir()
    (outside / "secret.md").write_text("outside content")
    (archive / "notes/personal/leak").symlink_to(outside, target_is_directory=True)

    with pytest.raises(ValueError, match="Link or special file"):
        restore(archive, tmp_path / "restore")

    assert not (tmp_path / "restore").exists()
    assert not (tmp_path / "restore/notes/personal/leak/secret.md").exists()
    assert not list(tmp_path.glob(".restore.*.tmp"))


def test_restore_refuses_special_file(store, tmp_path):
    archive = tmp_path / "backup"
    backup(store, archive)
    os.mkfifo(archive / "notes/personal/pipe")

    with pytest.raises(ValueError, match="Link or special file"):
        restore(archive, tmp_path / "restore")

    assert not (tmp_path / "restore").exists()


def test_restore_verifies_manifest_on_staging_copy(store, tmp_path, monkeypatch):
    archive = tmp_path / "backup"
    backup(store, archive)
    before = inventory(archive)
    original_copy_file = recovery._copy_file

    def tamper(fd, target):
        original_copy_file(fd, target)
        if target.name == "active.md":
            target.write_bytes(target.read_bytes() + b"tampered")

    with monkeypatch.context() as patch:
        patch.setattr(recovery, "_copy_file", tamper)
        with pytest.raises(ValueError, match="manifest mismatch"):
            restore(archive, tmp_path / "restore")

    assert not (tmp_path / "restore").exists()
    assert not list(tmp_path.glob(".restore.*.tmp"))
    assert inventory(archive) == before


def test_restore_optional_manifest_digest(store, tmp_path):
    archive = tmp_path / "backup"
    backup(store, archive)
    expected = hashlib.sha256((archive / "manifest.json").read_bytes()).hexdigest()

    restore(archive, tmp_path / "matching", expected_manifest_digest=expected)
    assert (tmp_path / "matching/manifest.json").exists()

    with pytest.raises(ValueError, match="Manifest digest mismatch"):
        restore(archive, tmp_path / "wrong", expected_manifest_digest="0" * 64)
    assert not (tmp_path / "wrong").exists()


def test_cli_restore_accepts_expected_manifest_digest(store, tmp_path, monkeypatch):
    from shared_memory.ops.__main__ import main

    archive = tmp_path / "backup"
    backup(store, archive)
    expected = hashlib.sha256((archive / "manifest.json").read_bytes()).hexdigest()
    target = tmp_path / "restored"
    monkeypatch.setattr(
        "sys.argv",
        ["ops", "restore", str(archive), str(target), "--expected-manifest-digest", expected],
    )
    original_umask = os.umask(0o077)
    try:
        main()
    finally:
        os.umask(original_umask)

    assert (target / "manifest.json").exists()


def test_cli_exits_cleanly_when_an_operation_is_refused(store, tmp_path, monkeypatch):
    from shared_memory.ops.__main__ import main

    destination = tmp_path / "exists"
    destination.mkdir()
    monkeypatch.setattr("sys.argv", ["memory-ops", "backup", str(store), str(destination)])

    with pytest.raises(SystemExit) as exit_info:
        main()

    assert exit_info.value.code == 1
