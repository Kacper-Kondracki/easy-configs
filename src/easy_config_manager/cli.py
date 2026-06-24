from __future__ import annotations

import argparse
import os
import re
import sys
from collections.abc import Sequence
from pathlib import Path

from easy_config_manager.backup import create_preflight_backups, default_backup_dir, plan_backups
from easy_config_manager.bundle import create_git_bundle, create_tar_bundle
from easy_config_manager.compare import cast_compare_strategy
from easy_config_manager.config import (
    WorkspaceConfig,
    default_config_text,
    load_workspace_config,
    resolve_config_path,
)
from easy_config_manager.diff import DiffOptions, render_scan_diff
from easy_config_manager.git import GitError, dirty_tracked_paths, find_repo_root, git_bytes
from easy_config_manager.install import (
    apply_directory_install,
    apply_install,
    plan_directory_install,
    plan_install,
    print_directory_install_results,
    print_install_results,
)
from easy_config_manager.install_script import generate_install_script
from easy_config_manager.inventory import load_inventory_directories, load_inventory_files
from easy_config_manager.io_safety import parse_size
from easy_config_manager.manifest import ModeSource, format_toml_string
from easy_config_manager.manifest_actions import (
    manifest_add_text,
    manifest_format_text,
    manifest_optimize_modules_text,
    manifest_refresh_text,
    manifest_regenerate_text,
)
from easy_config_manager.manifest_validate import validate_manifest
from easy_config_manager.manpages import (
    MANPAGE_NAMES,
    default_man_dir,
    install_manpages,
    read_manpage,
)
from easy_config_manager.model import (
    DEFAULT_BUNDLE_OUTPUT_DIR,
    DEFAULT_CONFIG_PATH,
    DEFAULT_MANIFEST_PATH,
    DEFAULT_MODULE_DEFINITIONS_ROOT,
    DEFAULT_PERMISSIONS_PATH,
    DEFAULT_STORE_ROOT,
    CompareStrategy,
    DirectoryInstallResult,
    GitBundleMode,
    InstallResult,
    InstallStatus,
    Limits,
    ManifestSeverity,
    ScanResult,
    StoreLayout,
    TarCompression,
)
from easy_config_manager.modules import (
    ModuleDefinition,
    ModulePathDefinition,
    generated_module_lock_text,
    load_module_definitions,
    suggest_module_coverage,
)
from easy_config_manager.output import Output, cast_color_mode
from easy_config_manager.paths import mapped_system_path
from easy_config_manager.permissions import (
    apply_permission_lock,
    cast_permission_mode,
    generate_permissions_text,
    load_permission_lock,
)
from easy_config_manager.scan import print_scan_results, scan_tracked_files, write_scan_result
from easy_config_manager.schemas import schema_names, schema_text, write_workspace_schemas


def main(argv: Sequence[str] | None = None) -> int:
    raw_argv = list(argv) if argv is not None else sys.argv[1:]
    show_advanced = "--help-all" in raw_argv
    parser_argv = ["--help" if item == "--help-all" else item for item in raw_argv]
    parser = build_parser(show_advanced=show_advanced)
    args = parser.parse_args(parser_argv)
    try:
        return int(args.func(args))
    except (GitError, ValueError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2


def build_parser(*, show_advanced: bool = False) -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Safely track, pull, install, and bundle local config files.",
    )
    parser.add_argument(
        "--workspace",
        help="Workspace path. Defaults to the current Git worktree.",
    )
    parser.add_argument("--help-all", action="store_true", help=argparse.SUPPRESS)
    parser.add_argument(
        "--color",
        choices=("auto", "always", "never"),
        default="auto",
        help=advanced_help("Colorize output. Default: auto.", show_advanced),
    )
    add_workspace_override_args(parser, show_advanced)

    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser("init", help="Create a config workspace.")
    init_parser.add_argument("path", nargs="?", help="Workspace directory. Defaults to .")
    init_parser.set_defaults(func=command_init)

    status_parser = subparsers.add_parser("status", help="Show live changes and problems.")
    add_scan_args(status_parser, show_advanced)
    status_parser.set_defaults(func=command_status)

    diff_parser = subparsers.add_parser("diff", help="Show text diffs.")
    add_scan_args(diff_parser, show_advanced)
    diff_parser.add_argument("--delta", action="store_true", help="Render diffs through delta.")
    diff_parser.set_defaults(func=command_diff)

    pull_parser = subparsers.add_parser("pull", help="Copy live changes into the workspace.")
    add_scan_args(pull_parser, show_advanced)
    pull_parser.add_argument("--dry-run", action="store_true", help="Preview without writing.")
    pull_parser.set_defaults(func=command_pull)

    install_parser = subparsers.add_parser("install", help="Install workspace files.")
    add_scan_args(install_parser, show_advanced)
    install_parser.add_argument("--dry-run", action="store_true", help="Preview without writing.")
    install_parser.add_argument(
        "--delta",
        action="store_true",
        help=advanced_help("Render diffs through delta.", show_advanced),
    )
    install_parser.add_argument(
        "--interactive",
        action="store_true",
        help=advanced_help("Ask before each write.", show_advanced),
    )
    install_parser.add_argument(
        "--backup-dir", help=advanced_help("Directory for preflight backups.", show_advanced)
    )
    install_parser.add_argument(
        "--permission-mode",
        choices=("preserve-live", "locked"),
        default="preserve-live",
        help="Preserve existing live permissions or enforce managed-permissions.toml.",
    )
    install_parser.add_argument(
        "--no-backup",
        action="store_true",
        help=advanced_help("Do not create overwrite backups.", show_advanced),
    )
    install_parser.set_defaults(func=command_install)

    script_parser = subparsers.add_parser("script", help="Generate an install script.")
    add_scan_args(script_parser, show_advanced)
    script_parser.add_argument(
        "path", nargs="?", default="install-configs.sh", help="Output path, or - for stdout."
    )
    script_parser.add_argument(
        "--backup-dir",
        help=advanced_help("Directory used in generated backup commands.", show_advanced),
    )
    script_parser.add_argument(
        "--no-backup",
        action="store_true",
        help=advanced_help("Omit backup commands.", show_advanced),
    )
    script_parser.add_argument(
        "--permission-mode",
        choices=("preserve-live", "locked"),
        default="preserve-live",
        help="Preserve existing live permissions or enforce managed-permissions.toml.",
    )
    script_parser.set_defaults(func=command_script)

    bundle_parser = subparsers.add_parser("bundle", help="Create a zstd tar bundle.")
    add_bundle_args(bundle_parser, show_advanced)
    bundle_parser.add_argument(
        "destination", nargs="?", help="Optional directory to copy the bundle to."
    )
    bundle_parser.set_defaults(func=command_bundle)

    git_bundle_parser = subparsers.add_parser("git-bundle", help="Create a Git history bundle.")
    add_git_bundle_args(git_bundle_parser, show_advanced)
    git_bundle_parser.add_argument(
        "destination", nargs="?", help="Optional directory to copy the bundle to."
    )
    git_bundle_parser.set_defaults(func=command_git_bundle)

    manifest_parser = subparsers.add_parser("manifest", help="Refresh managed-files.toml.")
    add_manifest_args(manifest_parser, show_advanced)
    manifest_parser.add_argument("--dry-run", action="store_true", help="Print without writing.")
    manifest_parser.set_defaults(func=command_manifest)
    manifest_subparsers = manifest_parser.add_subparsers(dest="manifest_command")

    manifest_add_parser = manifest_subparsers.add_parser("add", help="Add uncovered repo files.")
    add_manifest_args(manifest_add_parser, show_advanced)
    manifest_add_parser.add_argument(
        "--dry-run", action="store_true", help="Print without writing."
    )
    manifest_add_parser.set_defaults(func=command_manifest_add)

    manifest_regenerate_parser = manifest_subparsers.add_parser(
        "regenerate", help="Rebuild from repo inventory."
    )
    add_manifest_args(manifest_regenerate_parser, show_advanced)
    manifest_regenerate_parser.add_argument(
        "--dry-run", action="store_true", help="Print without writing."
    )
    manifest_regenerate_parser.set_defaults(func=command_manifest_regenerate)

    manifest_fmt_parser = manifest_subparsers.add_parser(
        "fmt", help="Format and sort the manifest."
    )
    add_manifest_args(manifest_fmt_parser, show_advanced)
    manifest_fmt_parser.add_argument(
        "--dry-run", action="store_true", help="Print without writing."
    )
    manifest_fmt_parser.set_defaults(func=command_manifest_fmt)

    manifest_check_parser = manifest_subparsers.add_parser("check", help="Validate the manifest.")
    manifest_check_parser.set_defaults(func=command_manifest_check)

    schemas_parser = subparsers.add_parser("schemas", help="Refresh editor schemas.")
    schemas_parser.add_argument(
        "--print",
        choices=schema_names(),
        dest="print_schema",
        help=advanced_help("Print one schema instead of writing.", show_advanced),
    )
    schemas_parser.set_defaults(func=command_schemas)

    permissions_parser = subparsers.add_parser("permissions", help="Refresh the permission lock.")
    add_scan_args(permissions_parser, show_advanced)
    permissions_parser.add_argument("--dry-run", action="store_true", help="Print without writing.")
    permissions_parser.add_argument(
        "--output", help=advanced_help("Permissions output path.", show_advanced)
    )
    permissions_parser.set_defaults(func=command_permissions)

    modules_parser = subparsers.add_parser("modules", help="Manage workspace module definitions.")
    modules_subparsers = modules_parser.add_subparsers(dest="modules_command", required=True)
    modules_list_parser = modules_subparsers.add_parser("list", help="List available modules.")
    modules_list_parser.set_defaults(func=command_modules_list)
    modules_show_parser = modules_subparsers.add_parser("show", help="Show module options.")
    modules_show_parser.add_argument("kind", help="Module kind name.")
    modules_show_parser.set_defaults(func=command_modules_show)
    modules_suggest_parser = modules_subparsers.add_parser(
        "suggest",
        aliases=("check",),
        help="Suggest modules that cover current manifest declarations.",
    )
    modules_suggest_parser.set_defaults(func=command_modules_suggest)
    modules_optimize_parser = modules_subparsers.add_parser(
        "optimize", help="Remove explicit manifest entries covered by declared modules."
    )
    add_manifest_args(modules_optimize_parser, show_advanced)
    modules_optimize_parser.add_argument(
        "--dry-run", action="store_true", help="Print without writing."
    )
    modules_optimize_parser.set_defaults(func=command_modules_optimize)
    modules_new_parser = modules_subparsers.add_parser("new", help="Create a module definition.")
    modules_new_parser.add_argument("kind", help="Module kind name.")
    modules_new_parser.add_argument(
        "--file", action="append", default=[], help="Managed file path. Repeatable."
    )
    modules_new_parser.add_argument(
        "--directory", action="append", default=[], help="Managed directory path. Repeatable."
    )
    modules_new_parser.set_defaults(func=command_modules_new)

    man_parser = subparsers.add_parser("man", help="Print or install man pages.")
    man_subparsers = man_parser.add_subparsers(dest="man_command", required=True)
    man_install_parser = man_subparsers.add_parser("install", help="Install man pages.")
    man_install_parser.add_argument("directory", nargs="?", help="Destination man1 directory.")
    man_install_parser.set_defaults(func=command_man_install)
    man_print_parser = man_subparsers.add_parser("print", help="Print one man page.")
    man_print_parser.add_argument(
        "page", choices=tuple(name.removesuffix(".1") for name in MANPAGE_NAMES)
    )
    man_print_parser.set_defaults(func=command_man_print)

    return parser


def advanced_help(text: str, show_advanced: bool) -> str:
    return text if show_advanced else argparse.SUPPRESS


def add_workspace_override_args(parser: argparse.ArgumentParser, show_advanced: bool) -> None:
    parser.add_argument(
        "--store-root", help=advanced_help("Override config store_root.", show_advanced)
    )
    parser.add_argument(
        "--manifest", help=advanced_help("Override config manifest path.", show_advanced)
    )
    parser.add_argument(
        "--config",
        default=DEFAULT_CONFIG_PATH.as_posix(),
        help=advanced_help("Workspace config path.", show_advanced),
    )


def add_scan_args(parser: argparse.ArgumentParser, show_advanced: bool) -> None:
    parser.add_argument(
        "--home", help=advanced_help("Override configured home directory.", show_advanced)
    )
    parser.add_argument(
        "--system-root", help=advanced_help("Override configured system root.", show_advanced)
    )
    parser.add_argument(
        "--max-text-bytes",
        type=parse_size,
        help=advanced_help("Override text size limit.", show_advanced),
    )
    parser.add_argument(
        "--max-binary-bytes",
        type=parse_size,
        help=advanced_help("Override binary size limit.", show_advanced),
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help=advanced_help("Also print unchanged files.", show_advanced),
    )
    parser.add_argument(
        "--compare-strategy",
        choices=("content", "hash", "full-bytes"),
        help=advanced_help("Change detection strategy.", show_advanced),
    )


def add_manifest_args(parser: argparse.ArgumentParser, show_advanced: bool) -> None:
    add_scan_args(parser, show_advanced)
    parser.add_argument(
        "--mode-source",
        choices=("repo", "system"),
        default="repo",
        help=advanced_help("Use repo or system modes.", show_advanced),
    )
    parser.add_argument(
        "--no-kind",
        action="store_true",
        help=advanced_help("Omit kind fields where possible.", show_advanced),
    )
    parser.add_argument("--output", help=advanced_help("Manifest output path.", show_advanced))


def add_bundle_args(parser: argparse.ArgumentParser, show_advanced: bool) -> None:
    parser.add_argument("--name", help=advanced_help("Archive file name.", show_advanced))
    parser.add_argument(
        "--gzip",
        action="store_true",
        help=advanced_help("Use gzip instead of zstd.", show_advanced),
    )
    parser.add_argument(
        "--configs-only",
        action="store_true",
        help=advanced_help("Exclude tool metadata.", show_advanced),
    )
    parser.add_argument(
        "--output-dir", help=advanced_help("Bundle output directory.", show_advanced)
    )
    parser.add_argument(
        "--max-entry-bytes",
        type=parse_size,
        help=advanced_help("Override bundle entry size limit.", show_advanced),
    )


def add_git_bundle_args(parser: argparse.ArgumentParser, show_advanced: bool) -> None:
    parser.add_argument("--name", help=advanced_help("Bundle file name.", show_advanced))
    parser.add_argument(
        "--output-dir", help=advanced_help("Bundle output directory.", show_advanced)
    )
    parser.add_argument(
        "--git-ref",
        action="append",
        default=[],
        help=advanced_help("Git ref to include. Repeatable.", show_advanced),
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help=advanced_help("Bundle committed history from a dirty worktree.", show_advanced),
    )


def workspace_for_args(args: argparse.Namespace) -> Path:
    start = Path(args.workspace).expanduser().resolve() if args.workspace else Path.cwd()
    return find_repo_root(start)


def config_path_for_args(args: argparse.Namespace) -> Path:
    config_path = Path(args.config)
    if config_path.is_absolute() or ".." in config_path.parts:
        raise ValueError("config path must be relative to the workspace")
    return config_path


def runtime(
    args: argparse.Namespace,
) -> tuple[Path, WorkspaceConfig, StoreLayout, Path, Path, Limits, Path]:
    repo = workspace_for_args(args)
    config = load_workspace_config(repo, config_path_for_args(args))
    store_root = Path(args.store_root) if getattr(args, "store_root", None) else config.store_root
    manifest_path = Path(args.manifest) if getattr(args, "manifest", None) else config.manifest
    if manifest_path.is_absolute() or ".." in manifest_path.parts:
        raise ValueError("manifest path must be relative to the workspace")
    layout = StoreLayout.from_user_input(store_root)
    home = (
        resolve_config_path(Path(args.home), base=repo)
        if getattr(args, "home", None)
        else resolve_config_path(config.home, base=repo)
    )
    system_root = (
        resolve_config_path(Path(args.system_root), base=repo)
        if getattr(args, "system_root", None)
        else resolve_config_path(config.system_root, base=repo)
    )
    limits = Limits(
        max_text_bytes=getattr(args, "max_text_bytes", None) or config.limits.max_text_bytes,
        max_binary_bytes=getattr(args, "max_binary_bytes", None)
        or config.limits.max_binary_bytes,
    )
    return repo, config, layout, home, system_root, limits, manifest_path


def command_init(args: argparse.Namespace) -> int:
    workspace = Path(args.path or args.workspace or ".").expanduser().resolve()
    store_root = Path(args.store_root) if getattr(args, "store_root", None) else DEFAULT_STORE_ROOT
    manifest_path = (
        Path(args.manifest) if getattr(args, "manifest", None) else DEFAULT_MANIFEST_PATH
    )
    layout = StoreLayout.from_user_input(store_root)
    if manifest_path.is_absolute() or ".." in manifest_path.parts:
        raise ValueError("manifest path must be relative to the workspace")

    workspace.mkdir(parents=True, exist_ok=True)
    if not (workspace / ".git").exists():
        git_bytes(workspace, ["init"])
    (workspace / layout.store_root).mkdir(parents=True, exist_ok=True)
    (workspace / DEFAULT_BUNDLE_OUTPUT_DIR).mkdir(parents=True, exist_ok=True)
    (workspace / DEFAULT_MODULE_DEFINITIONS_ROOT).mkdir(parents=True, exist_ok=True)
    write_init_file(workspace / ".gitignore", "/bundles/\n")
    write_init_file(workspace / DEFAULT_CONFIG_PATH, default_config_text())
    write_init_file(
        workspace / manifest_path,
        "\n".join(
            [
                "#:schema ./schemas/managed-files.schema.json",
                "# Declarative map of managed config paths.",
                "# Add [root], [user], and [modules] entries as needed.",
                "",
            ]
        ),
    )

    print(f"Workspace initialized: {workspace}")
    print(f"Config:                 {workspace / DEFAULT_CONFIG_PATH}")
    print(f"Config mirror:          {workspace / layout.store_root}")
    print(f"Manifest:               {workspace / manifest_path}")
    for path in write_workspace_schemas(workspace):
        print(f"Schema:                 {path}")
    return 0


def write_init_file(path: Path, content: str) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def command_status(args: argparse.Namespace) -> int:
    repo, _config, layout, home, system_root, limits, manifest_path = runtime(args)
    output = Output(color=cast_color_mode(getattr(args, "color", "auto")))
    results = scan_for_args(args, repo, layout, home, system_root, limits, manifest_path)
    print_scan_results(results, verbose=args.verbose, output=output)
    if any(result.is_problem for result in results):
        return 2
    if any(result.is_change for result in results):
        return 1
    return 0


def command_diff(args: argparse.Namespace) -> int:
    repo, _config, layout, home, system_root, limits, manifest_path = runtime(args)
    results = scan_for_args(args, repo, layout, home, system_root, limits, manifest_path)
    changes = [result for result in results if result.is_change]
    print_scan_diffs(repo, changes, use_delta=args.delta)
    if any(result.is_problem for result in results):
        return 2
    if changes:
        return 1
    return 0


def command_pull(args: argparse.Namespace) -> int:
    repo, _config, layout, home, system_root, limits, manifest_path = runtime(args)
    output = Output(color=cast_color_mode(getattr(args, "color", "auto")))
    tracked = load_inventory_files(
        repo,
        layout,
        manifest_path,
        home=home,
        system_root=system_root,
        include_directory_sources=True,
    )
    results = scan_tracked_files(
        repo,
        tracked,
        home=home,
        system_root=system_root,
        limits=limits,
        dirty_paths=dirty_tracked_paths(repo),
        compare_strategy=compare_strategy_for_args(args),
    )
    print_scan_results(results, verbose=args.verbose, output=output)
    problems = [result for result in results if result.is_problem]
    changes = [result for result in results if result.is_change]
    if not changes:
        return 2 if problems else 0
    if args.dry_run:
        return 2 if problems else 1

    refreshed_dirty = dirty_tracked_paths(repo)
    changed_paths = {result.tracked.repo_path for result in changes}
    newly_dirty = sorted(changed_paths & refreshed_dirty)
    if newly_dirty:
        for path in newly_dirty:
            print(f"DIRTY-BEFORE-WRITE {path.as_posix()}", file=sys.stderr)
        print("Pull blocked: repo target changed after the scan.", file=sys.stderr)
        return 2

    if problems:
        print(
            "Partial pull: skipping safety/read problem(s) and applying safe changes only.",
            file=sys.stderr,
        )
    write_results = [write_scan_result(repo, result) for result in changes]
    for result in write_results:
        detail = f" ({result.detail})" if result.detail else ""
        print(f"{result.status.value.upper():>24} {result.tracked.repo_path.as_posix()}{detail}")
    if problems or any(result.status.is_write_failure for result in write_results):
        return 2
    return 0


def command_install(args: argparse.Namespace) -> int:
    repo, _config, layout, home, system_root, limits, manifest_path = runtime(args)
    output = Output(color=cast_color_mode(getattr(args, "color", "auto")))
    permission_mode = cast_permission_mode(args.permission_mode)
    tracked = load_inventory_files(repo, layout, manifest_path)
    directories = load_inventory_directories(repo, layout, manifest_path)
    tracked, directories = apply_permission_lock(
        tracked,
        directories,
        load_permission_lock(repo),
    )
    directory_results = plan_directory_install(
        directories,
        home=home,
        system_root=system_root,
        permission_mode=permission_mode,
    )
    results = plan_install(
        repo,
        tracked,
        home=home,
        system_root=system_root,
        limits=limits,
        overwrite=True,
        create_parents=True,
        compare_strategy=compare_strategy_for_args(args),
        permission_mode=permission_mode,
    )
    print_directory_install_results(directory_results, verbose=args.verbose, output=output)
    print_install_results(results, verbose=args.verbose, output=output)
    problems = [result for result in [*directory_results, *results] if result.is_problem]
    changes = [result for result in [*directory_results, *results] if result.is_change]
    file_changes = [result for result in results if result.is_change]
    if problems:
        print("Install blocked: resolve safety/read problem(s) first.", file=sys.stderr)
        return 2
    if args.dry_run or not changes:
        return 1 if changes else 0
    if not args.no_backup:
        backup_results = create_preflight_backups(
            plan_backups(file_changes, resolve_backup_dir(repo, args.backup_dir))
        )
        for backup_result in backup_results:
            if backup_result.ok:
                print(f"BACKED-UP {backup_result.destination_path} -> {backup_result.backup_path}")
            else:
                detail = (
                    f"BACKUP-FAILED {backup_result.destination_path} -> "
                    f"{backup_result.backup_path} ({backup_result.detail})"
                )
                print(
                    detail,
                    file=sys.stderr,
                )
        if any(not result.ok for result in backup_results):
            print(
                "Install blocked: preflight backup failed; no files were written.", file=sys.stderr
            )
            return 2
    directory_write_results = apply_directory_install(
        directory_results,
        permission_mode=permission_mode,
    )
    write_results = apply_install(
        results,
        interactive=args.interactive,
        permission_mode=permission_mode,
    )
    print_directory_install_results(directory_write_results, verbose=True, output=output)
    print_install_results(write_results, verbose=True, output=output)
    if any(result.is_problem for result in [*directory_write_results, *write_results]):
        return 2
    return 0


def command_script(args: argparse.Namespace) -> int:
    repo, _config, layout, home, system_root, _limits, manifest_path = runtime(args)
    permission_mode = cast_permission_mode(args.permission_mode)
    script_path = resolve_script_path(repo, args.path)
    repo_root_relative_to_script = (
        None if script_path is None else Path(os.path.relpath(repo, script_path.parent))
    )
    tracked = load_inventory_files(repo, layout, manifest_path)
    directories = load_inventory_directories(repo, layout, manifest_path)
    tracked, directories = apply_permission_lock(
        tracked,
        directories,
        load_permission_lock(repo),
    )
    directory_results = [
        DirectoryInstallResult(
            tracked=item,
            destination_path=mapped_system_path(item.managed_path, home, system_root),
            status=InstallStatus.WOULD_CREATE,
            target_mode=item.install_mode,
        )
        for item in directories
    ]
    results = [
        InstallResult(
            tracked=item,
            destination_path=mapped_system_path(item.managed_path, home, system_root),
            status=InstallStatus.WOULD_UPDATE
            if mapped_system_path(item.managed_path, home, system_root).exists()
            else InstallStatus.WOULD_CREATE,
        )
        for item in tracked
    ]
    backup_dir = None if args.no_backup else resolve_backup_dir(repo, args.backup_dir)
    script = generate_install_script(
        results,
        directory_results,
        repo=repo,
        backup_dir=backup_dir,
        create_parents=True,
        include_backups=not args.no_backup,
        permission_mode=permission_mode,
        portable_repo_root=script_path is None,
        repo_root_relative_to_script=repo_root_relative_to_script,
        backup_root_relative_to_repo=relative_to_repo_or_none(repo, backup_dir),
    )
    write_or_print_script(repo, args.path, script)
    return 0


def command_bundle(args: argparse.Namespace) -> int:
    repo, config, layout, home, system_root, _limits, manifest_path = runtime(args)
    output_dir = resolve_workspace_relative_path(repo, args.output_dir, config.bundle.output_dir)
    copy_to = Path(args.destination).expanduser().resolve() if args.destination else None
    compression = TarCompression.GZIP if args.gzip else config.bundle.compression
    max_entry_bytes = args.max_entry_bytes or config.max_bundle_entry_bytes
    tracked = load_inventory_files(repo, layout, manifest_path)
    bundle_path, copied_path, problems = create_tar_bundle(
        repo,
        tracked,
        output_dir=output_dir,
        archive_name=args.name,
        copy_to=copy_to,
        include_tools=config.bundle.include_tools and not args.configs_only,
        home=home,
        system_root=system_root,
        compression=compression,
        max_entry_bytes=max_entry_bytes,
    )
    return print_bundle_result(bundle_path, copied_path, problems)


def command_git_bundle(args: argparse.Namespace) -> int:
    repo, config, _layout, _home, _system_root, _limits, _manifest_path = runtime(args)
    output_dir = resolve_workspace_relative_path(repo, args.output_dir, config.bundle.output_dir)
    copy_to = Path(args.destination).expanduser().resolve() if args.destination else None
    mode = GitBundleMode.REFS if args.git_ref else GitBundleMode.ALL
    bundle_path, copied_path, problems = create_git_bundle(
        repo,
        output_dir=output_dir,
        bundle_name=args.name,
        copy_to=copy_to,
        mode=mode,
        refs=args.git_ref,
        allow_dirty=args.allow_dirty,
    )
    return print_bundle_result(bundle_path, copied_path, problems)


def command_manifest(args: argparse.Namespace) -> int:
    repo, _config, layout, home, system_root, _limits, manifest_path = runtime(args)
    text = manifest_refresh_text(
        repo,
        layout,
        manifest_path,
        home=home,
        system_root=system_root,
        mode_source=cast_mode_source(args.mode_source),
        include_kind=not args.no_kind,
    )
    result = print_or_write(
        repo, args.output or manifest_path.as_posix(), text, dry_run=args.dry_run, label="Manifest"
    )
    if result == 0 and not args.dry_run:
        write_module_lock_if_needed(repo, layout, manifest_path)
    return result


def command_manifest_add(args: argparse.Namespace) -> int:
    repo, _config, layout, home, system_root, _limits, manifest_path = runtime(args)
    text = manifest_add_text(
        repo,
        layout,
        manifest_path,
        home=home,
        system_root=system_root,
        mode_source=cast_mode_source(args.mode_source),
        include_kind=not args.no_kind,
    )
    result = print_or_write(
        repo, args.output or manifest_path.as_posix(), text, dry_run=args.dry_run, label="Manifest"
    )
    if result == 0 and not args.dry_run:
        write_module_lock_if_needed(repo, layout, manifest_path)
    return result


def command_manifest_regenerate(args: argparse.Namespace) -> int:
    repo, _config, layout, home, system_root, _limits, manifest_path = runtime(args)
    text = manifest_regenerate_text(
        repo,
        layout,
        home=home,
        system_root=system_root,
        mode_source=cast_mode_source(args.mode_source),
        include_kind=not args.no_kind,
    )
    print(
        "Regenerating manifest from repo inventory; existing grouping may change.", file=sys.stderr
    )
    return print_or_write(
        repo, args.output or manifest_path.as_posix(), text, dry_run=args.dry_run, label="Manifest"
    )


def command_manifest_fmt(args: argparse.Namespace) -> int:
    repo, _config, layout, home, system_root, _limits, manifest_path = runtime(args)
    text = manifest_format_text(
        repo,
        layout,
        manifest_path,
        home=home,
        system_root=system_root,
        mode_source=cast_mode_source(args.mode_source),
        include_kind=not args.no_kind,
    )
    result = print_or_write(
        repo, args.output or manifest_path.as_posix(), text, dry_run=args.dry_run, label="Manifest"
    )
    if result == 0 and not args.dry_run:
        write_module_lock_if_needed(repo, layout, manifest_path)
    return result


def command_manifest_check(args: argparse.Namespace) -> int:
    repo, _config, layout, _home, _system_root, _limits, manifest_path = runtime(args)
    diagnostics = validate_manifest(repo, layout, manifest_path)
    for diagnostic in diagnostics:
        print(f"{diagnostic.severity.value.upper()} {diagnostic.message}")
    if any(item.severity is ManifestSeverity.ERROR for item in diagnostics):
        return 2
    warnings = [item for item in diagnostics if item.severity is ManifestSeverity.WARNING]
    print(f"Summary: manifest valid, {len(warnings)} warning(s).")
    return 0


def command_schemas(args: argparse.Namespace) -> int:
    repo = workspace_for_args(args)
    if args.print_schema is not None:
        print(schema_text(args.print_schema, repo=repo), end="")
        return 0
    for path in write_workspace_schemas(repo):
        print(f"Schema written: {path}")
    return 0


def command_permissions(args: argparse.Namespace) -> int:
    repo, _config, layout, home, system_root, _limits, manifest_path = runtime(args)
    output_path = Path(args.output) if args.output else DEFAULT_PERMISSIONS_PATH
    if output_path.is_absolute() or ".." in output_path.parts:
        raise ValueError("permissions output path must be relative to the workspace")
    tracked = load_inventory_files(repo, layout, manifest_path)
    directories = load_inventory_directories(repo, layout, manifest_path)
    text = generate_permissions_text(
        repo,
        tracked,
        directories,
        source="live",
        home=home,
        system_root=system_root,
    )
    return print_or_write(
        repo, output_path.as_posix(), text, dry_run=args.dry_run, label="Permissions"
    )


def command_modules_new(args: argparse.Namespace) -> int:
    repo = workspace_for_args(args)
    kind = args.kind
    if not re.fullmatch(r"[A-Za-z0-9_-]+", kind):
        raise ValueError("module kind must contain only letters, numbers, '-' or '_'")
    files = [Path(value) for value in args.file]
    directories = [Path(value) for value in args.directory]
    if not files and not directories:
        raise ValueError("modules new requires at least one --file or --directory")
    for path in [*files, *directories]:
        if path.is_absolute() or ".." in path.parts or not path.parts:
            raise ValueError(f"managed path is unsafe: {path.as_posix()}")
    destination = repo / DEFAULT_MODULE_DEFINITIONS_ROOT / f"{kind}.toml"
    if destination.exists():
        raise ValueError(f"module already exists: {destination.relative_to(repo).as_posix()}")
    lines = [
        "#:schema ../schemas/module-definition.schema.json",
        "version = 1",
        f"kind = {format_toml_string(kind)}",
        f"description = {format_toml_string(f'{kind} configuration.')}",
        "",
        "[options]",
        'enabled = { type = "boolean", default = true }',
        "",
    ]
    for path in files:
        lines.extend(
            [
                "[[files]]",
                f"path = {format_toml_string(path.as_posix())}",
                'option = "enabled"',
                'kind = "text"',
                "",
            ]
        )
    for path in directories:
        lines.extend(
            [
                "[[directories]]",
                f"path = {format_toml_string(path.as_posix())}",
                'option = "enabled"',
                "",
            ]
        )
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text("\n".join(lines), encoding="utf-8")
    print(f"Module written: {destination}")
    return 0


def command_modules_list(args: argparse.Namespace) -> int:
    repo = workspace_for_args(args)
    definitions = load_module_definitions(repo)
    for definition in definitions.values():
        detail = f" - {definition.description}" if definition.description else ""
        print(f"{definition.kind}{detail}")
    return 0


def command_modules_show(args: argparse.Namespace) -> int:
    repo = workspace_for_args(args)
    definition = load_module_definitions(repo).get(args.kind)
    if definition is None:
        raise ValueError(f"unknown module kind: {args.kind}")

    print(f"Module: {definition.kind}")
    if definition.description:
        print(f"Description: {definition.description}")
    print(f"Source: {definition.source}")
    if definition.options:
        print("Options:")
        for name in sorted(definition.options):
            option = definition.options[name]
            print(
                f"  {name}: {option.type}, default={format_module_option_value(option.default)}"
            )
            for kind, path in module_paths_for_option(definition, name):
                print(f"    {kind} {path.path.as_posix()}")
    else:
        print("Options: none")
    print("Paths:")
    for path in definition.files:
        option = f" option={path.option}" if path.option else ""
        print(f"  file {path.path.as_posix()}{option}")
    for path in definition.directories:
        option = f" option={path.option}" if path.option else ""
        print(f"  directory {path.path.as_posix()}{option}")
    return 0


def command_modules_suggest(args: argparse.Namespace) -> int:
    repo, _config, layout, _home, _system_root, _limits, manifest_path = runtime(args)
    from easy_config_manager.manifest import load_manifest_declared_entries_with_modules

    files, directories, modules = load_manifest_declared_entries_with_modules(
        repo,
        layout,
        manifest_path,
    )
    suggestions = suggest_module_coverage(
        repo=repo,
        file_declarations=files,
        directory_declarations=directories,
        module_declarations=modules,
    )
    if not suggestions:
        print("No module coverage suggestions.")
        return 0

    for suggestion_index, suggestion in enumerate(suggestions):
        if suggestion_index:
            print()
        detail = f" - {suggestion.description}" if suggestion.description else ""
        print(f"{suggestion.kind}{detail}")
        print("Suggested manifest entry:")
        print("[modules]")
        if suggestion.enabled_options:
            options = ", ".join(f"{option} = true" for option in suggestion.enabled_options)
            print(f"{suggestion.kind} = {{ {options} }}")
        else:
            print(f"{suggestion.kind} = true")
        print("Covers:")
        for path in suggestion.paths:
            print(f"  {path.as_posix()}")
    return 1


def command_modules_optimize(args: argparse.Namespace) -> int:
    repo, _config, layout, home, system_root, _limits, manifest_path = runtime(args)
    text = manifest_optimize_modules_text(
        repo,
        layout,
        manifest_path,
        home=home,
        system_root=system_root,
        mode_source=cast_mode_source(args.mode_source),
        include_kind=not args.no_kind,
    )
    result = print_or_write(
        repo, args.output or manifest_path.as_posix(), text, dry_run=args.dry_run, label="Manifest"
    )
    if result == 0 and not args.dry_run:
        write_module_lock_if_needed(repo, layout, manifest_path)
    return result


def module_paths_for_option(
    definition: ModuleDefinition,
    option_name: str,
) -> list[tuple[str, ModulePathDefinition]]:
    paths: list[tuple[str, ModulePathDefinition]] = []
    paths.extend(("file", path) for path in definition.files if path.option == option_name)
    paths.extend(
        ("directory", path) for path in definition.directories if path.option == option_name
    )
    return paths


def format_module_option_value(value: bool | str | int) -> str:
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, str):
        return format_toml_string(value)
    return str(value)


def command_man_install(args: argparse.Namespace) -> int:
    destination = default_man_dir() if args.directory is None else Path(args.directory).expanduser()
    for path in install_manpages(destination):
        print(f"Man page installed: {path}")
    return 0


def command_man_print(args: argparse.Namespace) -> int:
    print(read_manpage(f"{args.page}.1"), end="")
    return 0


def scan_for_args(
    args: argparse.Namespace,
    repo: Path,
    layout: StoreLayout,
    home: Path,
    system_root: Path,
    limits: Limits,
    manifest_path: Path,
) -> list[ScanResult]:
    tracked = load_inventory_files(
        repo,
        layout,
        manifest_path,
        home=home,
        system_root=system_root,
        include_directory_sources=True,
    )
    return scan_tracked_files(
        repo,
        tracked,
        home=home,
        system_root=system_root,
        limits=limits,
        compare_strategy=compare_strategy_for_args(args),
    )


def compare_strategy_for_args(args: argparse.Namespace) -> CompareStrategy:
    return cast_compare_strategy(args.compare_strategy or "content")


def print_scan_diffs(repo: Path, changes: Sequence[object], *, use_delta: bool) -> None:
    options = DiffOptions(use_delta=use_delta)
    for change in changes:
        text = render_scan_diff(repo, change, options)  # type: ignore[arg-type]
        if text:
            print(text, end="" if text.endswith("\n") else "\n")


def print_bundle_result(bundle_path: Path, copied_path: Path | None, problems: list[str]) -> int:
    if problems:
        for problem in problems:
            print(f"BUNDLE-PROBLEM {problem}", file=sys.stderr)
        return 2
    print(f"Bundle written: {bundle_path}")
    if copied_path is not None:
        print(f"Bundle copied:  {copied_path}")
    return 0


def print_or_write(repo: Path, output: str, text: str, *, dry_run: bool, label: str) -> int:
    if dry_run:
        print(text, end="")
        return 0
    output_path = Path(output)
    if output_path.is_absolute() or ".." in output_path.parts:
        raise ValueError(f"{label.lower()} output path must be relative to the workspace")
    destination = repo / output_path
    if path_text_matches(destination, text):
        print(f"{label} unchanged: {destination}")
        return 0
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text, encoding="utf-8")
    print(f"{label} written: {destination}")
    return 0


def write_module_lock_if_needed(repo: Path, layout: StoreLayout, manifest_path: Path) -> None:
    from easy_config_manager.manifest import load_manifest_entries_with_modules

    _files, _directories, modules = load_manifest_entries_with_modules(repo, layout, manifest_path)
    if not modules:
        return
    destination = repo / "managed-modules.lock.toml"
    text = generated_module_lock_text(modules, layout, repo=repo)
    if path_text_matches(destination, text):
        print(f"Module lock unchanged: {destination}")
        return
    destination.write_text(text, encoding="utf-8")
    print(f"Module lock written: {destination}")


def path_text_matches(path: Path, text: str) -> bool:
    try:
        return path.read_text(encoding="utf-8") == text
    except FileNotFoundError:
        return False
    except OSError:
        return False


def resolve_workspace_relative_path(repo: Path, value: str | None, default: Path) -> Path:
    path = Path(value).expanduser() if value is not None else default
    if path.is_absolute():
        return path.resolve()
    return (repo / path).resolve()


def resolve_backup_dir(repo: Path, value: str | None) -> Path:
    if value is None:
        return default_backup_dir(repo)
    path = Path(value).expanduser()
    if path.is_absolute():
        return path
    return repo / path


def write_or_print_script(repo: Path, destination: str, script: str) -> None:
    if destination == "-":
        print(script, end="" if script.endswith("\n") else "\n")
        return
    path = Path(destination).expanduser()
    if not path.is_absolute():
        path = repo / path
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(script, encoding="utf-8")
    path.chmod(0o755)
    print(f"Install script written: {path}")


def resolve_script_path(repo: Path, destination: str) -> Path | None:
    if destination == "-":
        return None
    path = Path(destination).expanduser()
    if not path.is_absolute():
        path = repo / path
    return path


def relative_to_repo_or_none(repo: Path, path: Path | None) -> Path | None:
    if path is None:
        return None
    try:
        return path.relative_to(repo)
    except ValueError:
        return None


def cast_mode_source(value: str) -> ModeSource:
    if value == "repo" or value == "system":
        return value
    raise ValueError(f"unsupported mode source: {value}")
