from __future__ import annotations

import argparse
import hashlib
import stat
from pathlib import Path

from easy_config_manager.model import FileKind, Status


def classify_bytes(content: bytes) -> FileKind:
    if b"\0" in content:
        return FileKind.BINARY
    try:
        content.decode("utf-8")
    except UnicodeDecodeError:
        return FileKind.BINARY
    return FileKind.TEXT


def read_regular_file(path: Path) -> tuple[bytes | None, Status | None, str]:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None, Status.MISSING_SOURCE, "source path does not exist"
    except PermissionError as exc:
        return None, Status.UNREADABLE_SOURCE, str(exc)
    except OSError as exc:
        return None, Status.UNREADABLE_SOURCE, str(exc)

    if stat.S_ISLNK(metadata.st_mode):
        return None, Status.UNSUPPORTED_SOURCE_TYPE, "source path is a symlink"
    if not stat.S_ISREG(metadata.st_mode):
        return None, Status.UNSUPPORTED_SOURCE_TYPE, "source path is not a regular file"

    try:
        return path.read_bytes(), None, ""
    except PermissionError as exc:
        return None, Status.UNREADABLE_SOURCE, str(exc)
    except OSError as exc:
        return None, Status.UNREADABLE_SOURCE, str(exc)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def human_size(size: int) -> str:
    units = ("B", "KiB", "MiB", "GiB")
    value = float(size)
    for unit in units:
        if value < 1024 or unit == units[-1]:
            if unit == "B":
                return f"{size} {unit}"
            return f"{value:.1f} {unit}"
        value /= 1024
    return f"{size} B"


def parse_size(value: str) -> int:
    normalized = value.strip().lower()
    multipliers = {
        "b": 1,
        "k": 1000,
        "kb": 1000,
        "ki": 1024,
        "kib": 1024,
        "m": 1000 * 1000,
        "mb": 1000 * 1000,
        "mi": 1024 * 1024,
        "mib": 1024 * 1024,
        "g": 1000 * 1000 * 1000,
        "gb": 1000 * 1000 * 1000,
        "gi": 1024 * 1024 * 1024,
        "gib": 1024 * 1024 * 1024,
    }

    digits = ""
    suffix = ""
    for char in normalized:
        if char.isdigit():
            if suffix:
                raise argparse.ArgumentTypeError(f"invalid size: {value}")
            digits += char
        elif char in {" ", "_"}:
            continue
        else:
            suffix += char

    if not digits:
        raise argparse.ArgumentTypeError(f"invalid size: {value}")

    multiplier = multipliers.get(suffix or "b")
    if multiplier is None:
        raise argparse.ArgumentTypeError(f"invalid size suffix: {value}")

    parsed = int(digits) * multiplier
    if parsed < 0:
        raise argparse.ArgumentTypeError("size must not be negative")
    return parsed
