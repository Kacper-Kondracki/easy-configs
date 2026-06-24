from __future__ import annotations

import os
import stat
import tempfile
from collections import Counter
from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from easy_config_manager.compare import contents_equal
from easy_config_manager.diff import line_count_change
from easy_config_manager.io_safety import classify_bytes, human_size, read_regular_file
from easy_config_manager.model import (
    CompareStrategy,
    DirectoryInstallResult,
    FileKind,
    InstallResult,
    InstallStatus,
    Limits,
    SourceSnapshot,
    TrackedDirectory,
    TrackedFile,
)
from easy_config_manager.output import Output
from easy_config_manager.paths import mapped_system_path


def plan_install(
    repo: Path,
    tracked_files: Sequence[TrackedFile],
    *,
    home: Path,
    system_root: Path,
    limits: Limits,
    overwrite: bool,
    create_parents: bool,
    compare_strategy: CompareStrategy = CompareStrategy.CONTENT,
    permission_mode: Literal["locked", "preserve-live"] = "preserve-live",
) -> list[InstallResult]:
    results: list[InstallResult] = []

    for tracked in tracked_files:
        repo_path = repo / tracked.repo_path
        destination = mapped_system_path(tracked.managed_path, home, system_root)
        source = inspect_repo_source(repo_path, tracked.expected_kind, limits)
        if not isinstance(source, SourceSnapshot):
            status, detail, source_size = source
            results.append(
                InstallResult(
                    tracked=tracked,
                    destination_path=destination,
                    status=status,
                    detail=detail,
                    source_size=source_size,
                )
            )
            continue

        parent = destination.parent
        if not parent.exists():
            if not create_parents:
                results.append(
                    InstallResult(
                        tracked=tracked,
                        destination_path=destination,
                        status=InstallStatus.MISSING_PARENT,
                        detail="destination parent does not exist",
                        source_size=source.size,
                        content=source.content,
                    )
                )
                continue

            results.append(
                InstallResult(
                    tracked=tracked,
                    destination_path=destination,
                    status=InstallStatus.WOULD_CREATE,
                    detail="destination parent will be created",
                    source_size=source.size,
                    content=source.content,
                    needs_parent_creation=True,
                )
            )
            continue

        destination_content = read_destination(destination)
        if isinstance(destination_content, InstallResult):
            results.append(
                InstallResult(
                    tracked=tracked,
                    destination_path=destination,
                    status=destination_content.status,
                    detail=destination_content.detail,
                    source_size=source.size,
                    content=source.content,
                )
            )
            continue

        if destination_content is None:
            results.append(
                InstallResult(
                    tracked=tracked,
                    destination_path=destination,
                    status=InstallStatus.WOULD_CREATE,
                    detail=f"create {human_size(source.size)}",
                    source_size=source.size,
                    content=source.content,
                )
            )
            continue

        current_mode = mode_for_path(destination)
        target_mode = install_mode_for_file(tracked)
        if contents_equal(destination_content, source.content, compare_strategy):
            if (
                permission_mode == "locked"
                and current_mode is not None
                and current_mode != target_mode
            ):
                results.append(
                    InstallResult(
                        tracked=tracked,
                        destination_path=destination,
                        status=InstallStatus.WOULD_CHMOD,
                        detail=f"mode {current_mode:04o} -> {target_mode:04o}",
                        source_size=source.size,
                        destination_size=len(destination_content),
                    )
                )
                continue
            results.append(
                InstallResult(
                    tracked=tracked,
                    destination_path=destination,
                    status=InstallStatus.SAME,
                    source_size=source.size,
                    destination_size=len(destination_content),
                )
            )
            continue

        if not overwrite:
            results.append(
                InstallResult(
                    tracked=tracked,
                    destination_path=destination,
                    status=InstallStatus.BLOCKED_EXISTING_CHANGE,
                    detail="destination differs; pass --overwrite to replace it",
                    source_size=source.size,
                    destination_size=len(destination_content),
                    content=source.content,
                )
            )
            continue

        results.append(
            InstallResult(
                tracked=tracked,
                destination_path=destination,
                status=InstallStatus.WOULD_UPDATE,
                detail=install_change_detail(destination_content, source.content),
                source_size=source.size,
                destination_size=len(destination_content),
                content=source.content,
            )
        )

    return results


def apply_install(
    results: Sequence[InstallResult],
    *,
    interactive: bool,
    permission_mode: Literal["locked", "preserve-live"] = "preserve-live",
) -> list[InstallResult]:
    applied: list[InstallResult] = []

    for result in results:
        if not result.is_change:
            continue
        if result.status is InstallStatus.WOULD_CHMOD:
            applied.append(chmod_install_result(result))
            continue
        if result.content is None:
            applied.append(result.with_status(InstallStatus.WRITE_FAILED, "no validated content"))
            continue

        if interactive:
            choice = prompt_install_choice(result)
            if choice == "abort":
                applied.append(result.with_status(InstallStatus.SKIPPED, "aborted interactively"))
                break
            if choice == "no":
                applied.append(result.with_status(InstallStatus.SKIPPED, "declined interactively"))
                continue

        applied.append(write_install_result(result, permission_mode=permission_mode))

    return applied


def inspect_repo_source(
    path: Path,
    expected_kind: FileKind | None,
    limits: Limits,
) -> SourceSnapshot | tuple[InstallStatus, str, int | None]:
    content, error_status, detail = read_regular_file(path)
    if error_status is not None:
        return InstallStatus.UNREADABLE_REPO_SOURCE, detail, None
    if content is None:
        return InstallStatus.UNREADABLE_REPO_SOURCE, "repo read returned no content", None

    size = len(content)
    kind = classify_bytes(content)
    expected_or_actual_kind = expected_kind or kind
    limit = limits.limit_for(expected_or_actual_kind)
    if size > limit:
        return (
            InstallStatus.TOO_LARGE,
            f"{human_size(size)} exceeds {human_size(limit)} {expected_or_actual_kind.value} limit",
            size,
        )

    if expected_kind is not None and kind is not expected_kind:
        return (
            InstallStatus.KIND_MISMATCH,
            f"expected {expected_kind.value}, got {kind.value}",
            size,
        )

    return SourceSnapshot(path=path, size=size, kind=kind, content=content)


def read_destination(path: Path) -> bytes | None | InstallResult:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None
    except PermissionError as exc:
        return InstallResult.placeholder(InstallStatus.UNREADABLE_DESTINATION, str(exc))
    except OSError as exc:
        return InstallResult.placeholder(InstallStatus.UNREADABLE_DESTINATION, str(exc))

    if stat.S_ISLNK(metadata.st_mode):
        return InstallResult.placeholder(
            InstallStatus.UNSAFE_DESTINATION,
            "destination is a symlink",
        )
    if not stat.S_ISREG(metadata.st_mode):
        return InstallResult.placeholder(
            InstallStatus.UNSAFE_DESTINATION,
            "destination is not a regular file",
        )

    try:
        return path.read_bytes()
    except PermissionError as exc:
        return InstallResult.placeholder(InstallStatus.UNREADABLE_DESTINATION, str(exc))
    except OSError as exc:
        return InstallResult.placeholder(InstallStatus.UNREADABLE_DESTINATION, str(exc))


def write_install_result(
    result: InstallResult,
    *,
    permission_mode: Literal["locked", "preserve-live"],
) -> InstallResult:
    temporary: Path | None = None
    destination = result.destination_path

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.tmp-",
            dir=destination.parent,
        )
        temporary = Path(temporary_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(result.content or b"")
        mode = install_mode_for_file(result.tracked)
        if permission_mode == "preserve-live":
            existing_mode = mode_for_path(destination)
            if existing_mode is not None:
                mode = existing_mode
        temporary.chmod(mode)
        temporary.replace(destination)
    except OSError as exc:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        return result.with_status(InstallStatus.WRITE_FAILED, str(exc))

    if result.status is InstallStatus.WOULD_CREATE:
        return result.with_status(
            InstallStatus.CREATED,
            f"copied {human_size(len(result.content or b''))}",
        )
    return result.with_status(
        InstallStatus.UPDATED,
        f"copied {human_size(len(result.content or b''))}",
    )


def chmod_install_result(result: InstallResult) -> InstallResult:
    try:
        result.destination_path.chmod(install_mode_for_file(result.tracked))
    except OSError as exc:
        return result.with_status(InstallStatus.WRITE_FAILED, str(exc))
    return result.with_status(InstallStatus.CHMODDED, "mode updated")


def install_mode_for_file(tracked: TrackedFile) -> int:
    if tracked.install_mode is not None:
        return tracked.install_mode
    if tracked.git_mode == "100755":
        return 0o755
    return 0o644


def mode_for_path(path: Path) -> int | None:
    try:
        return stat.S_IMODE(path.stat().st_mode)
    except OSError:
        return None


def install_change_detail(old: bytes, new: bytes) -> str:
    line_detail = line_count_change(old, new)
    if "binary" not in line_detail:
        return line_detail
    return f"{human_size(len(old))} live -> {human_size(len(new))} repo"


def plan_directory_install(
    tracked_directories: Sequence[TrackedDirectory],
    *,
    home: Path,
    system_root: Path,
    permission_mode: Literal["locked", "preserve-live"] = "preserve-live",
) -> list[DirectoryInstallResult]:
    results: list[DirectoryInstallResult] = []
    for tracked in tracked_directories:
        destination = mapped_system_path(tracked.managed_path, home, system_root)
        try:
            metadata = destination.lstat()
        except FileNotFoundError:
            results.append(
                DirectoryInstallResult(
                    tracked=tracked,
                    destination_path=destination,
                    status=InstallStatus.WOULD_CREATE,
                    detail=f"create directory mode {tracked.install_mode:04o}",
                    target_mode=tracked.install_mode,
                )
            )
            continue
        except OSError as exc:
            results.append(
                DirectoryInstallResult(
                    tracked=tracked,
                    destination_path=destination,
                    status=InstallStatus.UNREADABLE_DESTINATION,
                    detail=str(exc),
                )
            )
            continue

        if stat.S_ISLNK(metadata.st_mode) or not stat.S_ISDIR(metadata.st_mode):
            results.append(
                DirectoryInstallResult(
                    tracked=tracked,
                    destination_path=destination,
                    status=InstallStatus.UNSAFE_DESTINATION,
                    detail="destination is not a directory",
                )
            )
            continue

        current_mode = stat.S_IMODE(metadata.st_mode)
        if permission_mode == "locked" and current_mode != tracked.install_mode:
            results.append(
                DirectoryInstallResult(
                    tracked=tracked,
                    destination_path=destination,
                    status=InstallStatus.WOULD_CHMOD,
                    detail=f"mode {current_mode:04o} -> {tracked.install_mode:04o}",
                    current_mode=current_mode,
                    target_mode=tracked.install_mode,
                )
            )
            continue

        results.append(
            DirectoryInstallResult(
                tracked=tracked,
                destination_path=destination,
                status=InstallStatus.SAME,
                current_mode=current_mode,
                target_mode=tracked.install_mode,
            )
        )
    return results


def apply_directory_install(
    results: Sequence[DirectoryInstallResult],
    *,
    permission_mode: Literal["locked", "preserve-live"] = "preserve-live",
) -> list[DirectoryInstallResult]:
    applied: list[DirectoryInstallResult] = []
    for result in results:
        if not result.is_change:
            continue
        try:
            if result.status is InstallStatus.WOULD_CREATE:
                result.destination_path.mkdir(parents=True, exist_ok=True)
                result.destination_path.chmod(result.tracked.install_mode)
                applied.append(result.with_status(InstallStatus.CREATED, "directory created"))
            elif result.status is InstallStatus.WOULD_CHMOD and permission_mode == "locked":
                result.destination_path.chmod(result.tracked.install_mode)
                applied.append(result.with_status(InstallStatus.CHMODDED, "mode updated"))
        except OSError as exc:
            applied.append(result.with_status(InstallStatus.WRITE_FAILED, str(exc)))
    return applied


def prompt_install_choice(result: InstallResult) -> str:
    prompt = (
        f"Write {result.tracked.managed_path.as_posix()} to {result.destination_path}? "
        "[y/N/a] "
    )
    try:
        answer = input(prompt)
    except EOFError:
        return "no"
    normalized = answer.strip().lower()
    if normalized in {"y", "yes"}:
        return "yes"
    if normalized in {"a", "abort"}:
        return "abort"
    return "no"


def print_install_results(
    results: Sequence[InstallResult],
    *,
    verbose: bool,
    output: Output | None = None,
) -> None:
    output = output or Output()
    visible = [result for result in results if verbose or result.status is not InstallStatus.SAME]
    for result in visible:
        detail = f" ({result.detail})" if result.detail else ""
        print(
            f"{output.status(result.status.value):>28} "
            f"{result.tracked.repo_path.as_posix()} -> {result.destination_path}{detail}"
        )

    counts = Counter(result.status for result in results)
    changed = sum(counts[status] for status in InstallStatus.change_statuses())
    problems = sum(counts[status] for status in InstallStatus.problem_statuses())
    same = counts[InstallStatus.SAME]
    print(
        f"Summary: {len(results)} tracked, {same} same, "
        f"{changed} install change(s), {problems} safety/read problem(s)."
    )


def print_directory_install_results(
    results: Sequence[DirectoryInstallResult],
    *,
    verbose: bool,
    output: Output | None = None,
) -> None:
    output = output or Output()
    visible = [result for result in results if verbose or result.status is not InstallStatus.SAME]
    for result in visible:
        detail = f" ({result.detail})" if result.detail else ""
        print(
            f"{output.status(result.status.value):>28} "
            f"{result.tracked.managed_path.as_posix()}/ -> {result.destination_path}{detail}"
        )

    counts = Counter(result.status for result in results)
    changed = sum(counts[status] for status in InstallStatus.change_statuses())
    problems = sum(counts[status] for status in InstallStatus.problem_statuses())
    same = counts[InstallStatus.SAME]
    if results:
        print(
            f"Directory summary: {len(results)} tracked, {same} same, "
            f"{changed} permission change(s), {problems} problem(s)."
        )
