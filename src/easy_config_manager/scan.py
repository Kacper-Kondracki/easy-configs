from __future__ import annotations

import os
import shutil
import stat
import tempfile
from collections import Counter
from collections.abc import Sequence
from pathlib import Path

from easy_config_manager.compare import contents_equal
from easy_config_manager.diff import line_count_change
from easy_config_manager.io_safety import classify_bytes, human_size, read_regular_file
from easy_config_manager.model import (
    PROBLEM_STATUSES,
    CompareStrategy,
    FileKind,
    Limits,
    ScanResult,
    SourceSnapshot,
    Status,
    TrackedFile,
)
from easy_config_manager.output import Output
from easy_config_manager.paths import mapped_system_path


def scan_tracked_files(
    repo: Path,
    tracked_files: Sequence[TrackedFile],
    *,
    home: Path,
    system_root: Path,
    limits: Limits,
    dirty_paths: set[Path] | None = None,
    compare_strategy: CompareStrategy = CompareStrategy.CONTENT,
) -> list[ScanResult]:
    results: list[ScanResult] = []
    dirty_paths = dirty_paths or set()

    for tracked in tracked_files:
        source_path = mapped_system_path(tracked.managed_path, home, system_root)

        if tracked.repo_path in dirty_paths:
            results.append(
                ScanResult(
                    tracked=tracked,
                    source_path=source_path,
                    status=Status.DIRTY_REPO_TARGET,
                    detail="repo target has staged or unstaged changes",
                )
            )
            continue

        repo_content, repo_error, repo_detail = read_repo_target(repo / tracked.repo_path)
        if repo_error is not None:
            if repo_error is Status.MISSING_REPO_TARGET and tracked.declared:
                snapshot = inspect_source(source_path, tracked.expected_kind, limits)
                if isinstance(snapshot, SourceSnapshot):
                    results.append(
                        ScanResult(
                            tracked=tracked,
                            source_path=source_path,
                            status=Status.CHANGED,
                            detail=f"missing repo target -> {human_size(snapshot.size)} system",
                            repo_size=None,
                            source_size=snapshot.size,
                            content=snapshot.content,
                        )
                    )
                    continue
                status, detail, source_size = snapshot
                results.append(
                    ScanResult(
                        tracked=tracked,
                        source_path=source_path,
                        status=status,
                        detail=detail,
                        repo_size=None,
                        source_size=source_size,
                    )
                )
                continue

            results.append(
                ScanResult(
                    tracked=tracked,
                    source_path=source_path,
                    status=repo_error,
                    detail=repo_detail,
                )
            )
            continue
        if repo_content is None:
            results.append(
                ScanResult(
                    tracked=tracked,
                    source_path=source_path,
                    status=Status.UNREADABLE_REPO_TARGET,
                    detail="repo read returned no content",
                )
            )
            continue

        snapshot = inspect_source(source_path, tracked.expected_kind, limits)
        if not isinstance(snapshot, SourceSnapshot):
            status, detail, source_size = snapshot
            results.append(
                ScanResult(
                    tracked=tracked,
                    source_path=source_path,
                    status=status,
                    detail=detail,
                    repo_size=len(repo_content),
                    source_size=source_size,
                )
            )
            continue

        if contents_equal(repo_content, snapshot.content, compare_strategy):
            results.append(
                ScanResult(
                    tracked=tracked,
                    source_path=source_path,
                    status=Status.SAME,
                    repo_size=len(repo_content),
                    source_size=snapshot.size,
                )
            )
            continue

        results.append(
            ScanResult(
                tracked=tracked,
                source_path=source_path,
                status=Status.CHANGED,
                detail=change_detail(repo_content, snapshot.content),
                repo_size=len(repo_content),
                source_size=snapshot.size,
                content=snapshot.content,
            )
        )

    return results


def change_detail(old: bytes, new: bytes) -> str:
    line_detail = line_count_change(old, new)
    if "binary" not in line_detail:
        return line_detail
    return f"{human_size(len(old))} repo -> {human_size(len(new))} system"


def inspect_source(
    path: Path,
    expected_kind: FileKind | None,
    limits: Limits,
) -> SourceSnapshot | tuple[Status, str, int | None]:
    content, error_status, detail = read_regular_file(path)
    if error_status is not None:
        return error_status, detail, None
    if content is None:
        return Status.UNREADABLE_SOURCE, "source read returned no content", None

    size = len(content)
    kind = classify_bytes(content)
    expected_or_actual_kind = expected_kind or kind
    limit = limits.limit_for(expected_or_actual_kind)
    if size > limit:
        return (
            Status.TOO_LARGE,
            f"{human_size(size)} exceeds {human_size(limit)} {expected_or_actual_kind.value} limit",
            size,
        )

    if expected_kind is not None and kind is not expected_kind:
        return (
            Status.KIND_MISMATCH,
            f"expected {expected_kind.value}, got {kind.value}",
            size,
        )

    return SourceSnapshot(path=path, size=size, kind=kind, content=content)


def read_repo_target(path: Path) -> tuple[bytes | None, Status | None, str]:
    try:
        metadata = path.lstat()
    except FileNotFoundError:
        return None, Status.MISSING_REPO_TARGET, "repo target does not exist"
    except PermissionError as exc:
        return None, Status.UNREADABLE_REPO_TARGET, str(exc)
    except OSError as exc:
        return None, Status.UNREADABLE_REPO_TARGET, str(exc)

    if stat.S_ISLNK(metadata.st_mode):
        return None, Status.UNSAFE_REPO_TARGET, "repo target is a symlink"
    if not stat.S_ISREG(metadata.st_mode):
        return None, Status.UNSAFE_REPO_TARGET, "repo target is not a regular file"

    try:
        return path.read_bytes(), None, ""
    except PermissionError as exc:
        return None, Status.UNREADABLE_REPO_TARGET, str(exc)
    except OSError as exc:
        return None, Status.UNREADABLE_REPO_TARGET, str(exc)


def write_scan_result(repo: Path, result: ScanResult) -> ScanResult:
    if result.content is None or result.source_path is None:
        return ScanResult(
            tracked=result.tracked,
            source_path=result.source_path,
            status=Status.WRITE_FAILED,
            detail="no validated source content available",
        )

    destination = repo / result.tracked.repo_path
    temporary: Path | None = None

    try:
        destination.parent.mkdir(parents=True, exist_ok=True)
        fd, temporary_name = tempfile.mkstemp(
            prefix=f".{destination.name}.tmp-",
            dir=destination.parent,
        )
        temporary = Path(temporary_name)
        with os.fdopen(fd, "wb") as handle:
            handle.write(result.content)
        if result.tracked.install_mode is None:
            shutil.copymode(result.source_path, temporary, follow_symlinks=False)
        else:
            temporary.chmod(result.tracked.install_mode)
        source_stat = result.source_path.stat()
        os.utime(temporary, (source_stat.st_atime, source_stat.st_mtime))
        temporary.replace(destination)
    except OSError as exc:
        if temporary is not None:
            try:
                temporary.unlink()
            except FileNotFoundError:
                pass
            except OSError:
                pass
        return ScanResult(
            tracked=result.tracked,
            source_path=result.source_path,
            status=Status.WRITE_FAILED,
            detail=str(exc),
        )

    return ScanResult(
        tracked=result.tracked,
        source_path=result.source_path,
        status=Status.UPDATED,
        detail=f"copied {human_size(len(result.content))}",
        repo_size=result.repo_size,
        source_size=result.source_size,
    )


def print_scan_results(
    results: Sequence[ScanResult],
    *,
    verbose: bool,
    output: Output | None = None,
) -> None:
    output = output or Output()
    visible = [result for result in results if verbose or result.status is not Status.SAME]
    for result in visible:
        source = result.source_path if result.source_path is not None else "<unmapped>"
        detail = f" ({result.detail})" if result.detail else ""
        print(
            f"{output.status(result.status.value):>24} "
            f"{result.tracked.repo_path.as_posix()} <- {source}{detail}"
        )

    counts = Counter(result.status for result in results)
    changed = counts[Status.CHANGED]
    problems = sum(counts[status] for status in PROBLEM_STATUSES)
    same = counts[Status.SAME]
    print(
        f"Summary: {len(results)} tracked, {same} same, "
        f"{changed} changed, {problems} safety/read problem(s)."
    )
