from __future__ import annotations

from easy_config_manager.bundle import create_git_bundle, create_tar_bundle
from easy_config_manager.cli import main
from easy_config_manager.git import dirty_tracked_paths
from easy_config_manager.install import (
    apply_directory_install,
    apply_install,
    plan_directory_install,
    plan_install,
)
from easy_config_manager.inventory import (
    load_inventory_directories,
    load_inventory_files,
    load_tracked_files,
)
from easy_config_manager.manifest import generate_manifest_text, load_manifest
from easy_config_manager.model import (
    DEFAULT_DIRECTORY_MODE,
    DEFAULT_MANIFEST_PATH,
    DEFAULT_PERMISSIONS_PATH,
    DEFAULT_SCHEMA_ROOT,
    BundleEntry,
    ColorMode,
    CompareStrategy,
    DirectoryInstallResult,
    FileKind,
    InstallResult,
    InstallStatus,
    Limits,
    ManagedDirectoryDeclaration,
    ManagedFileDeclaration,
    ManagedModuleDeclaration,
    ManifestDiagnostic,
    ManifestSeverity,
    ScanResult,
    Status,
    StoreLayout,
    TarCompression,
    TrackedDirectory,
    TrackedFile,
)
from easy_config_manager.scan import scan_tracked_files, write_scan_result

__all__ = [
    "DEFAULT_DIRECTORY_MODE",
    "DEFAULT_MANIFEST_PATH",
    "DEFAULT_PERMISSIONS_PATH",
    "DEFAULT_SCHEMA_ROOT",
    "BundleEntry",
    "ColorMode",
    "CompareStrategy",
    "DirectoryInstallResult",
    "FileKind",
    "InstallResult",
    "InstallStatus",
    "Limits",
    "ManagedDirectoryDeclaration",
    "ManagedFileDeclaration",
    "ManagedModuleDeclaration",
    "ManifestDiagnostic",
    "ManifestSeverity",
    "ScanResult",
    "Status",
    "StoreLayout",
    "TarCompression",
    "TrackedDirectory",
    "TrackedFile",
    "apply_directory_install",
    "apply_install",
    "create_git_bundle",
    "create_tar_bundle",
    "dirty_tracked_paths",
    "generate_manifest_text",
    "load_inventory_directories",
    "load_inventory_files",
    "load_manifest",
    "load_tracked_files",
    "main",
    "plan_directory_install",
    "plan_install",
    "scan_tracked_files",
    "write_scan_result",
]
