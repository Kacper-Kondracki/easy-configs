from __future__ import annotations

import stat
from collections.abc import Iterable
from pathlib import Path
from typing import Literal

from easy_config_manager.manifest import format_toml_string
from easy_config_manager.model import TrackedFile
from easy_config_manager.paths import mapped_system_path
from easy_config_manager.schemas import schema_comment

PermissionSource = Literal["repo", "live"]


def generate_permissions_text(
    repo: Path,
    tracked_files: Iterable[TrackedFile],
    *,
    source: PermissionSource,
    home: Path,
    system_root: Path,
) -> str:
    lines = [
        schema_comment("managed-permissions"),
        "# Generated permission observations. Explicit mode in managed-files.toml wins.",
        "version = 1",
        f"source = {format_toml_string(source)}",
        "",
    ]
    for tracked in sorted(tracked_files, key=lambda item: item.managed_path.as_posix()):
        mode = mode_for_permission(repo, tracked, source=source, home=home, system_root=system_root)
        if mode is None:
            continue
        lines.append("[[files]]")
        lines.append(f"path = {format_toml_string(tracked.managed_path.as_posix())}")
        lines.append(f"mode = {format_toml_string(f'{mode:04o}')}")
        lines.append("")
    return "\n".join(lines)


def mode_for_permission(
    repo: Path,
    tracked: TrackedFile,
    *,
    source: PermissionSource,
    home: Path,
    system_root: Path,
) -> int | None:
    path = repo / tracked.repo_path
    if source == "live":
        path = mapped_system_path(tracked.managed_path, home, system_root)
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None


def cast_permission_source(value: str) -> PermissionSource:
    if value in {"repo", "live"}:
        return value  # type: ignore[return-value]
    raise ValueError("permission source must be repo or live")
