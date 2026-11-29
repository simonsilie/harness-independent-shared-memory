"""Publish a staged directory without replacing the destination."""

import ctypes
import os
import sys
from pathlib import Path


def publish(staging: Path, destination: Path) -> None:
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
        raise NotImplementedError("Atomic directory publication requires macOS or Linux")
    if result != 0:
        error = ctypes.get_errno()
        raise OSError(error, os.strerror(error), destination)
