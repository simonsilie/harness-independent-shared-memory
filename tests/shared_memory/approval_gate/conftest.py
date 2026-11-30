import sys
from pathlib import Path
from typing import Any

import pytest

from shared_memory.approval_gate.writes import NativeCall, ProjectListing
from tests.shared_memory.approval_gate.support import FAKE_NATIVE, OTHER_PROJECT_ID, PROJECT_ID


@pytest.fixture
def native(tmp_path):
    script = tmp_path / "fake_native.py"
    script.write_text(FAKE_NATIVE)
    log = tmp_path / "native.log"
    log.write_text("")
    return [sys.executable, str(script), str(log), PROJECT_ID], log


@pytest.fixture
def listing(tmp_path: Path) -> ProjectListing:
    return {
        "projects": [
            {
                "name": "personal",
                "qualified_name": "Team Personal",
                "external_id": PROJECT_ID,
                "source": "local",
                "local_path": str(tmp_path),
            },
            {"name": "alpha", "external_id": OTHER_PROJECT_ID, "source": "local", "local_path": str(tmp_path)},
        ]
    }


@pytest.fixture
def call_native(listing: ProjectListing) -> NativeCall:
    async def call(_name, _arguments) -> dict[str, Any]:
        return dict(listing)

    return call
