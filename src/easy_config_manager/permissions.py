from __future__ import annotations

import stat
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass, replace
from pathlib import Path
from typing import Any, Literal, cast

from easy_config_manager.manifest import format_toml_string
from easy_config_manager.model import (
    DEFAULT_PERMISSIONS_PATH,
    TrackedDirectory,
    TrackedFile,
)
from easy_config_manager.paths import mapped_system_path
from easy_config_manager.schemas import schema_comment

PermissionSource = Literal["repo", "live"]
PermissionMode = Literal["locked", "preserve-live"]


@dataclass(frozen=True)
class PermissionLock:
    file_modes: dict[Path, int]
    directory_modes: dict[Path, int]

    @classmethod
    def empty(cls) -> PermissionLock:
        return cls(file_modes={}, directory_modes={})


def generate_permissions_text(
    repo: Path,
    tracked_files: Iterable[TrackedFile],
    tracked_directories: Iterable[TrackedDirectory],
    *,
    source: PermissionSource,
    home: Path,
    system_root: Path,
) -> str:
    lines = [
        schema_comment("managed-permissions"),
        "# Generated permission lock. Explicit mode in managed-files.toml wins.",
        "version = 1",
        f"source = {format_toml_string(source)}",
        "",
    ]
    file_entries = permission_entries(
        repo,
        tracked_files,
        source=source,
        home=home,
        system_root=system_root,
    )
    directory_entries = permission_entries(
        repo,
        tracked_directories,
        source=source,
        home=home,
        system_root=system_root,
    )
    append_permission_scope(lines, "root", file_entries, directory_entries)
    append_permission_scope(lines, "user", file_entries, directory_entries)
    return "\n".join(lines)


def permission_entries(
    repo: Path,
    tracked_items: Iterable[TrackedFile | TrackedDirectory],
    *,
    source: PermissionSource,
    home: Path,
    system_root: Path,
) -> list[tuple[Path, int]]:
    entries: list[tuple[Path, int]] = []
    for tracked in tracked_items:
        mode = mode_for_permission(repo, tracked, source=source, home=home, system_root=system_root)
        if mode is not None:
            entries.append((tracked.managed_path, mode))
    return sorted(entries, key=lambda item: item[0].as_posix())


def append_permission_scope(
    lines: list[str],
    scope: Literal["root", "user"],
    file_entries: list[tuple[Path, int]],
    directory_entries: list[tuple[Path, int]],
) -> None:
    scoped_files = scoped_permission_entries(scope, file_entries)
    scoped_directories = scoped_permission_entries(scope, directory_entries)
    if not scoped_files and not scoped_directories:
        return
    lines.append(f"[{scope}]")
    if scoped_files:
        append_permission_array(lines, "files", scoped_files)
    if scoped_directories:
        append_permission_array(lines, "directories", scoped_directories)
    lines.append("")


def scoped_permission_entries(
    scope: Literal["root", "user"],
    entries: list[tuple[Path, int]],
) -> list[tuple[str, int]]:
    scoped: list[tuple[str, int]] = []
    for managed_path, mode in entries:
        if managed_path.parts and managed_path.parts[0] == "user":
            if scope == "user":
                scoped.append((Path(*managed_path.parts[1:]).as_posix(), mode))
            continue
        if scope == "root":
            scoped.append((managed_path.as_posix(), mode))
    return scoped


def append_permission_array(
    lines: list[str],
    name: str,
    entries: list[tuple[str, int]],
) -> None:
    lines.append(f"{name} = [")
    for path, mode in entries:
        lines.append(
            "  { "
            f"path = {format_toml_string(path)}, "
            f"mode = {format_toml_string(f'{mode:04o}')} "
            "},"
        )
    lines.append("]")


def mode_for_permission(
    repo: Path,
    tracked: TrackedFile | TrackedDirectory,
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


def load_permission_lock(
    repo: Path,
    permissions_path: Path = DEFAULT_PERMISSIONS_PATH,
) -> PermissionLock:
    path = repo / permissions_path
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return PermissionLock.empty()
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"could not parse {permissions_path}: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"could not read {permissions_path}: {exc}") from exc

    if data.get("version") != 1:
        raise ValueError(f"{permissions_path} version must be 1")

    file_modes: dict[Path, int] = {}
    directory_modes: dict[Path, int] = {}
    for scope in ("root", "user"):
        raw_scope = data.get(scope, {})
        if not isinstance(raw_scope, dict):
            raise ValueError(f"{permissions_path} [{scope}] must be a table")
        read_permission_entries(
            cast(dict[str, Any], raw_scope),
            permissions_path,
            scope=scope,
            key="files",
            destination=file_modes,
        )
        read_permission_entries(
            cast(dict[str, Any], raw_scope),
            permissions_path,
            scope=scope,
            key="directories",
            destination=directory_modes,
        )
    return PermissionLock(file_modes=file_modes, directory_modes=directory_modes)


def read_permission_entries(
    data: dict[str, Any],
    permissions_path: Path,
    *,
    scope: Literal["root", "user"],
    key: Literal["files", "directories"],
    destination: dict[Path, int],
) -> None:
    raw_entries = data.get(key, [])
    if not isinstance(raw_entries, list):
        raise ValueError(f"{permissions_path} {scope}.{key} must be an array")
    for index, item in enumerate(cast(list[object], raw_entries), start=1):
        if not isinstance(item, dict):
            raise ValueError(f"{permissions_path} {scope}.{key} entry #{index} must be a table")
        typed_item = cast(dict[str, object], item)
        raw_path = typed_item.get("path")
        if not isinstance(raw_path, str):
            raise ValueError(f"{permissions_path} {scope}.{key} entry #{index} needs string path")
        managed_path = scoped_permission_path(raw_path, scope, permissions_path, key, index)
        raw_mode = typed_item.get("mode")
        if not isinstance(raw_mode, str):
            raise ValueError(f"{permissions_path} {scope}.{key} entry #{index} needs string mode")
        try:
            mode = int(raw_mode, 8)
        except ValueError as exc:
            raise ValueError(
                f"{permissions_path} {scope}.{key} entry #{index} mode must be octal"
            ) from exc
        if mode < 0 or mode > 0o777:
            raise ValueError(
                f"{permissions_path} {scope}.{key} entry #{index} mode must fit 0000..0777"
            )
        destination[managed_path] = mode


def scoped_permission_path(
    raw_path: str,
    scope: Literal["root", "user"],
    permissions_path: Path,
    key: str,
    index: int,
) -> Path:
    path = Path(raw_path)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(f"{permissions_path} {scope}.{key} entry #{index} has unsafe path")
    if scope == "user":
        if path.parts and path.parts[0] == "user":
            raise ValueError(
                f"{permissions_path} {scope}.{key} entry #{index} must not start with user/"
            )
        return Path("user") / path
    if not path.parts or path.parts[0] not in {"etc", "usr"}:
        raise ValueError(
            f"{permissions_path} {scope}.{key} entry #{index} must start with etc/ or usr/"
        )
    return path


def apply_permission_lock(
    files: list[TrackedFile],
    directories: list[TrackedDirectory],
    lock: PermissionLock,
) -> tuple[list[TrackedFile], list[TrackedDirectory]]:
    locked_files = [
        replace(file, install_mode=lock.file_modes[file.managed_path])
        if not file.install_mode_explicit and file.managed_path in lock.file_modes
        else file
        for file in files
    ]
    locked_directories = [
        replace(directory, install_mode=lock.directory_modes[directory.managed_path])
        if not directory.install_mode_explicit and directory.managed_path in lock.directory_modes
        else directory
        for directory in directories
    ]
    return locked_files, locked_directories


def cast_permission_source(value: str) -> PermissionSource:
    if value in {"repo", "live"}:
        return value  # type: ignore[return-value]
    raise ValueError("permission source must be repo or live")


def cast_permission_mode(value: str) -> PermissionMode:
    if value in {"locked", "preserve-live"}:
        return value  # type: ignore[return-value]
    raise ValueError("permission mode must be locked or preserve-live")
