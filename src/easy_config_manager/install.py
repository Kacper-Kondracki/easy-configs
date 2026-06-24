from __future__ import annotations

import os
import stat
import tempfile
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from easy_config_manager.compare import contents_equal
from easy_config_manager.diff import line_count_change
from easy_config_manager.io_safety import classify_bytes, human_size, read_regular_file
from easy_config_manager.model import (
    CompareStrategy,
    FileKind,
    InstallResult,
    InstallStatus,
    Limits,
    SourceSnapshot,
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

        if contents_equal(destination_content, source.content, compare_strategy):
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


def apply_install(results: Sequence[InstallResult], *, interactive: bool) -> list[InstallResult]:
    applied: list[InstallResult] = []

    for result in results:
        if not result.is_change:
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

        applied.append(write_install_result(result))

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


def write_install_result(result: InstallResult) -> InstallResult:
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
        mode = result.tracked.install_mode
        if mode is None:
            mode = 0o755 if result.tracked.git_mode == "100755" else 0o644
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


def install_change_detail(old: bytes, new: bytes) -> str:
    line_detail = line_count_change(old, new)
    if "binary" not in line_detail:
        return line_detail
    return f"{human_size(len(old))} live -> {human_size(len(new))} repo"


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
