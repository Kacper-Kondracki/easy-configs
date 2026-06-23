from __future__ import annotations

import io
import json
import os
import shutil
import stat
import subprocess
import tarfile
import tempfile
import time
from collections.abc import Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path

from easy_config_manager.git import git_bytes, is_worktree_dirty
from easy_config_manager.io_safety import human_size, sha256_file
from easy_config_manager.model import (
    DEFAULT_MAX_BUNDLE_ENTRY_BYTES,
    BundleEntry,
    GitBundleMode,
    TarCompression,
    TrackedFile,
)


def create_tar_bundle(
    repo: Path,
    tracked_files: Sequence[TrackedFile],
    *,
    output_dir: Path,
    archive_name: str | None,
    copy_to: Path | None,
    include_tools: bool,
    compression: TarCompression = TarCompression.GZIP,
    max_entry_bytes: int = DEFAULT_MAX_BUNDLE_ENTRY_BYTES,
) -> tuple[Path, Path | None, list[str]]:
    entries, problems = bundle_entries(
        repo,
        tracked_files,
        include_tools=include_tools,
        max_entry_bytes=max_entry_bytes,
    )
    if problems:
        return output_dir, None, problems

    output_dir.mkdir(parents=True, exist_ok=True)
    if archive_name is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        archive_name = f"{repo.name}-{stamp}{tar_suffix(compression)}"
    archive_name = normalize_tar_name(archive_name, compression)

    archive_path = output_dir / archive_name
    bundle_root = tar_bundle_root(archive_name)

    manifest = {
        "created_at": datetime.now(UTC).isoformat(),
        "repo": repo.name,
        "file_count": len(entries),
        "files": [
            {
                "path": entry.rel_path.as_posix(),
                "size": entry.size,
                "sha256": entry.sha256,
            }
            for entry in entries
        ],
    }

    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{archive_path.name}.tmp-",
        dir=output_dir,
    )
    os.close(fd)
    temporary_path = Path(temporary_name)

    try:
        write_tar_archive(
            temporary_path,
            bundle_root=bundle_root,
            manifest=manifest,
            entries=entries,
            compression=compression,
        )

        temporary_path.replace(archive_path)
    except OSError as exc:
        cleanup_path(temporary_path)
        return archive_path, None, [f"failed to create bundle: {exc}"]

    copied_path: Path | None = None
    if copy_to is not None:
        try:
            copy_to.mkdir(parents=True, exist_ok=True)
            copied_path = copy_to / archive_path.name
            shutil.copy2(archive_path, copied_path)
        except OSError as exc:
            return archive_path, copied_path, [f"failed to copy bundle: {exc}"]

    return archive_path, copied_path, []


def write_tar_archive(
    path: Path,
    *,
    bundle_root: str,
    manifest: Mapping[str, object],
    entries: Sequence[BundleEntry],
    compression: TarCompression,
) -> None:
    if compression is TarCompression.GZIP:
        with tarfile.open(path, "w:gz") as archive:
            add_tar_members(archive, bundle_root=bundle_root, manifest=manifest, entries=entries)
        return

    output = path.open("wb")
    try:
        try:
            process = subprocess.Popen(
                ["zstd", "--quiet", "--threads=0", "--stdout"],
                stdin=subprocess.PIPE,
                stdout=output,
                stderr=subprocess.PIPE,
            )
        except OSError as exc:
            raise OSError("zstd compression requires the zstd command") from exc

        stdin = process.stdin
        if stdin is None:
            process.kill()
            raise OSError("failed to open stdin for zstd")

        try:
            with stdin, tarfile.open(fileobj=stdin, mode="w|") as archive:
                add_tar_members(
                    archive,
                    bundle_root=bundle_root,
                    manifest=manifest,
                    entries=entries,
                )
            process.stdin = None
        except Exception:
            process.kill()
            process.wait()
            raise

        _stdout, stderr = process.communicate()
        if process.returncode != 0:
            detail = stderr.decode("utf-8", "replace").strip()
            raise OSError(f"zstd failed: {detail or process.returncode}")
    finally:
        output.close()


def add_tar_members(
    archive: tarfile.TarFile,
    *,
    bundle_root: str,
    manifest: Mapping[str, object],
    entries: Sequence[BundleEntry],
) -> None:
    manifest_data = json.dumps(manifest, indent=2, sort_keys=True).encode("utf-8")
    manifest_info = tarfile.TarInfo(f"{bundle_root}/BUNDLE-MANIFEST.json")
    manifest_info.size = len(manifest_data)
    manifest_info.mode = 0o644
    manifest_info.mtime = int(time.time())
    archive.addfile(manifest_info, io.BytesIO(manifest_data))

    for entry in entries:
        archive.add(
            entry.source_path,
            arcname=f"{bundle_root}/{entry.rel_path.as_posix()}",
            recursive=False,
        )


def tar_suffix(compression: TarCompression) -> str:
    if compression is TarCompression.ZSTD:
        return ".tar.zst"
    return ".tar.gz"


def normalize_tar_name(archive_name: str, compression: TarCompression) -> str:
    suffix = tar_suffix(compression)
    if archive_name.endswith(suffix):
        return archive_name
    return f"{tar_bundle_root(archive_name)}{suffix}"


def tar_bundle_root(archive_name: str) -> str:
    for suffix in (".tar.gz", ".tgz", ".tar.zst", ".tzst", ".tar"):
        if archive_name.endswith(suffix):
            return archive_name.removesuffix(suffix)
    return archive_name


def create_git_bundle(
    repo: Path,
    *,
    output_dir: Path,
    bundle_name: str | None,
    copy_to: Path | None,
    mode: GitBundleMode,
    refs: Sequence[str],
    allow_dirty: bool,
) -> tuple[Path, Path | None, list[str]]:
    if is_worktree_dirty(repo) and not allow_dirty:
        return (
            output_dir,
            None,
            [
                "worktree has staged, unstaged, or untracked changes; "
                "git bundles only contain committed objects"
            ],
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    if bundle_name is None:
        stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
        bundle_name = f"{repo.name}-{stamp}.bundle"
    if not bundle_name.endswith(".bundle"):
        bundle_name = f"{bundle_name}.bundle"

    bundle_path = output_dir / bundle_name
    fd, temporary_name = tempfile.mkstemp(
        prefix=f".{bundle_path.name}.tmp-",
        dir=output_dir,
    )
    os.close(fd)
    temporary_path = Path(temporary_name)

    bundle_refs = ["--all"] if mode is GitBundleMode.ALL else list(refs)
    if not bundle_refs:
        return bundle_path, None, ["no git refs selected for bundle"]

    try:
        git_bytes(repo, ["bundle", "create", str(temporary_path), *bundle_refs])
        git_bytes(repo, ["bundle", "verify", str(temporary_path)])
        temporary_path.replace(bundle_path)
    except Exception as exc:
        cleanup_path(temporary_path)
        return bundle_path, None, [f"failed to create git bundle: {exc}"]

    copied_path: Path | None = None
    if copy_to is not None:
        try:
            copy_to.mkdir(parents=True, exist_ok=True)
            copied_path = copy_to / bundle_path.name
            shutil.copy2(bundle_path, copied_path)
        except OSError as exc:
            return bundle_path, copied_path, [f"failed to copy git bundle: {exc}"]

    return bundle_path, copied_path, []


def bundle_entries(
    repo: Path,
    tracked_files: Sequence[TrackedFile],
    *,
    include_tools: bool,
    max_entry_bytes: int,
) -> tuple[list[BundleEntry], list[str]]:
    rel_paths = {tracked.repo_path for tracked in tracked_files}
    if include_tools:
        rel_paths.update(iter_tool_paths(repo))

    entries: list[BundleEntry] = []
    problems: list[str] = []

    for rel_path in sorted(rel_paths):
        path = repo / rel_path
        try:
            metadata = path.lstat()
        except OSError as exc:
            problems.append(f"{rel_path.as_posix()}: cannot read metadata: {exc}")
            continue

        if stat.S_ISLNK(metadata.st_mode):
            problems.append(f"{rel_path.as_posix()}: refusing to bundle symlink")
            continue
        if not stat.S_ISREG(metadata.st_mode):
            problems.append(f"{rel_path.as_posix()}: not a regular file")
            continue
        if metadata.st_size > max_entry_bytes:
            problems.append(
                f"{rel_path.as_posix()}: {human_size(metadata.st_size)} exceeds "
                f"{human_size(max_entry_bytes)} bundle entry limit"
            )
            continue

        try:
            digest = sha256_file(path)
        except OSError as exc:
            problems.append(f"{rel_path.as_posix()}: cannot hash file: {exc}")
            continue

        entries.append(
            BundleEntry(
                rel_path=rel_path,
                source_path=path,
                size=metadata.st_size,
                sha256=digest,
            )
        )

    return entries, problems


def iter_tool_paths(repo: Path) -> list[Path]:
    paths: list[Path] = []
    for rel_path in (
        Path("README.md"),
        Path(".gitignore"),
        Path("managed-files.toml"),
        Path("pyproject.toml"),
        Path("uv.lock"),
    ):
        if (repo / rel_path).is_file():
            paths.append(rel_path)

    for root in (repo / "scripts", repo / "src"):
        if not root.is_dir():
            continue
        for path in root.rglob("*"):
            rel_path = path.relative_to(repo)
            if "__pycache__" in rel_path.parts:
                continue
            if path.is_file():
                paths.append(rel_path)

    return paths


def cleanup_path(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass
