from __future__ import annotations

import subprocess
from collections.abc import Sequence
from pathlib import Path


class GitError(RuntimeError):
    pass


def git_bytes(repo: Path, args: Sequence[str]) -> bytes:
    command = ["git", *args]
    try:
        result = subprocess.run(
            command,
            cwd=repo,
            capture_output=True,
            check=False,
        )
    except OSError as exc:
        raise GitError(f"failed to run {' '.join(command)}: {exc}") from exc

    if result.returncode != 0:
        stderr = result.stderr.decode("utf-8", "replace").strip()
        raise GitError(f"{' '.join(command)} failed: {stderr or result.returncode}")
    return result.stdout


def find_repo_root(start: Path) -> Path:
    output = git_bytes(start, ["rev-parse", "--show-toplevel"])
    return Path(output.decode("utf-8", "replace").strip())


def dirty_tracked_paths(repo: Path) -> set[Path]:
    raw = git_bytes(repo, ["status", "--porcelain=v1", "-z"])
    dirty: set[Path] = set()
    entries = raw.split(b"\0")
    index = 0

    while index < len(entries):
        entry = entries[index]
        index += 1
        if not entry or len(entry) < 4:
            continue

        status_code = entry[:2].decode("ascii", "replace")
        path_bytes = entry[3:]
        dirty.add(Path(path_bytes.decode("utf-8", "surrogateescape")))

        if ("R" in status_code or "C" in status_code) and index < len(entries) and entries[index]:
            dirty.add(Path(entries[index].decode("utf-8", "surrogateescape")))
            index += 1

    return dirty


def is_worktree_dirty(repo: Path) -> bool:
    raw = git_bytes(repo, ["status", "--porcelain=v1", "-z"])
    return bool(raw)
