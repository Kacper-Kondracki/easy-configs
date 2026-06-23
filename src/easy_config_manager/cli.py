from __future__ import annotations

import argparse
import sys
from collections.abc import Sequence
from pathlib import Path

from easy_config_manager.bundle import create_git_bundle, create_tar_bundle
from easy_config_manager.git import GitError, dirty_tracked_paths, find_repo_root, git_bytes
from easy_config_manager.install import apply_install, plan_install, print_install_results
from easy_config_manager.inventory import load_inventory_files
from easy_config_manager.io_safety import parse_size
from easy_config_manager.manifest import (
    ModeSource,
    generate_manifest_declarations_text,
    generate_manifest_text,
    load_manifest_entries,
    manifest_exists,
)
from easy_config_manager.manpages import (
    MANPAGE_NAMES,
    default_man_dir,
    install_manpages,
    read_manpage,
)
from easy_config_manager.model import (
    DEFAULT_MANIFEST_PATH,
    DEFAULT_MAX_BINARY_BYTES,
    DEFAULT_MAX_BUNDLE_ENTRY_BYTES,
    DEFAULT_MAX_TEXT_BYTES,
    DEFAULT_STORE_ROOT,
    GitBundleMode,
    Limits,
    StoreLayout,
    TarCompression,
)
from easy_config_manager.scan import print_scan_results, scan_tracked_files, write_scan_result


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)
    try:
        return int(args.func(args))
    except (GitError, ValueError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2


def bundle_main(argv: Sequence[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="easy-configs-bundle",
        description="Create a tar or git bundle suitable for copying to a network drive.",
    )
    parser.add_argument(
        "--repo",
        help="Workspace repository path. Defaults to the current git worktree.",
    )
    parser.add_argument(
        "--store-root",
        default=DEFAULT_STORE_ROOT.as_posix(),
        help="Repo-relative directory containing etc/, usr/, and user/. Default: files.",
    )
    parser.add_argument(
        "--manifest",
        default=DEFAULT_MANIFEST_PATH.as_posix(),
        help="Repo-relative declarative file map. Default: managed-files.toml.",
    )
    add_bundle_args(parser)
    args = parser.parse_args(argv)
    try:
        return command_bundle(args)
    except (GitError, ValueError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return 2


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Safely check, pull, install, and bundle tracked local config files.",
    )
    parser.add_argument(
        "--repo",
        help="Workspace repository path. Defaults to the current git worktree.",
    )
    parser.add_argument(
        "--store-root",
        default=DEFAULT_STORE_ROOT.as_posix(),
        help="Repo-relative directory containing etc/, usr/, and user/. Default: files.",
    )
    parser.add_argument(
        "--manifest",
        default=DEFAULT_MANIFEST_PATH.as_posix(),
        help="Repo-relative declarative file map. Default: managed-files.toml.",
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    init_parser = subparsers.add_parser(
        "init",
        help="Create a config-tracking workspace and initialize it as a Git repo.",
    )
    init_parser.add_argument(
        "path",
        nargs="?",
        help="Workspace directory to initialize. Defaults to . or --repo when provided.",
    )
    init_parser.set_defaults(func=command_init)

    check_parser = subparsers.add_parser(
        "check",
        help="Compare tracked repo files with their live system paths.",
    )
    add_scan_args(check_parser)
    check_parser.set_defaults(func=command_check)

    pull_parser = subparsers.add_parser(
        "pull",
        help="Preview or copy changed live system files into the repo mirror.",
    )
    add_scan_args(pull_parser)
    pull_parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually copy changed files. Without this, pull is a dry run.",
    )
    pull_parser.add_argument(
        "--allow-partial",
        action="store_true",
        help=(
            "With --apply, update safe changed files even when unrelated paths "
            "are missing, unreadable, too large, or otherwise skipped."
        ),
    )
    pull_parser.set_defaults(func=command_pull)

    install_parser = subparsers.add_parser(
        "install",
        help="Preview or install the repo mirror back onto the live system.",
    )
    add_scan_args(install_parser)
    install_parser.add_argument(
        "--apply",
        action="store_true",
        help="Actually write system files. Without this, install is a dry run.",
    )
    install_parser.add_argument(
        "--overwrite",
        action="store_true",
        help="Allow replacing an existing live file whose content differs.",
    )
    install_parser.add_argument(
        "--create-parents",
        action="store_true",
        help="Allow creating missing destination parent directories during --apply.",
    )
    install_parser.add_argument(
        "--interactive",
        action="store_true",
        help="Ask before each write when used with --apply.",
    )
    install_parser.set_defaults(func=command_install)

    manifest_parser = subparsers.add_parser(
        "manifest",
        help="Generate a declarative managed-files.toml map from the current inventory.",
    )
    add_scan_args(manifest_parser)
    manifest_parser.add_argument(
        "--output",
        default=DEFAULT_MANIFEST_PATH.as_posix(),
        help="Repo-relative manifest path to write with --write. Default: managed-files.toml.",
    )
    manifest_parser.add_argument(
        "--write",
        action="store_true",
        help="Write the generated manifest. Without this, print to stdout.",
    )
    manifest_parser.add_argument(
        "--mode-source",
        choices=("repo", "system"),
        default="repo",
        help="Use repo file modes or live system modes in the generated manifest.",
    )
    manifest_parser.add_argument(
        "--no-kind",
        action="store_true",
        help="Omit all kind fields. Entries without kind are treated as text.",
    )
    manifest_parser.set_defaults(func=command_manifest)

    man_parser = subparsers.add_parser(
        "man",
        help="Print or install bundled manual pages.",
    )
    man_parser.add_argument(
        "--install",
        nargs="?",
        const="",
        metavar="DIR",
        help="Install man pages into DIR. Defaults to ~/.local/share/man/man1.",
    )
    man_parser.add_argument(
        "--print",
        choices=tuple(name.removesuffix(".1") for name in MANPAGE_NAMES),
        dest="print_page",
        help="Print one bundled man page to stdout.",
    )
    man_parser.set_defaults(func=command_man)

    bundle_parser = subparsers.add_parser(
        "bundle",
        help="Create a tar or git bundle suitable for copying to a network drive.",
    )
    add_bundle_args(bundle_parser)
    bundle_parser.set_defaults(func=command_bundle)

    return parser


def add_bundle_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--format",
        choices=("tar", "git"),
        default="tar",
        help="Bundle format. tar includes the current file tree; git stores committed history.",
    )
    parser.add_argument(
        "--output-dir",
        help="Where to write the archive. Relative paths are workspace-relative. Default: bundles.",
    )
    parser.add_argument(
        "--compression",
        choices=("gzip", "zstd"),
        default=TarCompression.GZIP.value,
        help="Compression for tar bundles. Default: gzip.",
    )
    parser.add_argument(
        "--copy-to",
        help="Optional directory, such as a mounted network drive, to copy the archive to.",
    )
    parser.add_argument(
        "--name",
        help="Archive file name. A suitable suffix is appended when omitted.",
    )
    parser.add_argument(
        "--max-entry-bytes",
        type=parse_size,
        default=DEFAULT_MAX_BUNDLE_ENTRY_BYTES,
        help="For tar bundles, refuse any single file larger than this. Default: 10MiB.",
    )
    parser.add_argument(
        "--no-include-tools",
        action="store_true",
        help="For tar bundles, include only managed config files.",
    )
    parser.add_argument(
        "--git-ref",
        action="append",
        default=[],
        help="For git bundles, include this ref. Repeatable. Defaults to --all.",
    )
    parser.add_argument(
        "--allow-dirty",
        action="store_true",
        help="For git bundles, allow bundling committed history even when the worktree is dirty.",
    )


def add_scan_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--home",
        default=str(Path.home()),
        help="Home directory used for managed paths under user/. Defaults to your home.",
    )
    parser.add_argument(
        "--system-root",
        default="/",
        help="System root used for managed paths under etc/ and usr/. Defaults to /.",
    )
    parser.add_argument(
        "--max-text-bytes",
        type=parse_size,
        default=DEFAULT_MAX_TEXT_BYTES,
        help="Refuse text files larger than this. Default: 2MiB.",
    )
    parser.add_argument(
        "--max-binary-bytes",
        type=parse_size,
        default=DEFAULT_MAX_BINARY_BYTES,
        help="Refuse binary files larger than this. Default: 5MiB.",
    )
    parser.add_argument(
        "--verbose",
        action="store_true",
        help="Also print unchanged files.",
    )


def resolve_repo_and_layout(args: argparse.Namespace) -> tuple[Path, StoreLayout]:
    start = Path(args.repo).expanduser().resolve() if args.repo else Path.cwd()
    repo = find_repo_root(start)
    return repo, StoreLayout.from_user_input(args.store_root)


def resolve_workspace_relative_path(repo: Path, value: str | None, default: Path) -> Path:
    path = Path(value).expanduser() if value is not None else default
    if path.is_absolute():
        return path.resolve()
    return (repo / path).resolve()


def resolve_manifest_path(repo: Path, args: argparse.Namespace) -> Path:
    manifest_path = Path(args.manifest)
    if manifest_path.is_absolute() or ".." in manifest_path.parts:
        raise ValueError("manifest path must be relative to the repository")
    return manifest_path


def resolve_scan_args(
    args: argparse.Namespace,
) -> tuple[Path, StoreLayout, Path, Path, Limits, Path]:
    repo, layout = resolve_repo_and_layout(args)
    home = Path(args.home).expanduser().resolve()
    system_root = Path(args.system_root).expanduser().resolve()
    limits = Limits(args.max_text_bytes, args.max_binary_bytes)
    manifest_path = resolve_manifest_path(repo, args)
    return repo, layout, home, system_root, limits, manifest_path


def command_check(args: argparse.Namespace) -> int:
    repo, layout, home, system_root, limits, manifest_path = resolve_scan_args(args)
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
    )
    print_scan_results(results, verbose=args.verbose)

    if any(result.is_problem for result in results):
        return 2
    if any(result.is_change for result in results):
        return 1
    return 0


def command_init(args: argparse.Namespace) -> int:
    target_input = args.path or args.repo or "."
    workspace = Path(target_input).expanduser().resolve()
    layout = StoreLayout.from_user_input(args.store_root)
    manifest_path = Path(args.manifest)
    if manifest_path.is_absolute() or ".." in manifest_path.parts:
        raise ValueError("manifest path must be relative to the workspace")

    workspace.mkdir(parents=True, exist_ok=True)
    git_dir = workspace / ".git"
    if not git_dir.exists():
        git_bytes(workspace, ["init"])

    (workspace / layout.store_root).mkdir(parents=True, exist_ok=True)
    (workspace / "bundles").mkdir(parents=True, exist_ok=True)
    write_init_file(
        workspace / ".gitignore",
        "/bundles/\n",
    )
    write_init_file(
        workspace / manifest_path,
        "\n".join(
            [
                "# Declarative map of managed config paths.",
                "# mode = \"0644\" and kind = \"text\" are implicit.",
                "# Add [[root.files]], [[user.files]], [[root.directories]],",
                "# or [[user.directories]] entries as needed.",
                "",
            ]
        ),
    )

    print(f"Workspace initialized: {workspace}")
    print(f"Config mirror:          {workspace / layout.store_root}")
    print(f"Manifest:               {workspace / manifest_path}")
    print(f"Bundle output:          {workspace / 'bundles'}")
    return 0


def write_init_file(path: Path, content: str) -> None:
    if path.exists():
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(content, encoding="utf-8")


def command_pull(args: argparse.Namespace) -> int:
    repo, layout, home, system_root, limits, manifest_path = resolve_scan_args(args)
    tracked = load_inventory_files(
        repo,
        layout,
        manifest_path,
        home=home,
        system_root=system_root,
        include_directory_sources=True,
    )
    dirty = dirty_tracked_paths(repo)
    results = scan_tracked_files(
        repo,
        tracked,
        home=home,
        system_root=system_root,
        limits=limits,
        dirty_paths=dirty,
    )
    print_scan_results(results, verbose=args.verbose)

    problems = [result for result in results if result.is_problem]
    changes = [result for result in results if result.is_change]
    if problems and not (args.apply and args.allow_partial and changes):
        sys.stdout.flush()
        print("Pull blocked: resolve safety/read problem(s) first.", file=sys.stderr)
        return 2
    if problems:
        sys.stdout.flush()
        print(
            "Partial pull: skipping safety/read problem(s) and applying safe changes only.",
            file=sys.stderr,
        )

    if not changes:
        return 0

    if not args.apply:
        print("Dry run only. Re-run with --apply to copy the changed system files.")
        return 1

    refreshed_dirty = dirty_tracked_paths(repo)
    changed_paths = {result.tracked.repo_path for result in changes}
    newly_dirty = sorted(changed_paths & refreshed_dirty)
    if newly_dirty:
        sys.stdout.flush()
        for path in newly_dirty:
            print(f"DIRTY-BEFORE-WRITE {path.as_posix()}", file=sys.stderr)
        print("Pull blocked: repo target changed after the scan.", file=sys.stderr)
        return 2

    write_results = [write_scan_result(repo, result) for result in changes]
    for result in write_results:
        detail = f" ({result.detail})" if result.detail else ""
        print(f"{result.status.value.upper():>24} {result.tracked.repo_path.as_posix()}{detail}")

    if problems or any(result.status.is_write_failure for result in write_results):
        return 2
    return 0


def command_install(args: argparse.Namespace) -> int:
    repo, layout, home, system_root, limits, manifest_path = resolve_scan_args(args)
    tracked = load_inventory_files(repo, layout, manifest_path)
    results = plan_install(
        repo,
        tracked,
        home=home,
        system_root=system_root,
        limits=limits,
        overwrite=args.overwrite,
        create_parents=args.create_parents,
    )
    print_install_results(results, verbose=args.verbose)

    problems = [result for result in results if result.is_problem]
    changes = [result for result in results if result.is_change]
    if problems:
        sys.stdout.flush()
        print("Install blocked: resolve safety/read problem(s) first.", file=sys.stderr)
        return 2
    if not changes:
        return 0
    if not args.apply:
        print("Dry run only. Re-run with --apply to write system files.")
        return 1

    write_results = apply_install(results, interactive=args.interactive)
    print_install_results(write_results, verbose=True)
    if any(result.is_problem for result in write_results):
        return 2
    return 0


def command_manifest(args: argparse.Namespace) -> int:
    repo, layout, home, system_root, _limits, manifest_path = resolve_scan_args(args)
    mode_source = cast_mode_source(args.mode_source)
    if manifest_exists(repo, manifest_path):
        file_declarations, directory_declarations = load_manifest_entries(
            repo,
            layout,
            manifest_path,
        )
        text = generate_manifest_declarations_text(
            repo,
            file_declarations,
            directory_declarations,
            home=home,
            system_root=system_root,
            mode_source=mode_source,
            include_kind=not args.no_kind,
        )
    else:
        tracked = load_inventory_files(repo, layout, manifest_path)
        text = generate_manifest_text(
            repo,
            tracked,
            home=home,
            system_root=system_root,
            mode_source=mode_source,
            include_kind=not args.no_kind,
        )

    if not args.write:
        print(text, end="")
        return 0

    output_path = Path(args.output)
    if output_path.is_absolute() or ".." in output_path.parts:
        raise ValueError("manifest output path must be relative to the repository")
    destination = repo / output_path
    destination.parent.mkdir(parents=True, exist_ok=True)
    destination.write_text(text, encoding="utf-8")
    print(f"Manifest written: {destination}")
    return 0


def command_man(args: argparse.Namespace) -> int:
    if args.print_page is not None:
        print(read_manpage(f"{args.print_page}.1"), end="")
        return 0

    if args.install is not None:
        destination = default_man_dir() if args.install == "" else Path(args.install).expanduser()
        installed_paths = install_manpages(destination)
        for path in installed_paths:
            print(f"Man page installed: {path}")
        print("Fish can parse these after you run: fish_update_completions")
        return 0

    print("Bundled man pages:")
    for name in MANPAGE_NAMES:
        print(f"  {name}")
    print("Use --install to copy them into a man1 directory, or --print PAGE to print one.")
    return 0


def command_bundle(args: argparse.Namespace) -> int:
    repo, layout = resolve_repo_and_layout(args)
    output_dir = resolve_workspace_relative_path(repo, args.output_dir, Path("bundles"))
    copy_to = Path(args.copy_to).expanduser().resolve() if args.copy_to else None

    if args.format == "git":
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
    else:
        manifest_path = resolve_manifest_path(repo, args)
        tracked = load_inventory_files(repo, layout, manifest_path)
        bundle_path, copied_path, problems = create_tar_bundle(
            repo,
            tracked,
            output_dir=output_dir,
            archive_name=args.name,
            copy_to=copy_to,
            include_tools=not args.no_include_tools,
            compression=cast_tar_compression(args.compression),
            max_entry_bytes=args.max_entry_bytes,
        )

    if problems:
        for problem in problems:
            print(f"BUNDLE-PROBLEM {problem}", file=sys.stderr)
        return 2

    print(f"Bundle written: {bundle_path}")
    if copied_path is not None:
        print(f"Bundle copied:  {copied_path}")
    return 0


def cast_mode_source(value: str) -> ModeSource:
    if value == "repo" or value == "system":
        return value
    raise ValueError(f"unsupported mode source: {value}")


def cast_tar_compression(value: str) -> TarCompression:
    if value == TarCompression.GZIP.value:
        return TarCompression.GZIP
    if value == TarCompression.ZSTD.value:
        return TarCompression.ZSTD
    raise ValueError(f"unsupported tar compression: {value}")
