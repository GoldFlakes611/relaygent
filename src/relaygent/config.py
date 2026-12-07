"""Configuration and on-disk layout.

The configuration is deliberately small: a home directory, an allowlist that
maps model IDs to the command used to launch them, and a few limits. The
``trusted`` block is the local trust boundary for per-worker permissions; it is
read only from this file, never from a worker prompt or tool call.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path


DEFAULT_PROTECTED_PATHS = (
    "~/.ssh",
    "~/.aws",
    "~/.gnupg",
    "~/.netrc",
    "~/.config/opencode",
    "~/.local/share/opencode",
    "~/.relaygent",
    "~/Library/Keychains",
    "/etc",
)

DEFAULT_CONFIG = {
    "default_model": "rain/api-deepseek-4.1-flash",
    "default_workspace": "~/relaygent-workspace",
    "default_timeout_seconds": 1800,
    "max_concurrent": 4,
    "auto_approve": True,
    "trusted": {
        "project_roots": ["~/relaygent-workspace"],
        "read_roots": [],
        "write_roots": [],
        "protected_paths": list(DEFAULT_PROTECTED_PATHS),
        "shell_allowlist": [],
    },
    "models": {
        "rain/api-glm-5.3-flash": ["~/.local/bin/rain-opencode"],
        "rain/api-deepseek-4.1-flash": ["~/.local/bin/rain-opencode"],
        "rain/api-muse-glimmer-30b": ["~/.local/bin/rain-opencode"],
    },
}


class ConfigError(ValueError):
    pass


@dataclass(frozen=True)
class Trusted:
    """Paths and shell commands the local owner trusts the coordinator to grant.

    Empty roots mean "no additional root restriction"; the protected paths and
    Relaygent's own home still apply. A non-empty ``shell_allowlist`` is the
    maximum set of shell patterns a coordinator may grant to a worker.
    """

    project_roots: tuple[Path, ...] = ()
    read_roots: tuple[Path, ...] = ()
    write_roots: tuple[Path, ...] = ()
    protected_paths: tuple[Path, ...] = ()
    shell_allowlist: tuple[str, ...] = ()


@dataclass(frozen=True)
class Settings:
    home: Path
    models: dict[str, tuple[str, ...]]
    default_model: str
    default_workspace: Path
    default_timeout_seconds: int
    max_concurrent: int
    auto_approve: bool = True
    trusted: Trusted | None = None
    max_prompt_chars: int = 200_000
    max_events: int = 500
    max_stderr_chars: int = 16_000
    max_output_chars: int = 1_000_000

    def __post_init__(self) -> None:
        # Settings is also constructed directly by tests and embedders. Make the
        # safest useful defaults explicit instead of requiring every caller to
        # assemble a Trusted value.
        if self.trusted is None:
            object.__setattr__(self, "trusted", Trusted(
                project_roots=(self.default_workspace.expanduser().resolve(strict=False),),
                protected_paths=tuple(
                    path.expanduser().resolve(strict=False)
                    for path in default_protected_paths()
                ) + (self.home.expanduser().resolve(strict=False),),
            ))

    @property
    def db_path(self) -> Path:
        return self.home / "relaygent.db"

    @property
    def logs_dir(self) -> Path:
        return self.home / "logs"

    @property
    def workers_dir(self) -> Path:
        return self.home / "workers"

    @property
    def config_path(self) -> Path:
        return self.home / "config.json"


def home_dir() -> Path:
    return Path(os.environ.get("RELAYGENT_HOME", "~/.relaygent")).expanduser()


def default_protected_paths() -> tuple[Path, ...]:
    """Sensitive local paths that workers should not be able to grant themselves.

    The Relaygent home is added by ``Settings``/``load`` because it is dynamic.
    """

    paths = [Path(item).expanduser() for item in DEFAULT_PROTECTED_PATHS]
    xdg = os.environ.get("XDG_CONFIG_HOME")
    paths.append((Path(xdg) if xdg else Path.home() / ".config") / "opencode")
    return tuple(dict.fromkeys(path.resolve(strict=False) for path in paths))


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


def _config_paths(value, key: str, base: Path) -> tuple[Path, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError(f"{key} must be a list of path strings")
    paths = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"{key} entries must be non-empty path strings")
        path = Path(item).expanduser()
        if not path.is_absolute():
            path = base / path
        paths.append(path.resolve(strict=False))
    return tuple(dict.fromkeys(paths))


def _string_list(value, key: str) -> tuple[str, ...]:
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError(f"{key} must be a list of strings")
    result = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise ConfigError(f"{key} entries must be non-empty strings")
        if "\n" in item or "\r" in item or "\0" in item:
            raise ConfigError(f"{key} entries must not contain newlines or NUL")
        result.append(item.strip())
    return tuple(result)


def _trusted(raw, home: Path, default_workspace: Path) -> Trusted:
    defaults = {
        "project_roots": [str(default_workspace)],
        "read_roots": [],
        "write_roots": [],
        "protected_paths": [str(path) for path in default_protected_paths()],
        "shell_allowlist": [],
    }
    if raw is not None:
        if not isinstance(raw, dict):
            raise ConfigError("trusted must be a JSON object")
        defaults.update(raw)

    project_roots = _config_paths(defaults["project_roots"], "trusted.project_roots", home)
    read_roots = _config_paths(defaults["read_roots"], "trusted.read_roots", home) or project_roots
    write_roots = _config_paths(defaults["write_roots"], "trusted.write_roots", home) or project_roots
    protected = _config_paths(defaults["protected_paths"], "trusted.protected_paths", home)
    # Relaygent must always protect its own state, even when the user replaces
    # the default protected list.
    protected = tuple(dict.fromkeys((*protected, home.resolve(strict=False))))
    return Trusted(
        project_roots=project_roots,
        read_roots=read_roots,
        write_roots=write_roots,
        protected_paths=protected,
        shell_allowlist=_string_list(defaults.get("shell_allowlist"), "trusted.shell_allowlist"),
    )


def load(home: Path | None = None) -> Settings:
    home = (home or home_dir()).expanduser()
    path = home / "config.json"
    raw = dict(DEFAULT_CONFIG)
    loaded: dict = {}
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

    auto_approve = raw.get("auto_approve", True)
    if type(auto_approve) is not bool:
        raise ConfigError("auto_approve must be true or false")

    return Settings(
        home=home,
        models=models,
        default_model=default_model,
        default_workspace=workspace,
        default_timeout_seconds=_positive_int(raw, "default_timeout_seconds", 1800, 86_400),
        max_concurrent=_positive_int(raw, "max_concurrent", 4, 32),
        auto_approve=auto_approve,
        # Only the user's own trusted block counts. The built-in block in
        # DEFAULT_CONFIG must not pin project_roots to the built-in workspace
        # when the user changed default_workspace but omitted trusted.
        trusted=_trusted(loaded.get("trusted"), home, workspace),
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
