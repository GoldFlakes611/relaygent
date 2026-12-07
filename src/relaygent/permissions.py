"""Per-worker permission plans and isolated OpenCode configuration.

OpenCode v2.4.x evaluates an ordered ``permissions`` array with the last
matching rule winning. Relaygent starts every generated worker document with a
broad deny and then appends narrow allows, so the safe result is deny-by-default
for anything the coordinator did not name. ``--auto`` settles only an ``ask``;
it cannot turn an explicit ``deny`` into an allow.

This is a permission layer inside OpenCode, not an OS sandbox. In particular,
shell commands run with the host user's authority and OpenCode's shell scanner
does not apply per-file read/edit rules to the files a command touches.
"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
from pathlib import Path
import re
from typing import Iterable

from .config import Settings, Trusted, default_protected_paths


class PermissionError(ValueError):
    """A requested worker permission is outside the trusted boundary."""


PROVIDER_KEYS = ("providers", "provider", "enabled_providers", "disabled_providers")
DENIAL_INSTRUCTIONS = """\
Relaygent permission policy:
- read: {read}
- write: {write}
- shell: {shell}
If a tool call is denied, do not retry it through another tool and do not try to
bypass the permission layer. Stop and report exactly:
DENIED
attempted: <tool and operation>
resource: <path, glob, or command>
necessity: <why this operation is needed>
minimum_permission: <smallest additional read/write/shell permission that would unblock it>
"""


@dataclass(frozen=True)
class PermissionPlan:
    workspace: Path
    read_paths: tuple[Path, ...]
    write_paths: tuple[Path, ...]
    shell_allowlist: tuple[str, ...]
    auto_approve: bool
    rules: tuple[dict[str, str], ...]

    def history(self, config_dir: Path | None = None) -> dict:
        data = {
            "workspace": str(self.workspace),
            "read_paths": [str(path) for path in self.read_paths],
            "write_paths": [str(path) for path in self.write_paths],
            "shell_allowlist": list(self.shell_allowlist),
            "auto_approve": self.auto_approve,
            "rules": [dict(rule) for rule in self.rules],
        }
        if config_dir is not None:
            data["config_dir"] = str(config_dir)
            data["config_path"] = str(config_dir / "opencode.json")
        return data


def _inside(path: Path, root: Path) -> bool:
    return path == root or root in path.parents


def _canonical(path: Path) -> Path:
    try:
        return path.expanduser().resolve(strict=False)
    except OSError:
        return path.expanduser().absolute()


def _overlaps(left: Path, right: Path) -> bool:
    return _inside(left, right) or _inside(right, left)


def _wildcard_match(value: str, pattern: str) -> bool:
    """Match OpenCode's small permission-pattern language (``*`` and ``?``)."""

    normalized = value.replace("\\", "/")
    escaped = pattern.replace("\\", "/")
    escaped = re.sub(r"([.+^${}()|\[\]\\])", r"\\\1", escaped)
    escaped = escaped.replace("*", ".*").replace("?", ".")
    if escaped.endswith(" .*"):
        escaped = escaped[:-3] + "( .*)?"
    return re.fullmatch(escaped, normalized, re.S) is not None


def _path_list(value, field: str) -> list[str]:
    if value is None:
        return []
    if not isinstance(value, list):
        raise PermissionError(f"{field} must be a list of path strings")
    result = []
    for item in value:
        if not isinstance(item, str) or not item.strip():
            raise PermissionError(f"{field} entries must be non-empty path strings")
        result.append(item)
    return result


def _relative_patterns(path: Path, workspace: Path) -> Iterable[str]:
    """OpenCode resources for paths in the same worktree are cwd-relative.

    A granted sibling or ancestor of the workspace therefore needs a ``../``
    pattern. These are harmless for genuinely external resources, which stay
    absolute and are covered by the absolute patterns.
    """

    try:
        relative = path.relative_to(workspace)
    except ValueError:
        relative = None
    if relative is not None:
        if relative == Path("."):
            yield "*"
        else:
            text = str(relative)
            yield text
            yield str(relative / "*")
        return
    try:
        text = os.path.relpath(path, workspace)
    except ValueError:  # different drives on Windows
        return
    if text == ".":
        yield "*"
        return
    # Ancestors (and the workspace itself) already receive a universal allow.
    if not text.startswith(".."):
        yield "*"
        return
    yield text
    yield str(Path(text) / "*")


def _resolve_path(value: str, workspace: Path, field: str) -> Path:
    path = Path(value).expanduser()
    if not path.is_absolute():
        path = workspace / path
    try:
        path = path.resolve(strict=False)
    except OSError as error:
        raise PermissionError(f"{field} path cannot be resolved: {value!r}: {error}") from None
    return path


def _validate_workspace(settings: Settings, workspace: Path) -> None:
    trusted = settings.trusted or Trusted()
    workspace = _canonical(workspace)
    if not workspace.is_dir():
        raise PermissionError(f"workspace is not a directory: {workspace}")
    roots = tuple(_canonical(root) for root in trusted.project_roots)
    if roots and not any(_inside(workspace, root) for root in roots):
        allowed = ", ".join(str(root) for root in roots)
        raise PermissionError(
            f"workspace {workspace} is outside trusted.project_roots ({allowed})"
        )
    for protected in (*trusted.protected_paths, settings.home):
        protected = _canonical(protected)
        if _overlaps(workspace, protected):
            raise PermissionError(
                f"workspace {workspace} overlaps protected path {protected}; "
                "choose a narrower trusted project root"
            )


def _validate_paths(
    settings: Settings,
    workspace: Path,
    values,
    *,
    field: str,
    roots: tuple[Path, ...],
) -> tuple[Path, ...]:
    trusted = settings.trusted or Trusted()
    result: list[Path] = []
    for raw in _path_list(values, field):
        path = _resolve_path(raw, workspace, field)
        if not path.is_dir():
            raise PermissionError(f"{field} entry is not a directory: {path}")
        if roots and not any(_inside(path, root) for root in roots):
            allowed = ", ".join(str(root) for root in roots)
            raise PermissionError(f"{field} entry {path} is outside trusted roots ({allowed})")
        for protected in (*trusted.protected_paths, settings.home):
            protected = _canonical(protected)
            if _overlaps(path, protected):
                raise PermissionError(
                    f"{field} entry {path} overlaps protected path {protected}"
                )
        if path != workspace and _inside(workspace, path):
            raise PermissionError(
                f"{field} entry {path} is an ancestor of the workspace; "
                "choose the workspace itself or a subdirectory"
            )
        if path not in result:
            result.append(path)
    return tuple(result)


def _shell_variants(pattern: str) -> list[str]:
    variants = [pattern]
    # A plain command name should also allow arguments; wildcard patterns are
    # already explicit about what they match.
    if "*" not in pattern and "?" not in pattern:
        variants.append(pattern + " *")
    return variants


def _validate_shell(settings: Settings, values) -> tuple[str, ...]:
    trusted = settings.trusted or Trusted()
    if values is None:
        return ()
    if not isinstance(values, list):
        raise PermissionError("shell_allowlist must be a list of command patterns")
    patterns: list[str] = []
    for raw in values:
        if not isinstance(raw, str) or not raw.strip():
            raise PermissionError("shell_allowlist entries must be non-empty strings")
        pattern = raw.strip()
        if any(ch in pattern for ch in "\x00\r\n"):
            raise PermissionError("shell_allowlist entries must not contain newlines or NUL")
        if pattern in ("*", "**"):
            raise PermissionError("shell_allowlist may not grant every command with '*'")
        variants = _shell_variants(pattern)
        # An empty trusted list means the local owner permits no shell commands
        # at all. A coordinator cannot open that boundary.
        if not trusted.shell_allowlist:
            raise PermissionError(
                "shell access is disabled by trusted.shell_allowlist; "
                "the local owner must enable specific command patterns first"
            )
        missing = [
            variant for variant in variants
            if not any(_wildcard_match(variant, allowed) for allowed in trusted.shell_allowlist)
        ]
        if missing:
            raise PermissionError(
                f"shell_allowlist pattern {pattern!r} is outside trusted.shell_allowlist"
            )
        for variant in variants:
            if variant not in patterns:
                patterns.append(variant)
    return tuple(patterns)


def _path_patterns(path: Path, workspace: Path) -> Iterable[str]:
    absolute = str(path)
    yield absolute
    yield str(path / "*")
    yield from _relative_patterns(path, workspace)


def _add_allow(rules: list[dict[str, str]], action: str, resource: str,
               *, force: bool = False) -> None:
    rule = {"action": action, "resource": resource, "effect": "allow"}
    if force or rule not in rules:
        rules.append(rule)


def _add_deny(rules: list[dict[str, str]], action: str, resource: str) -> None:
    rule = {"action": action, "resource": resource, "effect": "deny"}
    if rule not in rules:
        rules.append(rule)


def _protected_relative(path: Path, workspace: Path) -> str | None:
    try:
        text = path.relative_to(workspace)
    except ValueError:
        try:
            text = Path(os.path.relpath(path, workspace))
        except ValueError:
            return None
    text_string = str(text).replace(os.sep, "/")
    if text_string == ".":
        return "*"
    return text_string


def _build_rules(
    settings: Settings,
    workspace: Path,
    read_paths: tuple[Path, ...],
    write_paths: tuple[Path, ...],
    shell_allowlist: tuple[str, ...],
) -> tuple[dict[str, str], ...]:
    trusted = settings.trusted or Trusted()
    rules: list[dict[str, str]] = [
        {"action": "*", "resource": "*", "effect": "deny"},
    ]

    for path in read_paths:
        for pattern in _path_patterns(path, workspace):
            _add_allow(rules, "read", pattern)
    for path in write_paths:
        for pattern in _path_patterns(path, workspace):
            _add_allow(rules, "read", pattern)
            _add_allow(rules, "edit", pattern)

    # A universal workspace allow (`*`) also matches `../…` because `*` spans
    # separators. Deny parent traversal *after* the broad allows, then re-allow
    # only the siblings and the like that the coordinator explicitly named.
    for action in ("read", "edit"):
        _add_deny(rules, action, "..*")
        _add_deny(rules, action, "*..*")
    for path in read_paths:
        if not _inside(path, workspace):
            for pattern in _relative_patterns(path, workspace):
                # Append rather than de-duplicate: an identical rule may have
                # been added before the traversal deny above, so it must be
                # placed again after the deny to take effect.
                rules.append({"action": "read", "resource": pattern, "effect": "allow"})
    for path in write_paths:
        if not _inside(path, workspace):
            for pattern in _relative_patterns(path, workspace):
                rules.append({"action": "read", "resource": pattern, "effect": "allow"})
                rules.append({"action": "edit", "resource": pattern, "effect": "allow"})

    # Glob/grep check only their search pattern plus external_directory. They do
    # not apply per-file read rules inside the workspace. Enable them only when
    # the whole workspace is readable; otherwise they would pierce a narrower
    # read_paths grant. The `..*` deny after the allow prevents searching upward.
    if any(_inside(workspace, path) for path in read_paths):
        _add_allow(rules, "glob", "*")
        _add_allow(rules, "grep", "*")
    for action in ("glob", "grep"):
        _add_deny(rules, action, "..*")
        _add_deny(rules, action, "*..*")

    # The todo tool only stores session metadata; it cannot touch files.
    _add_allow(rules, "todowrite", "*")

    for pattern in shell_allowlist:
        _add_allow(rules, "shell", pattern)

    for path in (*read_paths, *write_paths):
        absolute = str(path)
        _add_allow(rules, "external_directory", absolute)
        _add_allow(rules, "external_directory", str(path / "*"))

    # Hard restrictions are last-match-wins, so they override every allow that
    # was added above. Both absolute (external) and workspace-relative
    # (same-worktree) resources are denied. Path validation also refuses to
    # grant an ancestor of these paths.
    for protected in (*trusted.protected_paths, settings.home):
        protected = _canonical(protected)
        absolute = str(protected)
        relative = _protected_relative(protected, workspace)
        for action in ("read", "edit", "external_directory"):
            _add_deny(rules, action, absolute)
            _add_deny(rules, action, str(protected / "*"))
        if relative is not None:
            for action in ("read", "edit"):
                _add_deny(rules, action, relative)
                if relative != "*":
                    _add_deny(rules, action, f"{relative}/*")
    return tuple(rules)


def plan(
    settings: Settings,
    workspace: Path,
    *,
    read_paths=None,
    write_paths=None,
    auto_approve: bool | None = None,
    shell_allowlist=None,
) -> PermissionPlan:
    """Validate requested permissions and build the effective worker plan."""

    trusted = settings.trusted or Trusted()
    try:
        workspace = workspace.expanduser().resolve(strict=True)
    except OSError as error:
        raise PermissionError(f"workspace cannot be resolved: {workspace}: {error}") from None
    _validate_workspace(settings, workspace)

    default_paths = [str(workspace)]
    read = _validate_paths(
        settings, workspace,
        default_paths if read_paths is None else read_paths,
        field="read_paths",
        roots=tuple(_canonical(root) for root in (trusted.read_roots or trusted.project_roots)),
    )
    write = _validate_paths(
        settings, workspace,
        default_paths if write_paths is None else write_paths,
        field="write_paths",
        roots=tuple(_canonical(root) for root in (trusted.write_roots or trusted.project_roots)),
    )
    # Write access implies read access.
    effective_read: list[Path] = list(read)
    for path in write:
        if path not in effective_read:
            effective_read.append(path)

    shell = _validate_shell(settings, shell_allowlist)
    approved = settings.auto_approve if auto_approve is None else auto_approve
    if type(approved) is not bool:
        raise PermissionError("auto_approve must be true or false")

    rules = _build_rules(settings, workspace, tuple(effective_read), write, shell)
    return PermissionPlan(
        workspace=workspace,
        read_paths=tuple(effective_read),
        write_paths=write,
        shell_allowlist=shell,
        auto_approve=approved,
        rules=rules,
    )


def _strip_jsonc(text: str) -> str:
    """Remove // and /* */ comments outside strings, then trailing commas."""

    out: list[str] = []
    index = 0
    in_string = False
    quote = ""
    escaped = False
    while index < len(text):
        char = text[index]
        following = text[index + 1] if index + 1 < len(text) else ""
        if in_string:
            out.append(char)
            if escaped:
                escaped = False
            elif char == "\\":
                escaped = True
            elif char == quote:
                in_string = False
            index += 1
            continue
        if char in ('"', "'"):
            in_string = True
            quote = char
            out.append(char)
            index += 1
            continue
        if char == "/" and following == "/":
            index += 2
            while index < len(text) and text[index] not in "\r\n":
                index += 1
            continue
        if char == "/" and following == "*":
            index += 2
            while index + 1 < len(text) and text[index:index + 2] != "*/":
                index += 1
            index = min(index + 2, len(text))
            continue
        out.append(char)
        index += 1
    return re.sub(r",(\s*[}\]])", r"\1", "".join(out))


def _read_config(path: Path) -> dict:
    try:
        text = path.read_text()
    except OSError as error:
        raise PermissionError(f"cannot read OpenCode config {path}: {error}") from None
    try:
        value = json.loads(text)
    except ValueError:
        try:
            value = json.loads(_strip_jsonc(text))
        except ValueError as error:
            raise PermissionError(f"cannot parse OpenCode config {path}: {error}") from None
    if not isinstance(value, dict):
        raise PermissionError(f"OpenCode config {path} is not a JSON object")
    return value


def opencode_config_files() -> list[Path]:
    """Config files to read provider definitions from, lowest priority first."""

    files: list[Path] = []
    xdg = os.environ.get("XDG_CONFIG_HOME")
    base = Path(xdg).expanduser() if xdg else Path.home() / ".config"
    directory = base / "opencode"
    files.extend([directory / "opencode.json", directory / "opencode.jsonc"])
    configured_dir = os.environ.get("OPENCODE_CONFIG_DIR")
    if configured_dir:
        directory = Path(configured_dir).expanduser()
        files.extend([directory / "opencode.json", directory / "opencode.jsonc"])
    explicit = os.environ.get("OPENCODE_CONFIG")
    if explicit:
        files.append(Path(explicit).expanduser())
    return list(dict.fromkeys(path.resolve(strict=False) for path in files))


def provider_config() -> dict:
    """Copy only provider definitions; never MCP servers, plugins or agents."""

    merged: dict = {}
    for path in opencode_config_files():
        if not path.is_file():
            continue
        document = _read_config(path)
        for key in PROVIDER_KEYS:
            if key not in document:
                continue
            value = document[key]
            if key in ("providers", "provider") and isinstance(value, dict):
                current = merged.setdefault(key, {})
                if isinstance(current, dict):
                    current.update(value)
                else:
                    merged[key] = dict(value)
            elif key in ("enabled_providers", "disabled_providers") and isinstance(value, list):
                merged[key] = list(value)
    return merged


def write_worker_config(settings: Settings, job_id: str, plan_value: PermissionPlan) -> Path:
    directory = settings.workers_dir / job_id
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    try:
        directory.chmod(0o700)
    except OSError:
        pass
    document = {
        "$schema": "https://opencode.ai/config.json",
        **provider_config(),
        # No MCP servers are copied. The explicit empty object also makes the
        # isolation intent visible in the generated document.
        "mcp": {"servers": {}},
        "permissions": [dict(rule) for rule in plan_value.rules],
    }
    path = directory / "opencode.json"
    path.write_text(json.dumps(document, indent=2) + "\n")
    try:
        path.chmod(0o600)
    except OSError:
        pass
    return directory


def worker_env(config_dir: Path) -> dict[str, str]:
    """Environment that makes the generated document the worker's only config."""

    env = dict(os.environ)
    env["OPENCODE_CONFIG_DIR"] = str(config_dir)
    env["OPENCODE_CONFIG_PROJECT_DISABLE"] = "1"
    env["OPENCODE_DISABLE_PROJECT_CONFIG"] = "1"
    env.pop("OPENCODE_CONFIG", None)
    env.pop("OPENCODE_CONFIG_CONTENT", None)
    return env


def prompt_with_policy(prompt: str, plan_value: PermissionPlan) -> str:
    read = ", ".join(str(path) for path in plan_value.read_paths) or "none"
    write = ", ".join(str(path) for path in plan_value.write_paths) or "none"
    shell = ", ".join(plan_value.shell_allowlist) or "none"
    return prompt + "\n\n" + DENIAL_INSTRUCTIONS.format(read=read, write=write, shell=shell)


def permission_changes(parent_job_id: str | None, before: dict | None,
                       after: dict) -> dict:
    changes: dict = {}
    if before:
        for key in ("read_paths", "write_paths", "shell_allowlist", "auto_approve"):
            if before.get(key) != after.get(key):
                changes[key] = {"from": before.get(key), "to": after.get(key)}
    return {"parent": parent_job_id, "changes": changes}


def trusted_summary(settings: Settings) -> dict:
    trusted = settings.trusted or Trusted()
    return {
        "project_roots": [str(path) for path in trusted.project_roots],
        "read_roots": [str(path) for path in (trusted.read_roots or trusted.project_roots)],
        "write_roots": [str(path) for path in (trusted.write_roots or trusted.project_roots)],
        "protected_paths": [str(path) for path in trusted.protected_paths],
        "shell_allowlist": list(trusted.shell_allowlist),
        "shell_enabled": bool(trusted.shell_allowlist),
    }
