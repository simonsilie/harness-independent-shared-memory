"""Configuration shared by the approval gate and owner CLI."""

import json
from pathlib import Path
from typing import Annotated, Any

import configargparse
from pydantic import BaseModel, BeforeValidator, ConfigDict, Field, field_validator

from . import ProposalError

DEFAULT_CONFIG_PATH = Path(__file__).with_name("config.json")


def _expanduser(value: Any) -> Any:
    return Path(value).expanduser() if isinstance(value, (str, Path)) else value


class Config(BaseModel):
    model_config = ConfigDict(frozen=True)

    native_command: list[str] = Field(min_length=1)
    proposals_dir: Annotated[Path, BeforeValidator(_expanduser)]
    audit_log: Annotated[Path, BeforeValidator(_expanduser)]
    ttl_hours: int = Field(default=24, gt=0)
    env: dict[str, str] | None = None

    @field_validator("native_command")
    @classmethod
    def expand_native_executable(cls, command: list[str]) -> list[str]:
        if command[0].startswith("~"):
            return [str(Path(command[0]).expanduser()), *command[1:]]
        return command


def add_config_argument(parser: configargparse.ArgumentParser) -> None:
    parser.add_argument("--config", type=Path, default=DEFAULT_CONFIG_PATH, env_var="SHARED_MEMORY_APPROVAL_CONFIG")


def load_config(path: Path) -> Config:
    path = path.resolve()
    try:
        config = Config.model_validate(json.loads(path.read_text()))
    # Covers malformed JSON as well as pydantic's ValidationError, both ValueError subclasses.
    except ValueError as error:
        raise ProposalError(f"Invalid config {path}: {error}") from error
    executable, *args = config.native_command
    return config.model_copy(
        update={
            "proposals_dir": path.parent / config.proposals_dir,
            "audit_log": path.parent / config.audit_log,
            "native_command": [str(path.parent / executable) if "/" in executable else executable, *args],
        }
    )
