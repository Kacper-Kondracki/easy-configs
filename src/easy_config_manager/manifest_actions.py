from __future__ import annotations

from pathlib import Path

from easy_config_manager.inventory import load_tracked_files
from easy_config_manager.manifest import (
    ModeSource,
    generate_manifest_declarations_text,
    generate_manifest_text,
    load_manifest_declared_entries_with_modules,
    load_manifest_entries_with_modules,
    manifest_directory_covers_path,
    path_is_within,
    validate_manifest_overlaps,
)
from easy_config_manager.model import (
    ManagedDirectoryDeclaration,
    ManagedFileDeclaration,
    StoreLayout,
)
from easy_config_manager.modules import expand_modules


def manifest_print_text(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
    *,
    home: Path,
    system_root: Path,
    mode_source: ModeSource,
    include_kind: bool,
) -> str:
    files, directories, modules = load_manifest_declared_entries_with_modules(
        repo,
        layout,
        manifest_path,
    )
    return generate_manifest_declarations_text(
        repo,
        files,
        directories,
        module_declarations=modules,
        home=home,
        system_root=system_root,
        mode_source=mode_source,
        include_kind=include_kind,
    )


def manifest_refresh_text(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
    *,
    home: Path,
    system_root: Path,
    mode_source: ModeSource,
    include_kind: bool,
) -> str:
    return manifest_print_text(
        repo,
        layout,
        manifest_path,
        home=home,
        system_root=system_root,
        mode_source=mode_source,
        include_kind=include_kind,
    )


def manifest_format_text(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
    *,
    home: Path,
    system_root: Path,
    mode_source: ModeSource,
    include_kind: bool,
) -> str:
    return manifest_print_text(
        repo,
        layout,
        manifest_path,
        home=home,
        system_root=system_root,
        mode_source=mode_source,
        include_kind=include_kind,
    )


def manifest_regenerate_text(
    repo: Path,
    layout: StoreLayout,
    *,
    home: Path,
    system_root: Path,
    mode_source: ModeSource,
    include_kind: bool,
) -> str:
    tracked = load_tracked_files(repo, layout)
    return generate_manifest_text(
        repo,
        tracked,
        home=home,
        system_root=system_root,
        mode_source=mode_source,
        include_kind=include_kind,
    )


def manifest_add_text(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
    *,
    home: Path,
    system_root: Path,
    mode_source: ModeSource,
    include_kind: bool,
) -> str:
    declared_files, declared_directories, modules = load_manifest_declared_entries_with_modules(
        repo,
        layout,
        manifest_path,
        validate_overlaps=False,
    )
    expanded_files, expanded_directories, _modules = load_manifest_entries_with_modules(
        repo,
        layout,
        manifest_path,
    )
    existing = {file.managed_path for file in expanded_files}
    additions: list[ManagedFileDeclaration] = []
    for tracked in load_tracked_files(repo, layout):
        if tracked.managed_path in existing:
            continue
        covered_by_directory = any(
            manifest_directory_covers_path(directory, tracked.managed_path)
            for directory in expanded_directories
        )
        if covered_by_directory:
            continue
        additions.append(
            ManagedFileDeclaration(
                managed_path=tracked.managed_path,
                repo_path=tracked.repo_path,
                mode=tracked.install_mode or (0o755 if tracked.git_mode == "100755" else 0o644),
                kind=tracked.expected_kind,
            )
        )
    return generate_manifest_declarations_text(
        repo,
        [*declared_files, *additions],
        declared_directories,
        module_declarations=modules,
        home=home,
        system_root=system_root,
        mode_source=mode_source,
        include_kind=include_kind,
    )


def manifest_optimize_modules_text(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
    *,
    home: Path,
    system_root: Path,
    mode_source: ModeSource,
    include_kind: bool,
) -> str:
    declared_files, declared_directories, modules = load_manifest_declared_entries_with_modules(
        repo,
        layout,
        manifest_path,
    )
    expansion = expand_modules(modules, layout, repo=repo)
    optimized_files = [
        file
        for file in declared_files
        if not module_expansion_covers_file(file, expansion.directories, expansion.files)
    ]
    optimized_directories = [
        directory
        for directory in declared_directories
        if not module_expansion_covers_directory(
            directory,
            expansion.directories,
            expansion.files,
            repo=repo,
        )
    ]
    for directory in optimized_directories:
        if module_expansion_overlaps_directory(
            directory,
            expansion.directories,
            expansion.files,
        ):
            raise ValueError(
                "cannot safely optimize directory "
                f"{directory.managed_path.as_posix()}: active modules cover only part of it"
            )
    validate_manifest_overlaps(manifest_path, optimized_files, optimized_directories)
    return generate_manifest_declarations_text(
        repo,
        optimized_files,
        optimized_directories,
        module_declarations=modules,
        home=home,
        system_root=system_root,
        mode_source=mode_source,
        include_kind=include_kind,
    )


def module_expansion_covers_file(
    file: ManagedFileDeclaration,
    module_directories: list[ManagedDirectoryDeclaration],
    module_files: list[ManagedFileDeclaration],
) -> bool:
    if any(module_file.managed_path == file.managed_path for module_file in module_files):
        return True
    return any(
        manifest_directory_covers_path(directory, file.managed_path)
        for directory in module_directories
    )


def module_expansion_covers_directory(
    directory: ManagedDirectoryDeclaration,
    module_directories: list[ManagedDirectoryDeclaration],
    module_files: list[ManagedFileDeclaration],
    *,
    repo: Path,
) -> bool:
    if any(
        module_directory_covers_directory(module_directory, directory)
        for module_directory in module_directories
    ):
        return True

    stored_paths = stored_managed_paths_for_directory(repo, directory)
    return bool(stored_paths) and all(
        module_expansion_covers_path(path, module_directories, module_files)
        for path in stored_paths
    )


def module_directory_covers_directory(
    module_directory: ManagedDirectoryDeclaration,
    directory: ManagedDirectoryDeclaration,
) -> bool:
    if not path_is_within(directory.managed_path, module_directory.managed_path):
        return False
    probe_path = directory.managed_path
    if directory.managed_path != module_directory.managed_path:
        probe_path = directory.managed_path / ".easy-configs-probe"
    return manifest_directory_covers_path(module_directory, probe_path)


def stored_managed_paths_for_directory(
    repo: Path,
    directory: ManagedDirectoryDeclaration,
) -> list[Path]:
    root = repo / directory.repo_path
    if not root.is_dir():
        return []

    paths: list[Path] = []
    for path in root.rglob("*"):
        if not path.is_file():
            continue
        managed_path = directory.managed_path / path.relative_to(root)
        if manifest_directory_covers_path(directory, managed_path):
            paths.append(managed_path)
    return paths


def module_expansion_covers_path(
    path: Path,
    module_directories: list[ManagedDirectoryDeclaration],
    module_files: list[ManagedFileDeclaration],
) -> bool:
    if any(module_file.managed_path == path for module_file in module_files):
        return True
    return any(manifest_directory_covers_path(directory, path) for directory in module_directories)


def module_expansion_overlaps_directory(
    directory: ManagedDirectoryDeclaration,
    module_directories: list[ManagedDirectoryDeclaration],
    module_files: list[ManagedFileDeclaration],
) -> bool:
    if any(
        manifest_directory_covers_path(directory, module_file.managed_path)
        for module_file in module_files
    ):
        return True
    return any(
        directory_paths_overlap(directory.managed_path, module_directory.managed_path)
        for module_directory in module_directories
    )


def directory_paths_overlap(first: Path, second: Path) -> bool:
    return path_is_within(first, second) or path_is_within(second, first)
