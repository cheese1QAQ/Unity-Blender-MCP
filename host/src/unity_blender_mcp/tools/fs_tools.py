"""Module A: Whitelisted sandbox filesystem tools (7 tools)."""

from __future__ import annotations

import fnmatch
import os
import re
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from ..security import PathSandbox, SecurityError

_SKIP_DIRS = {".git", "Library", "Obj", "Build", "node_modules", "__pycache__", ".venv"}


def _iso_mtime(stat_res: os.stat_result) -> str:
    return datetime.fromtimestamp(stat_res.st_mtime, tz=timezone.utc).isoformat()


def fs_list(
    sandbox: PathSandbox,
    path: str = "@",
    recursive: bool = False,
    glob: str = "*",
    max_entries: int = 200,
) -> dict[str, Any]:
    """List directory contents or virtual roots within configured allowed_roots."""
    max_entries = max(1, min(int(max_entries), 2000))
    if path.strip() in ("", "@", "/"):
        return {
            "path": "@",
            "roots": sandbox.list_virtual_roots(),
        }

    resolved = sandbox.resolve(path, must_exist=True)
    target = resolved.path_real
    if not target.is_dir():
        raise NotADirectoryError(f"Not a directory: {resolved.virtual_path}")

    entries: list[dict[str, Any]] = []
    truncated = False

    def _add_entry(p: Path) -> bool:
        nonlocal truncated
        if len(entries) >= max_entries:
            truncated = True
            return False
        name = p.name
        if glob and glob != "*" and not fnmatch.fnmatch(name, glob):
            return True
        try:
            st = p.stat()
        except OSError:
            return True
        entries.append(
            {
                "name": name,
                "path": sandbox.to_virtual_path(resolved.alias, resolved.root_real, p),
                "is_dir": p.is_dir(),
                "size_bytes": 0 if p.is_dir() else st.st_size,
                "mtime": _iso_mtime(st),
            }
        )
        return True

    if not recursive:
        for child in sorted(target.iterdir(), key=lambda p: (not p.is_dir(), p.name.lower())):
            if not _add_entry(child):
                break
    else:
        for root_str, dirnames, filenames in os.walk(target):
            dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
            root_path = Path(root_str)
            for d in dirnames:
                if not _add_entry(root_path / d):
                    break
            if truncated:
                break
            for f in sorted(filenames):
                if not _add_entry(root_path / f):
                    break
            if truncated:
                break

    return {
        "path": resolved.virtual_path,
        "count": len(entries),
        "truncated": truncated,
        "entries": entries,
    }


def fs_read_text(
    sandbox: PathSandbox,
    path: str,
    start_line: int = 1,
    end_line: int = 400,
) -> dict[str, Any]:
    """Read paginated lines from a UTF-8 text file inside allowed_roots."""
    resolved = sandbox.resolve(path, must_exist=True)
    target = resolved.path_real
    if not target.is_file():
        raise IsADirectoryError(f"Not a file: {resolved.virtual_path}")

    start_line = max(1, int(start_line))
    end_line = max(start_line, int(end_line))
    if end_line - start_line > 2000:
        end_line = start_line + 2000

    lines = target.read_text(encoding="utf-8", errors="replace").splitlines()
    total = len(lines)
    slice_lines = lines[start_line - 1 : end_line]
    actual_end = min(end_line, total)
    return {
        "path": resolved.virtual_path,
        "total_lines": total,
        "start_line": start_line,
        "end_line": actual_end,
        "truncated": actual_end < total,
        "content": "\n".join(slice_lines),
    }


def fs_write_file(
    sandbox: PathSandbox,
    path: str,
    content: str,
    overwrite: bool = False,
) -> dict[str, Any]:
    """Create or overwrite a text file inside allowed_roots."""
    resolved = sandbox.resolve(path, must_exist=False)
    target = resolved.path_real
    existed = target.exists()
    if existed and not overwrite:
        raise FileExistsError(
            f"File already exists and overwrite=False: {resolved.virtual_path}"
        )
    if existed and target.is_dir():
        raise IsADirectoryError(f"Target is a directory: {resolved.virtual_path}")

    target.parent.mkdir(parents=True, exist_ok=True)
    data = content.encode("utf-8")
    tmp = target.with_name(f".{target.name}.ubmcp.tmp")
    tmp.write_bytes(data)
    os.replace(tmp, target)
    return {
        "path": resolved.virtual_path,
        "bytes_written": len(data),
        "created": not existed,
    }


def fs_edit_file(
    sandbox: PathSandbox,
    path: str,
    target: str,
    replacement: str,
    replace_all: bool = False,
) -> dict[str, Any]:
    """Perform exact substring replacement in an existing text file."""
    if not target:
        raise ValueError("target string must not be empty")
    resolved = sandbox.resolve(path, must_exist=True)
    file_path = resolved.path_real
    if not file_path.is_file():
        raise IsADirectoryError(f"Not a file: {resolved.virtual_path}")

    original = file_path.read_text(encoding="utf-8")
    occurrences = original.count(target)
    if occurrences == 0:
        raise ValueError(f"Target text not found in {resolved.virtual_path}")
    if occurrences > 1 and not replace_all:
        raise ValueError(
            f"Target text matched {occurrences} times in {resolved.virtual_path}. "
            "Provide more surrounding context or pass replace_all=True."
        )

    if replace_all:
        updated = original.replace(target, replacement)
        count = occurrences
    else:
        updated = original.replace(target, replacement, 1)
        count = 1

    tmp = file_path.with_name(f".{file_path.name}.ubmcp.tmp")
    tmp.write_text(updated, encoding="utf-8")
    os.replace(tmp, file_path)
    return {
        "path": resolved.virtual_path,
        "replacements": count,
        "bytes_written": len(updated.encode("utf-8")),
    }


def fs_delete(
    sandbox: PathSandbox,
    path: str,
    include_unity_meta: bool = True,
) -> dict[str, Any]:
    """Delete a file or directory and optionally clean up its sibling Unity .meta file."""
    resolved = sandbox.resolve(path, must_exist=True)
    target = resolved.path_real
    if target == resolved.root_real:
        raise SecurityError(f"Refusing to delete allowed root directory: {resolved.virtual_path}")

    deleted: list[str] = []
    if target.is_dir():
        shutil.rmtree(target)
    else:
        target.unlink()
    deleted.append(resolved.virtual_path)

    if include_unity_meta and not target.name.endswith(".meta"):
        meta_candidate = target.with_name(target.name + ".meta")
        try:
            meta_resolved = sandbox.resolve(str(meta_candidate), must_exist=False)
            if meta_resolved.path_real.is_file():
                meta_resolved.path_real.unlink()
                deleted.append(meta_resolved.virtual_path)
        except SecurityError:
            pass

    return {
        "deleted": deleted,
        "count": len(deleted),
    }


def fs_copy(
    sandbox: PathSandbox,
    src: str,
    dst: str,
    overwrite: bool = True,
) -> dict[str, Any]:
    """Copy a file or directory across whitelisted roots."""
    src_res = sandbox.resolve(src, must_exist=True)
    dst_res = sandbox.resolve(dst, must_exist=False)

    src_p = src_res.path_real
    dst_p = dst_res.path_real

    if dst_p.exists() and not overwrite:
        raise FileExistsError(f"Destination exists and overwrite=False: {dst_res.virtual_path}")

    dst_p.parent.mkdir(parents=True, exist_ok=True)
    if src_p.is_dir():
        shutil.copytree(src_p, dst_p, dirs_exist_ok=overwrite)
        kind = "dir"
    else:
        shutil.copy2(src_p, dst_p)
        kind = "file"

    return {
        "src": src_res.virtual_path,
        "dst": dst_res.virtual_path,
        "kind": kind,
    }


def fs_search(
    sandbox: PathSandbox,
    pattern: str,
    dir: str,
    glob: str = "*",
    max_matches: int = 100,
) -> dict[str, Any]:
    """Search files using regex pattern (uses ripgrep when available, else pure Python)."""
    max_matches = max(1, min(int(max_matches), 1000))
    resolved = sandbox.resolve(dir, must_exist=True)
    root = resolved.path_real
    if not root.is_dir():
        raise NotADirectoryError(f"Not a directory: {resolved.virtual_path}")

    # Try ripgrep first for speed
    rg_bin = shutil.which("rg")
    if rg_bin:
        cmd = [
            rg_bin,
            "--line-number",
            "--no-heading",
            "--color",
            "never",
            "--max-count",
            str(max_matches),
        ]
        if glob and glob != "*":
            cmd.extend(["--glob", glob])
        cmd.extend(["-e", pattern, str(root)])
        try:
            proc = subprocess.run(
                cmd,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=20,
                check=False,
            )
            if proc.returncode in (0, 1):
                matches: list[dict[str, Any]] = []
                truncated = False
                for raw_line in proc.stdout.splitlines():
                    parts = raw_line.split(":", 2)
                    if len(parts) < 3:
                        continue
                    file_str, line_no, text = parts
                    if len(matches) >= max_matches:
                        truncated = True
                        break
                    file_path = Path(file_str)
                    vpath = sandbox.to_virtual_path(
                        resolved.alias, resolved.root_real, file_path
                    )
                    matches.append(
                        {
                            "path": vpath,
                            "line": int(line_no) if line_no.isdigit() else 0,
                            "text": text[:300],
                        }
                    )
                return {
                    "dir": resolved.virtual_path,
                    "pattern": pattern,
                    "engine": "rg",
                    "count": len(matches),
                    "truncated": truncated,
                    "matches": matches,
                }
        except (OSError, subprocess.SubprocessError):
            pass

    # Pure-Python fallback
    regex = re.compile(pattern)
    matches = []
    truncated = False
    for cur_root, dirnames, filenames in os.walk(root):
        dirnames[:] = sorted(d for d in dirnames if d not in _SKIP_DIRS)
        cur_path = Path(cur_root)
        for fname in sorted(filenames):
            if glob and glob != "*" and not fnmatch.fnmatch(fname, glob):
                continue
            fpath = cur_path / fname
            try:
                if fpath.stat().st_size > 4 * 1024 * 1024:
                    continue
                raw = fpath.read_bytes()
                if b"\x00" in raw[:4096]:
                    continue
                text_content = raw.decode("utf-8", errors="replace")
            except OSError:
                continue

            vpath = sandbox.to_virtual_path(resolved.alias, resolved.root_real, fpath)
            for idx, line in enumerate(text_content.splitlines(), start=1):
                if regex.search(line):
                    matches.append({"path": vpath, "line": idx, "text": line[:300]})
                    if len(matches) >= max_matches:
                        truncated = True
                        break
            if truncated:
                break
        if truncated:
            break

    return {
        "dir": resolved.virtual_path,
        "pattern": pattern,
        "engine": "python",
        "count": len(matches),
        "truncated": truncated,
        "matches": matches,
    }
