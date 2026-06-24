from __future__ import annotations

import stat
from pathlib import Path

from easy_config_manager.git import GitError, git_bytes
from easy_config_manager.io_safety import classify_bytes
from easy_config_manager.manifest import (
    load_manifest,
    load_manifest_entries_with_modules,
    manifest_declarations_to_tracked,
    manifest_exists,
    path_ignored_by_directory,
    path_included_by_directory,
)
from easy_config_manager.model import (
    ManagedDirectoryDeclaration,
    StoreLayout,
    TrackedDirectory,
    TrackedFile,
)
from easy_config_manager.paths import mapped_system_path


def load_inventory_files(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
    *,
    home: Path | None = None,
    system_root: Path | None = None,
    include_directory_sources: bool = False,
) -> list[TrackedFile]:
    if manifest_exists(repo, manifest_path):
        declarations, directories, _modules = load_manifest_entries_with_modules(
            repo,
            layout,
            manifest_path,
        )
        tracked = manifest_declarations_to_tracked(repo, declarations)
        tracked.extend(
            manifest_directories_to_tracked(
                repo,
                directories,
                explicit_managed_paths={declaration.managed_path for declaration in declarations},
                home=home,
                system_root=system_root,
                include_directory_sources=include_directory_sources,
            )
        )
        return reject_duplicate_tracked_paths(tracked)
    return load_tracked_files(repo, layout)


def load_inventory_directories(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
) -> list[TrackedDirectory]:
    if not manifest_exists(repo, manifest_path):
        return []
    _files, directories, _modules = load_manifest_entries_with_modules(
        repo,
        layout,
        manifest_path,
    )
    return manifest_directories_to_tracked_directories(directories)


def load_manifest_files(repo: Path, layout: StoreLayout, manifest_path: Path) -> list[TrackedFile]:
    declarations = load_manifest(repo, layout, manifest_path)
    return manifest_declarations_to_tracked(repo, declarations)


def load_tracked_files(repo: Path, layout: StoreLayout) -> list[TrackedFile]:
    raw = git_bytes(
        repo,
        ["ls-files", "-s", "-z", "--", layout.store_root.as_posix()],
    )
    tracked: list[TrackedFile] = []

    for entry in raw.split(b"\0"):
        if not entry:
            continue
        try:
            metadata, path_bytes = entry.split(b"\t", 1)
            mode, object_id, stage = metadata.decode("ascii").split()
        except ValueError as exc:
            raise GitError("could not parse git ls-files output") from exc

        if stage != "0":
            raise GitError(
                "refusing to inspect an unresolved index entry: "
                f"{path_bytes.decode('utf-8', 'replace')}"
            )

        repo_path = Path(path_bytes.decode("utf-8", "surrogateescape"))
        managed_path = layout.managed_path_for(repo_path)
        if managed_path is None:
            continue

        blob = git_bytes(repo, ["cat-file", "blob", object_id])
        tracked.append(
            TrackedFile(
                repo_path=repo_path,
                managed_path=managed_path,
                git_mode=mode,
                object_id=object_id,
                expected_kind=classify_bytes(blob),
                install_mode=None,
                install_mode_explicit=False,
                declared=False,
            )
        )

    return tracked


def manifest_directories_to_tracked(
    repo: Path,
    declarations: list[ManagedDirectoryDeclaration],
    *,
    explicit_managed_paths: set[Path] | None = None,
    home: Path | None,
    system_root: Path | None,
    include_directory_sources: bool,
) -> list[TrackedFile]:
    tracked: list[TrackedFile] = []
    explicit_managed_paths = explicit_managed_paths or set()
    for declaration in declarations:
        rel_paths = set(iter_directory_leaf_paths(repo / declaration.repo_path))
        if include_directory_sources:
            if home is None or system_root is None:
                raise ValueError("home and system_root are required to inspect directory sources")
            source_dir = mapped_system_path(declaration.managed_path, home, system_root)
            rel_paths.update(iter_directory_leaf_paths(source_dir))

        for rel_path in sorted(rel_paths):
            if not path_included_by_directory(rel_path, declaration.include):
                continue
            if path_ignored_by_directory(rel_path, declaration.ignore):
                continue
            repo_path = declaration.repo_path / rel_path
            managed_path = declaration.managed_path / rel_path
            if managed_path in explicit_managed_paths:
                continue
            local_repo_path = repo / repo_path
            expected_kind = declaration.kind
            git_mode = "100644"

            try:
                metadata = local_repo_path.lstat()
            except OSError:
                metadata = None
            if metadata is not None and stat.S_IMODE(metadata.st_mode) & 0o111:
                git_mode = "100755"
            if metadata is not None and stat.S_ISREG(metadata.st_mode):
                try:
                    content = local_repo_path.read_bytes()
                except OSError:
                    content = None
                if content is not None:
                    expected_kind = expected_kind or classify_bytes(content)

            tracked.append(
                TrackedFile(
                    repo_path=repo_path,
                    managed_path=managed_path,
                    git_mode=git_mode,
                    object_id="",
                    expected_kind=expected_kind,
                    install_mode=None,
                    install_mode_explicit=False,
                    declared=True,
                    origin=None,
                )
            )

    return tracked


def manifest_directories_to_tracked_directories(
    declarations: list[ManagedDirectoryDeclaration],
) -> list[TrackedDirectory]:
    return [
        TrackedDirectory(
            repo_path=declaration.repo_path,
            managed_path=declaration.managed_path,
            install_mode=declaration.mode,
            install_mode_explicit=declaration.explicit_mode,
            declared=True,
            origin=None,
        )
        for declaration in declarations
    ]


def iter_directory_leaf_paths(root: Path) -> set[Path]:
    try:
        metadata = root.lstat()
    except FileNotFoundError:
        return set()
    except OSError:
        return {Path(".")}

    if stat.S_ISLNK(metadata.st_mode) or stat.S_ISREG(metadata.st_mode):
        return {Path(".")}
    if not stat.S_ISDIR(metadata.st_mode):
        return {Path(".")}

    paths: set[Path] = set()
    for path in root.rglob("*"):
        try:
            child_metadata = path.lstat()
        except OSError:
            paths.add(path.relative_to(root))
            continue
        if (
            stat.S_ISREG(child_metadata.st_mode)
            or stat.S_ISLNK(child_metadata.st_mode)
            or not stat.S_ISDIR(child_metadata.st_mode)
        ):
            paths.add(path.relative_to(root))
    return paths


def reject_duplicate_tracked_paths(tracked_files: list[TrackedFile]) -> list[TrackedFile]:
    seen: set[Path] = set()
    for tracked in tracked_files:
        if tracked.managed_path in seen:
            raise ValueError(
                f"inventory contains duplicate path: {tracked.managed_path.as_posix()}"
            )
        seen.add(tracked.managed_path)
    return tracked_files
