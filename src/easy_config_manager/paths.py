from __future__ import annotations

from pathlib import Path


def mapped_system_path(managed_path: Path, home: Path, system_root: Path) -> Path:
    if managed_path.is_absolute() or ".." in managed_path.parts:
        raise ValueError(f"unsafe managed path: {managed_path}")
    if not managed_path.parts:
        raise ValueError("managed path must not be empty")

    top = managed_path.parts[0]
    if top == "user":
        if len(managed_path.parts) == 1:
            raise ValueError("user managed path must include a child path")
        return home.joinpath(*managed_path.parts[1:])
    if top in {"etc", "usr"}:
        return system_root / managed_path
    raise ValueError(f"unsupported managed path root: {top}")
