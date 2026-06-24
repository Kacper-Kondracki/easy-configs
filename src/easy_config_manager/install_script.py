from __future__ import annotations

from collections.abc import Sequence
from pathlib import Path
from typing import Literal

from easy_config_manager.install import install_mode_for_file
from easy_config_manager.model import DirectoryInstallResult, InstallResult, InstallStatus


def generate_install_script(
    results: Sequence[InstallResult],
    directory_results: Sequence[DirectoryInstallResult] = (),
    *,
    repo: Path,
    backup_dir: Path | None,
    create_parents: bool,
    include_backups: bool,
    permission_mode: Literal["locked", "preserve-live"] = "preserve-live",
    portable_repo_root: bool = False,
    portable_backup_root: bool = False,
    repo_root_relative_to_script: Path | None = None,
    backup_root_relative_to_repo: Path | None = None,
) -> str:
    repo_root = repo_root_assignment(
        repo,
        portable_repo_root=portable_repo_root,
        repo_root_relative_to_script=repo_root_relative_to_script,
    )
    lines = [
        "#!/usr/bin/env bash",
        "set -euo pipefail",
        "",
        'script_dir="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"',
        repo_root,
    ]
    if include_backups:
        backup_root = backup_root_assignment(
            backup_dir,
            portable_backup_root=portable_backup_root,
            backup_root_relative_to_repo=backup_root_relative_to_repo,
        )
        if backup_root is not None:
            lines.append(backup_root)
    lines.extend(
        [
            "dry_run=0",
            f"permission_mode={quote_script_arg(permission_mode)}",
            "",
            "for arg in \"$@\"; do",
            '  case "$arg" in',
            "    -n|--dry-run)",
            "      dry_run=1",
            "      ;;",
            "    -h|--help)",
            '      printf "Usage: %s [--dry-run]\\n" "${0##*/}"',
            "      exit 0",
            "      ;;",
            "    *)",
            '      printf "Unknown argument: %s\\n" "$arg" >&2',
            "      exit 2",
            "      ;;",
            "  esac",
            "done",
            "",
            "install_file() {",
            "  local mode=$1",
            "  local source=$2",
            "  local destination=$3",
            "  local backup=${4:-}",
            "",
            '  test -f "${repo_root}/${source}"',
            '  if [[ "$permission_mode" == "preserve-live" && -e "$destination" ]]; then',
            '    mode="$(stat -c "%a" -- "$destination")"',
            "  fi",
            '  if (( dry_run )); then',
            '    if [[ -n "$backup" && -e "$destination" ]]; then',
            '      printf "DRY-RUN backup %s -> %s\\n" "$destination" "$backup"',
            "    fi",
            '    printf "DRY-RUN install %s -> %s (mode %s)\\n" \\',
            '      "${repo_root}/${source}" "$destination" "$mode"',
            "    return",
            "  fi",
            '  if [[ -n "$backup" && -e "$destination" ]]; then',
            '    install -d -m 0755 -- "$(dirname -- "$backup")"',
            '    cp -p -- "$destination" "$backup"',
            "  fi",
            install_command(create_parents),
            "}",
            "",
            "chmod_file() {",
            "  local mode=$1",
            "  local destination=$2",
            "",
            '  if [[ "$permission_mode" == "preserve-live" ]]; then',
            "    return",
            "  fi",
            '  if (( dry_run )); then',
            '    printf "DRY-RUN chmod %s %s\\n" "$mode" "$destination"',
            "    return",
            "  fi",
            '  chmod "$mode" "$destination"',
            "}",
            "",
            "install_directory() {",
            "  local mode=$1",
            "  local destination=$2",
            "",
            '  if [[ -d "$destination" && "$permission_mode" == "preserve-live" ]]; then',
            "    return",
            "  fi",
            '  if (( dry_run )); then',
            '    printf "DRY-RUN install directory %s (mode %s)\\n" "$destination" "$mode"',
            "    return",
            "  fi",
            '  install -d -m "$mode" -- "$destination"',
            "}",
            "",
            "install_root() {",
            "  local mode=$1",
            "  local source=$2",
            "  local target=$3",
            "  local backup=",
            '  if [[ -n "${backup_root:-}" ]]; then',
            '    backup="${backup_root}/root/${target}"',
            "  fi",
            '  install_file "$mode" "$source" "/${target}" "$backup"',
            "}",
            "",
            "chmod_root() {",
            "  local mode=$1",
            "  local target=$2",
            '  chmod_file "$mode" "/${target}"',
            "}",
            "",
            "install_directory_root() {",
            "  local mode=$1",
            "  local target=$2",
            '  install_directory "$mode" "/${target}"',
            "}",
            "",
            "install_user() {",
            "  local mode=$1",
            "  local source=$2",
            "  local target=$3",
            "  local backup=",
            '  if [[ -n "${backup_root:-}" ]]; then',
            '    backup="${backup_root}/user/${target}"',
            "  fi",
            '  install_file "$mode" "$source" "${HOME}/${target}" "$backup"',
            "}",
            "",
            "chmod_user() {",
            "  local mode=$1",
            "  local target=$2",
            '  chmod_file "$mode" "${HOME}/${target}"',
            "}",
            "",
            "install_directory_user() {",
            "  local mode=$1",
            "  local target=$2",
            '  install_directory "$mode" "${HOME}/${target}"',
            "}",
            "",
        ]
    )

    for result in directory_results:
        if result.status not in {InstallStatus.WOULD_CREATE, InstallStatus.WOULD_CHMOD}:
            continue
        command = install_command_for_managed_path(result.tracked.managed_path).replace(
            "install_",
            "install_directory_",
        )
        target = quote_script_arg(install_target_for_managed_path(result.tracked.managed_path))
        mode = result.tracked.install_mode
        lines.append(f"{command} {quote_script_arg(f'{mode:04o}')} {target}")

    for result in results:
        command = install_command_for_managed_path(result.tracked.managed_path)
        target = quote_script_arg(install_target_for_managed_path(result.tracked.managed_path))
        mode = install_mode_for_file(result.tracked)
        if result.status is InstallStatus.WOULD_CHMOD:
            chmod_command = command.replace("install_", "chmod_")
            lines.append(f"{chmod_command} {quote_script_arg(f'{mode:04o}')} {target}")
            continue
        if result.status not in {InstallStatus.WOULD_CREATE, InstallStatus.WOULD_UPDATE}:
            continue
        source = quote_script_arg(result.tracked.repo_path.as_posix())
        lines.append(f"{command} {quote_script_arg(f'{mode:04o}')} {source} {target}")

    return "\n".join(lines)


def repo_root_assignment(
    repo: Path,
    *,
    portable_repo_root: bool,
    repo_root_relative_to_script: Path | None,
) -> str:
    if portable_repo_root:
        return 'repo_root="${script_dir}"'
    if repo_root_relative_to_script is not None:
        if repo_root_relative_to_script == Path("."):
            return 'repo_root="${script_dir}"'
        fragment = shell_double_quote_path(repo_root_relative_to_script.as_posix())
        return f'repo_root="$(cd -- "${{script_dir}}/{fragment}" && pwd)"'
    return 'repo_root="${EASY_CONFIGS_REPO_ROOT:?set EASY_CONFIGS_REPO_ROOT to the workspace}"'


def backup_root_assignment(
    backup_dir: Path | None,
    *,
    portable_backup_root: bool,
    backup_root_relative_to_repo: Path | None,
) -> str | None:
    if portable_backup_root:
        return 'backup_root="${script_dir}/backups/$(date +%Y%m%d-%H%M%S)"'
    if backup_root_relative_to_repo is not None:
        fragment = shell_double_quote_path(backup_root_relative_to_repo.as_posix())
        return f'backup_root="${{repo_root}}/{fragment}"'
    if backup_dir is not None:
        return (
            'backup_root="${EASY_CONFIGS_BACKUP_ROOT:?'
            'set EASY_CONFIGS_BACKUP_ROOT to the backup directory}"'
        )
    return None


def install_command(create_parents: bool) -> str:
    if create_parents:
        return '  install -D -m "$mode" -- "${repo_root}/${source}" "$destination"'
    return '  install -m "$mode" -- "${repo_root}/${source}" "$destination"'


def install_command_for_managed_path(managed_path: Path) -> str:
    if managed_path.parts and managed_path.parts[0] == "user":
        return "install_user"
    return "install_root"


def install_target_for_managed_path(managed_path: Path) -> str:
    if managed_path.parts and managed_path.parts[0] == "user":
        return Path(*managed_path.parts[1:]).as_posix()
    return managed_path.as_posix()


def quote_script_arg(value: str) -> str:
    return f'"{shell_double_quote_path(value)}"'


def shell_double_quote_path(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"').replace("$", "\\$").replace("`", "\\`")
