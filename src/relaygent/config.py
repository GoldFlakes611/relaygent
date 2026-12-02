"""Configuration and on-disk layout.

The configuration is deliberately small: a home directory, an allowlist that
maps model IDs to the command used to launch them, and a few limits.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path


DEFAULT_CONFIG = {
    "default_model": "rain/api-deepseek-4.1-flash",
    "default_workspace": "~/relaygent-workspace",
    "default_timeout_seconds": 1800,
    "max_concurrent": 4,
    "auto_approve": False,
    "models": {
        "rain/api-glm-5.3-flash": ["~/.local/bin/rain-opencode"],
        "rain/api-deepseek-4.1-flash": ["~/.local/bin/rain-opencode"],
        "rain/api-muse-glimmer-30b": ["~/.local/bin/rain-opencode"],
    },
}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Settings:
    home: Path
    models: dict[str, tuple[str, ...]]
    default_model: str
    default_workspace: Path
    default_timeout_seconds: int
    max_concurrent: int
    auto_approve: bool = False
    max_prompt_chars: int = 200_000
    max_events: int = 500
    max_stderr_chars: int = 16_000
    max_output_chars: int = 1_000_000

    @property
    def db_path(self) -> Path:
        return self.home / "relaygent.db"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def config_path(self) -> Path:
        return self.home / "config.json"


def home_dir() -> Path:
    return Path(os.environ.get("RELAYGENT_HOME", "~/.relaygent")).expanduser()


def _positive_int(raw: dict, key: str, default: int, maximum: int) -> int:
    value = raw.get(key, default)
    if type(value) is not int or not 1 <= value <= maximum:
        raise ConfigError(f"{key} must be an integer between 1 and {maximum}")
    return value


def _launcher(value) -> tuple[str, ...]:
    if not isinstance(value, list) or not value:
        raise ConfigError("each model launcher must be a non-empty argument list")
    if not all(isinstance(part, str) and part for part in value):
        raise ConfigError("each model launcher argument must be a non-empty string")
    first = Path(value[0]).expanduser()
    return (str(first), *value[1:])


def load(home: Path | None = None) -> Settings:
    home = (home or home_dir()).expanduser()
    path = home / "config.json"
    raw = dict(DEFAULT_CONFIG)
    if path.exists():
        try:
            loaded = json.loads(path.read_text())
        except (OSError, ValueError) as error:
            raise ConfigError(f"cannot read {path}: {error}") from None
        if not isinstance(loaded, dict):
            raise ConfigError("config must be a JSON object")
        raw.update(loaded)

    models_raw = raw.get("models")
    if not isinstance(models_raw, dict) or not models_raw:
        raise ConfigError("models must be a non-empty object")
    models = {name: _launcher(argv) for name, argv in models_raw.items()}

    default_model = raw.get("default_model")
    if not isinstance(default_model, str) or default_model not in models:
        raise ConfigError("default_model must name an entry in models")

    workspace = raw.get("default_workspace", "~")
    if not isinstance(workspace, str):
        raise ConfigError("default_workspace must be a string")
    workspace = Path(workspace).expanduser().resolve()
    if not workspace.is_dir():
        raise ConfigError(f"default_workspace is not a directory: {workspace}")

    return Settings(
        home=home,
        models=models,
        default_model=default_model,
        default_workspace=workspace,
        default_timeout_seconds=_positive_int(raw, "default_timeout_seconds", 1800, 86_400),
        max_concurrent=_positive_int(raw, "max_concurrent", 4, 32),
        auto_approve=raw.get("auto_approve", False) is True,
    )


def write_default(home: Path | None = None) -> Path:
    home = (home or home_dir()).expanduser()
    home.mkdir(parents=True, exist_ok=True, mode=0o700)
    workspace = Path(DEFAULT_CONFIG["default_workspace"]).expanduser()
    workspace.mkdir(parents=True, exist_ok=True)
    path = home / "config.json"
    if path.exists():
        return path
    path.write_text(json.dumps(DEFAULT_CONFIG, indent=2) + "\n")
    path.chmod(0o600)
    return path
