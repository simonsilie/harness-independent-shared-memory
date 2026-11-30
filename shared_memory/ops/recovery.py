"""Same-version backup and isolated restore of a local Basic Memory store and its approval state."""

import errno
import fcntl
import hashlib
import json
import os
import shutil
import sqlite3
import stat
import tempfile
from collections.abc import Callable, Iterator
from contextlib import ExitStack, closing, contextmanager
from datetime import datetime, timezone
from pathlib import Path

from loguru import logger

from ..approval_gate.basic_memory_api import (
    DEFAULT_IGNORE_PATTERNS,
    parse_ignore_pattern_line,
    runtime_file_path_is_markdown_note,
    scan_local_project_index_files,
)
from ..approval_gate.config import DEFAULT_CONFIG_PATH, load_config
from .publication import publish

APPROVAL_DIRECTORY = "approvals"
APPROVAL_AUDIT_LOG = "approval-audit.jsonl"
CLOSED_BY_RECOVERY = "closed_by_recovery"
OBSERVATION_LOG = Path("observations/observations.jsonl")
DAMAGED_OBSERVATIONS = Path("state/observations-damaged")


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def read_database(path: Path) -> closing[sqlite3.Connection]:
    connection = sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return closing(connection)


def contained(root: Path, path: Path) -> Path:
    resolved = path.resolve()
    if not resolved.is_relative_to(root.resolve()) or path.is_symlink():
        raise ValueError(f"Path outside store or symbolic link: {path}")
    return resolved


# Agents can create files in the store while a backup runs. A planted symbolic link would copy data
# from outside the store into the archive, and a FIFO would block the backup. A path check followed by
# an open races with a swap of the entry, so the walk opens each entry relative to its already open
# parent directory without following links, checks the type with fstat on that descriptor and reads
# from it. O_NONBLOCK lets the open of a FIFO return so fstat can refuse it.
_OPEN_FLAGS = os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC


def _open_entry(parent_fd: int, name: str, path: Path) -> tuple[bool, int]:
    """Open a child relative to its parent directory, refusing links and special files."""
    try:
        fd = os.open(name, _OPEN_FLAGS, dir_fd=parent_fd)
    except OSError as error:
        if error.errno == errno.ELOOP:
            raise ValueError(f"Link or special file in store: {path}") from error
        raise
    mode = os.fstat(fd).st_mode
    if stat.S_ISDIR(mode):
        return True, fd
    if stat.S_ISREG(mode):
        return False, fd
    os.close(fd)
    raise ValueError(f"Link or special file in store: {path}")


@contextmanager
def _closing_fd(fd: int):
    try:
        yield fd
    finally:
        os.close(fd)


def _walk(root: Path, on_directory: Callable[[Path], None], on_file: Callable[[Path, int], None]) -> None:
    """Traverse root through directory descriptors; callbacks get paths relative to root."""
    root_fd = os.open(root, os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC)
    with _closing_fd(root_fd):
        _walk_fd(root_fd, Path(), on_directory, on_file)


def _walk_fd(
    dir_fd: int, prefix: Path, on_directory: Callable[[Path], None], on_file: Callable[[Path, int], None]
) -> None:
    with os.scandir(dir_fd) as entries:
        names = sorted(entry.name for entry in entries)
    for name in names:
        path = prefix / name
        is_directory, fd = _open_entry(dir_fd, name, path)
        with _closing_fd(fd):
            if is_directory:
                on_directory(path)
                _walk_fd(fd, path, on_directory, on_file)
            else:
                on_file(path, fd)


def _read_all(fd: int) -> bytes:
    chunks = []
    while chunk := os.read(fd, 1024 * 1024):
        chunks.append(chunk)
    return b"".join(chunks)


def inventory(root: Path) -> dict[str, str]:
    files: dict[str, str] = {}

    def record(relative: Path, fd: int) -> None:
        files[str(relative)] = hashlib.sha256(_read_all(fd)).hexdigest()

    _walk(root, lambda _: None, record)
    return files


def _copy_file(fd: int, target: Path) -> None:
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC
    with os.fdopen(os.open(target, flags, 0o600), "wb") as stream:
        while chunk := os.read(fd, 1024 * 1024):
            stream.write(chunk)


def _copy_tree(source: Path, destination: Path) -> None:
    with _closing_fd(os.open(source, _OPEN_FLAGS | os.O_DIRECTORY)) as fd:
        _copy_tree_fd(fd, destination)


def _copy_tree_fd(fd: int, destination: Path) -> None:
    destination.mkdir(mode=0o700, parents=True, exist_ok=True)
    _walk_fd(
        fd,
        Path(),
        lambda relative: (destination / relative).mkdir(mode=0o700, parents=True, exist_ok=True),
        lambda relative, child_fd: _copy_file(child_fd, destination / relative),
    )


def _open_optional(stack: ExitStack, parent_fd: int, name: str, *, directory: bool = False) -> int | None:
    try:
        is_directory, fd = _open_entry(parent_fd, name, Path(name))
    except FileNotFoundError:
        return None
    stack.enter_context(_closing_fd(fd))
    if is_directory != directory:
        expected = "directory" if directory else "file"
        raise ValueError(f"Expected a {expected} in store: {name}")
    return fd


def _open_approval_path(stack: ExitStack, path: Path, *, directory: bool = False) -> int | None:
    try:
        parent_fd = os.open(path.parent, _OPEN_FLAGS | os.O_DIRECTORY)
    except FileNotFoundError:
        return None
    with _closing_fd(parent_fd):
        return _open_optional(stack, parent_fd, path.name, directory=directory)


def _copy_approval_state(proposals: Path, audit: Path, staging: Path) -> None:
    with ExitStack() as stack:
        proposals_fd = _open_approval_path(stack, proposals, directory=True)
        lock_fd = None if proposals_fd is None else _open_optional(stack, proposals_fd, ".lock")
        if lock_fd is not None:
            fcntl.flock(lock_fd, fcntl.LOCK_SH)
        audit_fd = _open_approval_path(stack, audit)
        if audit_fd is not None:
            fcntl.flock(audit_fd, fcntl.LOCK_SH)
        if proposals_fd is not None:
            target = staging / APPROVAL_DIRECTORY
            _copy_tree_fd(proposals_fd, target)
            if audit.is_relative_to(proposals):
                (target / audit.relative_to(proposals)).unlink(missing_ok=True)
        if audit_fd is not None:
            _copy_file(audit_fd, staging / APPROVAL_AUDIT_LOG)
        # The first gate writer creates the proposal lock before changing proposals.
        if lock_fd is None:
            if proposals_fd is None:
                proposals_fd = _open_approval_path(stack, proposals, directory=True)
            if proposals_fd is not None and _open_optional(stack, proposals_fd, ".lock") is not None:
                raise ValueError("Approval state was initialized during backup; retry into a new destination")


def _ignore_patterns(path: Path) -> Iterator[str]:
    with path.open(encoding="utf-8-sig") as stream:
        for line in stream:
            if (pattern := parse_ignore_pattern_line(line)) is not None:
                yield pattern


def validate_notes(root: Path, *, destination: Path | None = None) -> None:
    config = json.loads((root / "state/config.json").read_text())
    # The native loader resolves .bmignore from the process environment, which may point to the live store.
    try:
        global_patterns = set(_ignore_patterns(root / "state/.bmignore")) or DEFAULT_IGNORE_PATTERNS
    except OSError, UnicodeError:
        global_patterns = DEFAULT_IGNORE_PATTERNS
    with read_database(root / "state/memory.db") as connection:
        if connection.execute("PRAGMA integrity_check").fetchone()[0] != "ok":
            raise ValueError("SQLite integrity check failed")
        if connection.execute("PRAGMA foreign_key_check").fetchall():
            raise ValueError("SQLite foreign key check failed")
        projects = connection.execute("SELECT id, name, path FROM project").fetchall()
        if {p["name"] for p in projects} != set(config["projects"]):
            raise ValueError("Configured/database projects differ")
        for project in projects:
            stored_path = Path(config["projects"][project["name"]]["path"])
            if Path(project["path"]) != stored_path:
                raise ValueError("Configured/database project paths differ")
            relative = stored_path.relative_to(destination) if destination is not None else stored_path
            project_root = contained(root, root / relative)
            if not project_root.is_dir():
                raise ValueError(f"Missing project root: {project_root}")
            notes = connection.execute("SELECT * FROM note_content WHERE project_id=?", (project["id"],)).fetchall()
            for note in notes:
                path = contained(project_root, project_root / note["file_path"])
                if digest(path) != note["db_checksum"] or path.read_bytes() != note["markdown_content"].encode():
                    raise ValueError(f"File/database mismatch: {path}")
            project_patterns = global_patterns.copy()
            try:
                project_patterns.update(_ignore_patterns(project_root / ".gitignore"))
            except OSError, UnicodeError:
                # The native loader keeps rules already read from a project's .gitignore.
                pass
            scan = scan_local_project_index_files(
                project_root,
                ignore_patterns=project_patterns,
                strict=True,
            )
            markdown_paths = {path for path in scan.file_paths if runtime_file_path_is_markdown_note(path)}
            if markdown_paths - {note["file_path"] for note in notes}:
                raise ValueError(f"Unindexed or missing Markdown in {project['name']}")


def _jsonl_problem(path: Path, *, require_lf: bool = True) -> str | None:
    with path.open("rb") as stream:
        for number, line in enumerate(stream, 1):
            if require_lf and not line.endswith(b"\n"):
                return f"line {number} has no terminating LF"
            if not line.strip():
                continue
            try:
                record = json.loads(line.decode("utf-8"))
            except ValueError, RecursionError:
                return f"invalid JSON on line {number}"
            if not isinstance(record, dict):
                return f"line {number} is not a JSON object"
    return None


def _check_observations(root: Path, *, restoring: bool = False) -> None:
    log = root / OBSERVATION_LOG
    if not log.exists() or (problem := _jsonl_problem(log, require_lf=False)) is None:
        return
    if restoring:
        evidence = root / DAMAGED_OBSERVATIONS
        evidence.mkdir(mode=0o700, exist_ok=True)
        quarantine = Path(tempfile.mkdtemp(prefix="damaged-", dir=evidence))
        preserved = quarantine / log.name
        log.rename(preserved)
        log.touch(mode=0o600, exist_ok=False)
        logger.warning("Observation log: {}; original preserved at {}", problem, preserved.relative_to(root))
    else:
        logger.warning("Observation log: {}; snapshot retains {} unchanged", problem, OBSERVATION_LOG)


def check_approval_state(root: Path, *, restoring: bool = False) -> None:
    damaged: dict[Path, str] = {}
    audit = root / APPROVAL_AUDIT_LOG
    if audit.exists() and (problem := _jsonl_problem(audit)) is not None:
        damaged[audit] = f"Approval audit log: {problem}"
    proposals = root / APPROVAL_DIRECTORY
    for path in sorted(proposals.glob("*.json")):
        try:
            proposal = json.loads(path.read_text(encoding="utf-8"))
        except ValueError, RecursionError:
            proposal = None
        if (
            not isinstance(proposal, dict)
            or proposal.get("id") != path.stem
            or not isinstance(proposal.get("status"), str)
        ):
            damaged[path] = f"Invalid approval proposal {path.name}"
        elif restoring and proposal["status"] == "pending":
            proposal["status"] = CLOSED_BY_RECOVERY
            proposal["closed_from_status"] = "pending"
            proposal["closed_at"] = datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")
            path.write_text(json.dumps(proposal, indent=2, sort_keys=True) + "\n", encoding="utf-8")

    if damaged and restoring:
        proposals.mkdir(mode=0o700, exist_ok=True)
        quarantine = Path(tempfile.mkdtemp(prefix="damaged-", dir=proposals))
        for path, reason in damaged.items():
            target = quarantine / path.name
            path.rename(target)
            logger.warning("{}; original preserved at {}", reason, target.relative_to(root))
    else:
        for path, reason in damaged.items():
            logger.warning("{}; snapshot retains {} unchanged", reason, path.relative_to(root))


def backup(
    source: Path,
    destination: Path,
    *,
    approval_config: Path | None = None,
    use_default_approval_config: bool = True,
) -> None:
    source, destination = source.resolve(), destination.parent.resolve() / destination.name
    if destination.is_relative_to(source):
        raise ValueError("Backup must be outside the live store")
    config_path = source / "state/config.json"
    config_bytes = config_path.read_bytes()
    config = json.loads(config_bytes)
    if config["database_backend"] != "sqlite" or config.get("database_url"):
        raise ValueError("Expected the local SQLite configuration")
    if destination.exists(follow_symlinks=False):
        raise FileExistsError(f"Backup destination exists: {destination}")
    proposals, audit = source / APPROVAL_DIRECTORY, source / APPROVAL_AUDIT_LOG
    if approval_config is not None or (use_default_approval_config and DEFAULT_CONFIG_PATH.is_file()):
        gate = load_config(approval_config or DEFAULT_CONFIG_PATH)
        state = (gate.env or {}).get("BASIC_MEMORY_CONFIG_DIR")
        state_dir = Path(state).expanduser() if state is not None else None
        if state_dir is not None and state_dir.is_dir() and state_dir.samefile(source / "state"):
            proposals = gate.proposals_dir.parent.resolve() / gate.proposals_dir.name
            audit = gate.audit_log.parent.resolve() / gate.audit_log.name
        elif approval_config is not None:
            raise ValueError("Approval configuration does not point to the source store's state directory")
    if destination.is_relative_to(proposals):
        raise ValueError("Backup must be outside the configured approval proposal directory")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent))
    try:
        (staging / "state").mkdir(mode=0o700)
        # Capture approval state first: an approved proposal must predate the database
        # snapshot, so its note is included there.
        _copy_approval_state(proposals, audit, staging)
        with (
            read_database(source / "state/memory.db") as live,
            closing(sqlite3.connect(staging / "state/memory.db")) as copy,
        ):
            live.backup(copy)
            # A standalone snapshot must not depend on mutable WAL/SHM sidecars.
            mode = copy.execute("PRAGMA journal_mode=DELETE").fetchone()[0]
            if mode != "delete":
                raise ValueError(f"Unexpected snapshot journal mode: {mode}")
        for name, project in config["projects"].items():
            if project.get("mode") != "local":
                raise ValueError(f"Non-local project: {name}")
            path = contained(source, Path(project["path"]))
            relative = path.relative_to(source)
            _copy_tree(path, staging / relative)
            project["path"] = str(relative)
        (staging / OBSERVATION_LOG.parent).mkdir(mode=0o700)
        with (source / OBSERVATION_LOG).open("rb") as stream:
            fcntl.flock(stream, fcntl.LOCK_SH)
            _copy_file(stream.fileno(), staging / OBSERVATION_LOG)
        if (source / DAMAGED_OBSERVATIONS).exists():
            _copy_tree(source / DAMAGED_OBSERVATIONS, staging / DAMAGED_OBSERVATIONS)
        shutil.copyfile(source / "state/.bmignore", staging / "state/.bmignore")
        (staging / "state/config.original.json").write_bytes(config_bytes)
        (staging / "state/config.json").write_text(json.dumps(config, indent=2) + "\n")
        with closing(sqlite3.connect(staging / "state/memory.db")) as connection, connection:
            for name, project in config["projects"].items():
                connection.execute("UPDATE project SET path=? WHERE name=?", (project["path"], name))
        if config_path.read_bytes() != config_bytes:
            raise ValueError("Configuration changed during backup; retry into a new destination")
        validate_notes(staging)
        check_approval_state(staging)
        _check_observations(staging)
        sidecars = sorted(path.name for path in (staging / "state").glob("memory.db-*"))
        if sidecars:
            raise ValueError(f"Unexpected snapshot sidecars: {', '.join(sidecars)}")
        manifest = {"created_at": datetime.now(timezone.utc).isoformat(), "files": inventory(staging)}
        (staging / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
        for path in staging.rglob("*"):
            path.chmod(0o700 if path.is_dir() else 0o600)
        publish(staging, destination)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise


def restore(archive: Path, destination: Path, *, expected_manifest_digest: str | None = None) -> None:
    """Restore a backup, optionally checking manifest.json against a digest held in a trusted store.

    Nothing in the archive is trusted until it has been copied into a private staging
    directory and the complete manifest has been verified there.
    """
    archive, destination = archive.resolve(), destination.parent.resolve() / destination.name
    if destination.is_relative_to(archive) or archive.is_relative_to(destination):
        raise ValueError("Restore must be separate from the backup")
    if destination.exists(follow_symlinks=False):
        raise FileExistsError(f"Restore destination exists: {destination}")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    staging = Path(tempfile.mkdtemp(prefix=f".{destination.name}.", suffix=".tmp", dir=destination.parent))
    try:
        # Copy before verifying: the archive may change underneath us or be on mutable
        # storage. Refusing links and special files here also stops copytree from
        # pulling content from outside the archive via directory symlinks.
        _copy_tree(archive, staging)
        manifest_bytes = (staging / "manifest.json").read_bytes()
        if (
            expected_manifest_digest is not None
            and hashlib.sha256(manifest_bytes).hexdigest() != expected_manifest_digest
        ):
            raise ValueError("Manifest digest mismatch")
        manifest = json.loads(manifest_bytes)
        actual = inventory(staging)
        del actual["manifest.json"]
        if actual != manifest["files"]:
            raise ValueError("Backup manifest mismatch")
        validate_notes(staging)
        config_path = staging / "state/config.json"
        config = json.loads(config_path.read_text())
        with closing(sqlite3.connect(staging / "state/memory.db")) as connection, connection:
            for name, project in config["projects"].items():
                relative = contained(staging, staging / project["path"]).relative_to(staging)
                project["path"] = str(destination / relative)
                connection.execute("UPDATE project SET path=? WHERE name=?", (project["path"], name))
        config_path.write_text(json.dumps(config, indent=2) + "\n")
        check_approval_state(staging, restoring=True)
        _check_observations(staging, restoring=True)
        validate_notes(staging, destination=destination)
        publish(staging, destination)
    except BaseException:
        shutil.rmtree(staging, ignore_errors=True)
        raise
