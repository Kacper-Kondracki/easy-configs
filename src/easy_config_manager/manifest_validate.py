from __future__ import annotations

import tomllib
from pathlib import Path

from easy_config_manager.manifest import (
    load_manifest_declared_entries_with_modules,
    load_manifest_entries_with_modules,
    read_manifest_data,
)
from easy_config_manager.model import (
    DEFAULT_MODULE_DEFINITIONS_ROOT,
    DEFAULT_MODULE_LOCK_PATH,
    ManifestDiagnostic,
    ManifestSeverity,
    StoreLayout,
)
from easy_config_manager.modules import load_module_definitions
from easy_config_manager.schemas import validate_schema_data, workspace_schema_warnings


def validate_manifest(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
) -> list[ManifestDiagnostic]:
    diagnostics: list[ManifestDiagnostic] = []
    try:
        data = read_manifest_data(repo, manifest_path)
    except ValueError as exc:
        return [ManifestDiagnostic(ManifestSeverity.ERROR, str(exc), manifest_path)]

    for error in validate_schema_data("managed-files", data, repo=repo):
        diagnostics.append(ManifestDiagnostic(ManifestSeverity.ERROR, f"schema: {error}"))

    for warning in workspace_schema_warnings(repo):
        diagnostics.append(ManifestDiagnostic(ManifestSeverity.WARNING, warning))

    try:
        _files, directories, modules = load_manifest_entries_with_modules(
            repo,
            layout,
            manifest_path,
        )
        declared_files, _declared_directories, _declared_modules = (
            load_manifest_declared_entries_with_modules(
                repo,
                layout,
                manifest_path,
            )
        )
    except ValueError as exc:
        diagnostics.append(ManifestDiagnostic(ManifestSeverity.ERROR, str(exc), manifest_path))
        return diagnostics

    for file in declared_files:
        repo_path = repo / file.repo_path
        if not repo_path.is_file():
            diagnostics.append(
                ManifestDiagnostic(
                    ManifestSeverity.ERROR,
                    f"{file.managed_path.as_posix()} is declared in files but missing from "
                    f"{file.repo_path.as_posix()}",
                )
            )
    if modules and not (repo / DEFAULT_MODULE_LOCK_PATH).is_file():
        diagnostics.append(
            ManifestDiagnostic(
                ManifestSeverity.ERROR,
                f"{DEFAULT_MODULE_LOCK_PATH.as_posix()} is required when modules are declared",
            )
        )

    for directory in directories:
        for pattern in directory.include:
            if not pattern or pattern.startswith("/") or ".." in Path(pattern).parts:
                diagnostics.append(
                    ManifestDiagnostic(
                        ManifestSeverity.ERROR,
                        f"{directory.managed_path.as_posix()} has unsafe include pattern {pattern}",
                    )
                )
        for pattern in directory.ignore:
            if not pattern or pattern.startswith("/") or ".." in Path(pattern).parts:
                diagnostics.append(
                    ManifestDiagnostic(
                        ManifestSeverity.ERROR,
                        f"{directory.managed_path.as_posix()} has unsafe ignore pattern {pattern}",
                    )
                )

    diagnostics.extend(validate_workspace_module_definitions(repo))

    return diagnostics


def validate_workspace_module_definitions(repo: Path) -> list[ManifestDiagnostic]:
    diagnostics: list[ManifestDiagnostic] = []
    modules_root = repo / DEFAULT_MODULE_DEFINITIONS_ROOT
    if not modules_root.is_dir():
        return diagnostics

    for path in sorted(modules_root.glob("*.toml")):
        display_path = path.relative_to(repo)
        try:
            data = tomllib.loads(path.read_text(encoding="utf-8"))
        except tomllib.TOMLDecodeError as exc:
            diagnostics.append(
                ManifestDiagnostic(
                    ManifestSeverity.ERROR,
                    f"could not parse {display_path.as_posix()}: {exc}",
                    display_path,
                )
            )
            continue
        except OSError as exc:
            diagnostics.append(
                ManifestDiagnostic(
                    ManifestSeverity.ERROR,
                    f"could not read {display_path.as_posix()}: {exc}",
                    display_path,
                )
            )
            continue
        for error in validate_schema_data("module-definition", data):
            diagnostics.append(
                ManifestDiagnostic(
                    ManifestSeverity.ERROR,
                    f"{display_path.as_posix()} schema: {error}",
                    display_path,
                )
            )

    try:
        load_module_definitions(repo)
    except ValueError as exc:
        diagnostics.append(ManifestDiagnostic(ManifestSeverity.ERROR, str(exc)))
    return diagnostics
