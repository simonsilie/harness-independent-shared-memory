"""Portable OKF export of every configured project in a local store."""

import ctypes
import json
import os
import subprocess
import sys
from pathlib import Path
from tempfile import TemporaryDirectory


def _publish(staging: Path, destination: Path) -> None:
    libc = ctypes.CDLL(None, use_errno=True)
    source_path, target_path = os.fsencode(staging), os.fsencode(destination)
    # A normal rename can replace an empty directory created after the existence check.
    if sys.platform == "darwin":
        rename_excl = 0x00000004
        result = libc.renamex_np(source_path, target_path, rename_excl)
    elif sys.platform == "linux":
        at_fdcwd = -100
        rename_noreplace = 1
        result = libc.renameat2(at_fdcwd, source_path, at_fdcwd, target_path, rename_noreplace)
    else:
        raise NotImplementedError("Atomic export publication requires macOS or Linux")
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), destination)


def export(source: Path, destination: Path) -> Path:
    """Export all configured projects into separate bundles and return the export root."""
    source, destination = source.resolve(), destination.resolve()
    config = json.loads((source / "state/config.json").read_text())
    names = sorted(config["projects"])
    for name in names:
        # A single safe path segment keeps every bundle target under bundles/;
        # reject separators, absolute paths, backslashes and NUL bytes.
        if not name or name in {".", ".."} or name != Path(name).name or any(c in name for c in ("\\", "\x00")):
            raise ValueError(f"Unsafe project name: {name!r}")
    default = config.get("default_project", "personal")
    home = (source / Path(config["projects"][default]["path"])).resolve()
    env = os.environ | {
        "BASIC_MEMORY_CONFIG_DIR": str(source / "state"),
        "BASIC_MEMORY_HOME": str(home),
        "BASIC_MEMORY_FORCE_LOCAL": "true",
        "BASIC_MEMORY_AUTO_UPDATE": "false",
        "HF_HUB_OFFLINE": "1",
    }
    if destination.exists():
        raise FileExistsError(f"Export destination exists: {destination}")
    destination.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    executable = Path(sys.executable).with_name("basic-memory")
    with TemporaryDirectory(prefix=".export-", suffix=".tmp", dir=destination.parent) as staging:
        bundles = Path(staging) / "bundles"
        for name in names:
            subprocess.run(
                [str(executable), "okf", "export", str(bundles / name), "--project", name, "--json"],
                env=env,
                check=True,
            )
        _publish(Path(staging), destination)
    return destination
