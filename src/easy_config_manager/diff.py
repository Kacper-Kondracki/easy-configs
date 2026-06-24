from __future__ import annotations

import difflib
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

from easy_config_manager.io_safety import classify_bytes, human_size
from easy_config_manager.model import FileKind, InstallResult, ScanResult

DEFAULT_MAX_DIFF_BYTES = 256 * 1024
DEFAULT_MAX_DIFF_LINES = 800


@dataclass(frozen=True)
class DiffOptions:
    use_delta: bool = False
    max_diff_bytes: int = DEFAULT_MAX_DIFF_BYTES
    max_diff_lines: int = DEFAULT_MAX_DIFF_LINES


def line_count_change(old: bytes | None, new: bytes | None) -> str:
    old_count = count_lines(old)
    new_count = count_lines(new)
    if old_count is None or new_count is None:
        return "binary content changed"
    delta = new_count - old_count
    sign = "+" if delta >= 0 else ""
    return f"{old_count} -> {new_count} lines ({sign}{delta})"


def count_lines(content: bytes | None) -> int | None:
    if content is None or classify_bytes(content) is not FileKind.TEXT:
        return None
    text = content.decode("utf-8", "replace")
    if text == "":
        return 0
    return len(text.splitlines())


def render_scan_diff(repo: Path, result: ScanResult, options: DiffOptions) -> str:
    old = read_optional(repo / result.tracked.repo_path)
    new = result.content
    fromfile = f"repo/{result.tracked.repo_path.as_posix()}"
    tofile = str(result.source_path) if result.source_path is not None else "source"
    return render_bytes_diff(old, new, fromfile=fromfile, tofile=tofile, options=options)


def render_install_diff(repo: Path, result: InstallResult, options: DiffOptions) -> str:
    old = read_optional(result.destination_path)
    new = result.content
    fromfile = str(result.destination_path)
    tofile = f"repo/{result.tracked.repo_path.as_posix()}"
    return render_bytes_diff(old, new, fromfile=fromfile, tofile=tofile, options=options)


def render_bytes_diff(
    old: bytes | None,
    new: bytes | None,
    *,
    fromfile: str,
    tofile: str,
    options: DiffOptions,
) -> str:
    if old is None:
        old = b""
    if new is None:
        new = b""
    if classify_bytes(old) is not FileKind.TEXT or classify_bytes(new) is not FileKind.TEXT:
        return f"Binary change: {human_size(len(old))} -> {human_size(len(new))}\n"
    if len(old) + len(new) > options.max_diff_bytes:
        return f"Text change: {line_count_change(old, new)}; diff omitted by size limit.\n"

    old_lines = old.decode("utf-8", "replace").splitlines(keepends=True)
    new_lines = new.decode("utf-8", "replace").splitlines(keepends=True)
    if len(old_lines) + len(new_lines) > options.max_diff_lines:
        return f"Text change: {line_count_change(old, new)}; diff omitted by line limit.\n"

    diff_text = "".join(
        difflib.unified_diff(old_lines, new_lines, fromfile=fromfile, tofile=tofile)
    )
    if not diff_text:
        return ""
    if options.use_delta:
        rendered = render_with_delta(diff_text)
        if rendered is not None:
            return rendered
    return diff_text


def render_with_delta(diff_text: str) -> str | None:
    if shutil.which("delta") is None:
        return None
    try:
        result = subprocess.run(
            ["delta"],
            input=diff_text.encode("utf-8"),
            capture_output=True,
            check=False,
        )
    except OSError:
        return None
    if result.returncode != 0 or not result.stdout:
        return None
    return result.stdout.decode("utf-8", "replace")


def read_optional(path: Path) -> bytes | None:
    try:
        return path.read_bytes()
    except OSError:
        return None
