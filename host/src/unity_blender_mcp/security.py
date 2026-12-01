"""Path sandboxing, virtual root mapping, Bearer auth, and read-only/pause access guards."""

from __future__ import annotations

import hmac
import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Mapping

from .config import AppConfig, expand_env_path, generate_token

_VIRTUAL_AT_RE = re.compile(r"^@([A-Za-z0-9_.-]+)(?:[\\/](.*))?$")
_VIRTUAL_SCHEME_RE = re.compile(r"^([A-Za-z0-9_.-]{2,}):[\\/](.*)$")


class SecurityError(PermissionError):
    """Raised when a path, auth token, or operation violates security policy."""


class ServicePausedError(SecurityError):
    """Raised when the host is paused and rejecting external MCP calls."""


class ReadOnlyError(SecurityError):
    """Raised when a mutating tool is invoked while read-only mode is enabled."""


@dataclass(frozen=True)
class ResolvedPath:
    alias: str
    root_real: Path
    path_real: Path
    virtual_path: str


def _resolve_nonexistent_safe(candidate: Path) -> Path:
    """Resolve symlinks on the deepest existing ancestor without following nonexistent tails.

    Any '..' segments are collapsed syntactically before and after realpath checks,
    and symlinks in existing parents are expanded via os.path.realpath so symlink
    escapes are always caught.
    """
    # Expand user / convert to absolute normalized path first (without skipping realpath).
    # Walk upwards until we find an existing path, resolve it with realpath, then re-append tail.
    normalized = Path(os.path.abspath(str(candidate)))
    tail: list[str] = []
    cur = normalized
    while not cur.exists():
        parent = cur.parent
        if parent == cur:
            break
        tail.append(cur.name)
        cur = parent

    base_real = Path(os.path.realpath(str(cur)))
    for part in reversed(tail):
        if part in ("", "."):
            continue
        if part == "..":
            base_real = base_real.parent
        else:
            base_real = base_real / part
    return Path(os.path.abspath(str(base_real)))


def _is_within_root(target_real: Path, root_real: Path) -> bool:
    """Return True iff target_real is equal to or strictly inside root_real."""
    norm_target = os.path.normcase(str(target_real))
    norm_root = os.path.normcase(str(root_real))
    try:
        return os.path.commonpath([norm_root, norm_target]) == norm_root
    except ValueError:
        # Different drives on Windows (e.g. C: vs E:)
        return False


class PathSandbox:
    """Strict whitelist path resolver supporting virtual root aliases (@alias/...)."""

    def __init__(self, allowed_roots: Mapping[str, str]) -> None:
        self._roots: dict[str, Path] = {}
        for alias, raw_root in allowed_roots.items():
            clean_alias = alias.strip()
            if not clean_alias:
                continue
            expanded = expand_env_path(raw_root.strip())
            if not expanded:
                continue
            real_root = _resolve_nonexistent_safe(Path(expanded))
            self._roots[clean_alias] = real_root

    @property
    def roots(self) -> dict[str, Path]:
        return dict(self._roots)

    def list_virtual_roots(self) -> list[dict[str, str | bool]]:
        return [
            {
                "alias": alias,
                "virtual_path": f"@{alias}",
                "exists": root.exists(),
            }
            for alias, root in sorted(self._roots.items())
        ]

    def resolve(self, raw_path: str, *, must_exist: bool = False) -> ResolvedPath:
        if not self._roots:
            raise SecurityError(
                "No allowed_roots configured. Add at least one directory in Settings/config.toml."
            )

        text = (raw_path or "").strip()
        if not text:
            raise SecurityError(
                "Empty path. Use '@<alias>/...' (available roots: "
                + ", ".join(f"@{a}" for a in sorted(self._roots))
                + ")."
            )

        # Check @alias or @alias/subpath
        at_match = _VIRTUAL_AT_RE.match(text)
        if at_match:
            alias = at_match.group(1)
            rel = (at_match.group(2) or "").lstrip("/\\")
            if alias not in self._roots:
                raise SecurityError(
                    f"Unknown virtual root '@{alias}'. Available: "
                    + ", ".join(f"@{a}" for a in sorted(self._roots))
                )
            root_real = self._roots[alias]
            candidate = root_real / rel if rel else root_real
            return self._validate_and_wrap(alias, root_real, candidate, must_exist=must_exist)

        # Check alias:/subpath (ignore single-letter Windows drive like C:/...)
        scheme_match = _VIRTUAL_SCHEME_RE.match(text)
        if scheme_match and scheme_match.group(1) in self._roots:
            alias = scheme_match.group(1)
            rel = scheme_match.group(2).lstrip("/\\")
            root_real = self._roots[alias]
            candidate = root_real / rel if rel else root_real
            return self._validate_and_wrap(alias, root_real, candidate, must_exist=must_exist)

        # Otherwise require an absolute path inside one of the allowed roots
        expanded = expand_env_path(text)
        cand_path = Path(expanded)
        if not cand_path.is_absolute():
            raise SecurityError(
                f"Relative path '{raw_path}' is not allowed without a virtual root prefix. "
                "Use '@<alias>/path' (available: "
                + ", ".join(f"@{a}" for a in sorted(self._roots))
                + ")."
            )

        real_target = _resolve_nonexistent_safe(cand_path)
        # Match against the most specific (longest) allowed root
        matched: tuple[str, Path] | None = None
        for alias, root_real in sorted(
            self._roots.items(), key=lambda kv: len(str(kv[1])), reverse=True
        ):
            if _is_within_root(real_target, root_real):
                matched = (alias, root_real)
                break

        if matched is None:
            raise SecurityError(
                f"Access denied: path '{raw_path}' escapes configured allowed_roots."
            )

        alias, root_real = matched
        if must_exist and not real_target.exists():
            raise FileNotFoundError(f"Path not found: {self.to_virtual_path(alias, root_real, real_target)}")
        return ResolvedPath(
            alias=alias,
            root_real=root_real,
            path_real=real_target,
            virtual_path=self.to_virtual_path(alias, root_real, real_target),
        )

    def _validate_and_wrap(
        self, alias: str, root_real: Path, candidate: Path, *, must_exist: bool
    ) -> ResolvedPath:
        real_target = _resolve_nonexistent_safe(candidate)
        if not _is_within_root(real_target, root_real):
            raise SecurityError(
                f"Path traversal blocked: '{candidate}' escapes root '@{alias}'."
            )
        if must_exist and not real_target.exists():
            raise FileNotFoundError(f"Path not found: {self.to_virtual_path(alias, root_real, real_target)}")
        return ResolvedPath(
            alias=alias,
            root_real=root_real,
            path_real=real_target,
            virtual_path=self.to_virtual_path(alias, root_real, real_target),
        )

    @staticmethod
    def to_virtual_path(alias: str, root_real: Path, target_real: Path) -> str:
        rel = os.path.relpath(str(target_real), str(root_real))
        if rel in (".", ""):
            return f"@{alias}"
        rel_posix = rel.replace("\\", "/")
        return f"@{alias}/{rel_posix}"


# Tools that mutate files, execute processes, or mutate Unity/Blender state
MUTATING_TOOLS: frozenset[str] = frozenset(
    {
        "fs_write_file",
        "fs_edit_file",
        "fs_delete",
        "fs_copy",
        "blender_run_script",
        "python_run_script",
        "python_eval",
        "unity_refresh",
        "unity_run_menu",
        "unity_run_pipeline",
        "job_cancel",
        "blender_live_execute",
        "blender_live_export",
        "blender_live_call",
    }
)


def is_tool_mutating(tool_name: str, arguments: Mapping[str, object] | None = None) -> bool:
    if tool_name in MUTATING_TOOLS:
        return True
    if tool_name == "unity_scene" and arguments:
        return str(arguments.get("action", "")).lower() == "save"
    return False


class AccessGuard:
    """Validates Bearer tokens and enforces pause/read-only/eval policies."""

    def __init__(self, get_config: callable) -> None:
        self._get_config = get_config

    def verify_bearer_header(self, auth_header: str | None) -> bool:
        cfg: AppConfig = self._get_config()
        expected = cfg.server.bearer_token
        if not expected:
            return False
        if not auth_header:
            return False
        parts = auth_header.split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer":
            return False
        supplied = parts[1].strip()
        return hmac.compare_digest(supplied.encode("utf-8"), expected.encode("utf-8"))

    def check_tool_allowed(
        self, tool_name: str, arguments: Mapping[str, object] | None = None
    ) -> None:
        cfg: AppConfig = self._get_config()
        if cfg.server.paused:
            raise ServicePausedError(
                "Host is currently PAUSED by the local operator. Resume from Dear ImGui to accept calls."
            )
        if cfg.server.read_only and is_tool_mutating(tool_name, arguments):
            raise ReadOnlyError(
                f"Tool '{tool_name}' is blocked because host is in READ-ONLY mode."
            )
        if tool_name == "python_eval" and not cfg.compute.enable_python_eval:
            raise SecurityError(
                "Tool 'python_eval' is disabled in configuration/Settings."
            )

    def make_sandbox(self) -> PathSandbox:
        cfg: AppConfig = self._get_config()
        return PathSandbox(cfg.security.allowed_roots)

    @staticmethod
    def new_bearer_token() -> str:
        return generate_token()
