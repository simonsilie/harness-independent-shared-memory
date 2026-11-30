"""Initialize, back up, restore and export a local Basic Memory store."""

import json
import os
import subprocess
import sys
from pathlib import Path

import configargparse
from loguru import logger

from . import backup, export, restore


def init_store() -> None:
    executable = Path(sys.executable).with_name("basic-memory")
    if not os.access(executable, os.X_OK):
        raise SystemExit("Set up the repository environment as described in README.md first.")

    store = Path.home() / "SharedMemory"
    try:
        store.mkdir()
    except FileExistsError:
        raise SystemExit(f"Shared memory store already exists: {store}") from None

    state = store / "state"
    observations = store / "observations"
    projects = {
        "personal": store / "notes/personal",
        "example": store / "notes/projects/example",
    }
    for directory in (state, observations, *projects.values()):
        directory.mkdir(parents=True)
    (state / ".bmignore").touch()
    (observations / "observations.jsonl").touch()
    config = {
        "projects": {name: {"path": str(path), "mode": "local"} for name, path in projects.items()},
        "default_project": "personal",
        "database_backend": "sqlite",
        "semantic_embedding_provider": "fastembed",
        "auto_update": False,
        "logfire_enabled": False,
    }
    (state / "config.json").write_text(json.dumps(config, indent=2) + "\n", encoding="utf-8")
    env = os.environ | {"BASIC_MEMORY_CONFIG_DIR": str(state), "BASIC_MEMORY_FORCE_LOCAL": "true"}
    os.execve(executable, [str(executable), "project", "list", "--local"], env)


def main() -> None:
    parser = configargparse.ArgumentParser(description=__doc__)
    commands = parser.add_subparsers(dest="operation", required=True)
    commands.add_parser("init", help="Create a private store at ~/SharedMemory")
    for name, help_text in (
        ("backup", "Back up a live store into a new destination"),
        ("restore", "Restore a backup into a new destination"),
        ("export", "Export every configured project as portable OKF bundles"),
    ):
        command = commands.add_parser(name, help=help_text)
        command.add_argument("source", type=Path, nargs="?")
        command.add_argument("destination", type=Path, nargs="?")
        command.add_argument(
            "--source", dest="configured_source", type=Path, metavar="PATH", env_var="SHARED_MEMORY_OPS_SOURCE"
        )
        command.add_argument(
            "--destination",
            dest="configured_destination",
            type=Path,
            metavar="PATH",
            env_var="SHARED_MEMORY_OPS_DESTINATION",
        )
        if name == "backup":
            command.add_argument(
                "--approval-config",
                type=Path,
                env_var="SHARED_MEMORY_APPROVAL_CONFIG",
                help="Gate configuration for this store (uses the default gate configuration when it matches)",
            )
            command.add_argument(
                "--no-default-approval-config",
                dest="use_default_approval_config",
                action="store_false",
                help="Use standard approval paths unless a gate configuration is explicitly selected",
            )
        elif name == "restore":
            command.add_argument(
                "--expected-manifest-digest",
                env_var="SHARED_MEMORY_RESTORE_EXPECTED_MANIFEST_DIGEST",
                help="SHA-256 of manifest.json obtained from a trusted source",
            )
    args = parser.parse_args()
    os.umask(0o077)
    if args.operation == "init":
        init_store()
        return
    source = args.source or args.configured_source
    destination = args.destination or args.configured_destination
    if source is None or destination is None:
        parser.error("source and destination are required")
    try:
        if args.operation == "backup":
            backup(
                source,
                destination,
                approval_config=args.approval_config,
                use_default_approval_config=args.use_default_approval_config,
            )
        elif args.operation == "restore":
            restore(source, destination, expected_manifest_digest=args.expected_manifest_digest)
        else:
            export(source, destination)
    except (OSError, ValueError, subprocess.CalledProcessError) as error:
        logger.error("{} failed: {}", args.operation, error)
        raise SystemExit(1) from None
    sys.stdout.write(f"{destination}\n")


if __name__ == "__main__":
    main()
