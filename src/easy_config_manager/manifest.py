from __future__ import annotations

import fnmatch
import json
import shutil
import stat
import subprocess
import sys
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal, NamedTuple, TypeVar, cast

from easy_config_manager.io_safety import classify_bytes
from easy_config_manager.model import (
    DEFAULT_FILE_MODE,
    FileKind,
    ManagedDirectoryDeclaration,
    ManagedFileDeclaration,
    ManagedModuleDeclaration,
    StoreLayout,
    TrackedFile,
)
from easy_config_manager.modules import expand_modules
from easy_config_manager.paths import mapped_system_path

ModeSource = Literal["repo", "system"]
ManifestScope = Literal["legacy", "root", "user"]
DEFAULT_FILE_KIND = FileKind.TEXT
DEFAULT_MANIFEST_FILENAME = "managed-files.toml"


class RawManifestEntry(NamedTuple):
    table_name: str
    scope: ManifestScope
    entry_index: int
    item: dict[str, Any]


@dataclass(frozen=True)
class ManifestFileOutput:
    managed_path: Path
    mode: int
    kind: FileKind | None
    git_mode: str


@dataclass(frozen=True)
class ManifestDirectoryOutput:
    managed_path: Path
    kind: FileKind | None
    include: tuple[str, ...] = ()
    ignore: tuple[str, ...] = ()


ManifestOutput = TypeVar("ManifestOutput", ManifestFileOutput, ManifestDirectoryOutput)
ManifestOutputItem = ManifestFileOutput | ManifestDirectoryOutput


def manifest_exists(repo: Path, manifest_path: Path) -> bool:
    return (repo / manifest_path).is_file()


def load_manifest(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
) -> list[ManagedFileDeclaration]:
    files, _directories = load_manifest_entries(repo, layout, manifest_path)
    return files


def load_manifest_directories(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
) -> list[ManagedDirectoryDeclaration]:
    _files, directories = load_manifest_entries(repo, layout, manifest_path)
    return directories


def load_manifest_entries(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
) -> tuple[list[ManagedFileDeclaration], list[ManagedDirectoryDeclaration]]:
    files, directories, _modules = load_manifest_entries_with_modules(repo, layout, manifest_path)
    return files, directories


def load_manifest_entries_with_modules(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
) -> tuple[
    list[ManagedFileDeclaration],
    list[ManagedDirectoryDeclaration],
    list[ManagedModuleDeclaration],
]:
    declarations, directories, modules = load_manifest_declared_entries_with_modules(
        repo,
        layout,
        manifest_path,
    )
    seen = {declaration.managed_path for declaration in declarations}

    expansion = expand_modules(modules, layout, repo=repo)
    for declaration in expansion.files:
        if declaration.managed_path in seen:
            continue
        seen.add(declaration.managed_path)
        declarations.append(declaration)

    seen_directories = {declaration.managed_path for declaration in directories}
    for declaration in expansion.directories:
        if declaration.managed_path in seen_directories:
            raise ValueError(
                f"{manifest_path} contains duplicate directory: "
                f"{declaration.managed_path.as_posix()}"
            )
        seen_directories.add(declaration.managed_path)
        directories.append(declaration)

    validate_manifest_overlaps(manifest_path, declarations, directories)
    return declarations, directories, modules


def load_manifest_declared_entries_with_modules(
    repo: Path,
    layout: StoreLayout,
    manifest_path: Path,
) -> tuple[
    list[ManagedFileDeclaration],
    list[ManagedDirectoryDeclaration],
    list[ManagedModuleDeclaration],
]:
    data = read_manifest_data(repo, manifest_path)
    file_entries = read_manifest_entries(data, manifest_path, "files")
    directory_entries = read_manifest_entries(data, manifest_path, "directories")
    module_entries = read_module_entries(data, manifest_path)
    declarations: list[ManagedFileDeclaration] = []
    seen: set[Path] = set()
    for entry in file_entries:
        declaration = parse_manifest_entry(entry, layout, manifest_path)
        if declaration.managed_path in seen:
            raise ValueError(
                f"{manifest_path} contains duplicate path: {declaration.managed_path.as_posix()}"
            )
        seen.add(declaration.managed_path)
        declarations.append(declaration)

    modules: list[ManagedModuleDeclaration] = []
    for entry in module_entries:
        module = parse_module_entry(entry, manifest_path)
        modules.append(module)

    directories: list[ManagedDirectoryDeclaration] = []
    seen_directories: set[Path] = set()
    for entry in directory_entries:
        declaration = parse_manifest_directory_entry(entry, layout, manifest_path)
        if declaration.managed_path in seen_directories:
            raise ValueError(
                f"{manifest_path} contains duplicate directory: "
                f"{declaration.managed_path.as_posix()}"
            )
        seen_directories.add(declaration.managed_path)
        directories.append(declaration)

    validate_manifest_overlaps(manifest_path, declarations, directories)
    return declarations, directories, modules


def read_manifest_data(repo: Path, manifest_path: Path) -> dict[str, Any]:
    path = repo / manifest_path
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError as exc:
        raise ValueError(f"manifest does not exist: {manifest_path}") from exc
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"could not parse {manifest_path}: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"could not read {manifest_path}: {exc}") from exc
    return data


def read_manifest_array(
    data: dict[str, Any],
    manifest_path: Path,
    key: Literal["files", "directories"],
) -> list[object]:
    raw_entries = data.get(key, [])
    if not isinstance(raw_entries, list):
        raise ValueError(f"{manifest_path} {key} must be an array of tables")
    return cast(list[object], raw_entries)


def read_manifest_entries(
    data: dict[str, Any],
    manifest_path: Path,
    key: Literal["files", "directories"],
) -> list[RawManifestEntry]:
    entries: list[RawManifestEntry] = []
    entries.extend(
        raw_entries_for_table(
            read_manifest_array(data, manifest_path, key),
            table_name=key,
            scope="legacy",
            manifest_path=manifest_path,
        )
    )

    for scope in ("root", "user"):
        scoped_table = data.get(scope, {})
        if not isinstance(scoped_table, dict):
            raise ValueError(f"{manifest_path} [{scope}] must be a table")
        entries.extend(
            raw_entries_for_table(
                read_manifest_array(cast(dict[str, Any], scoped_table), manifest_path, key),
                table_name=f"{scope}.{key}",
                scope=scope,
                manifest_path=manifest_path,
            )
        )

    return entries


def read_module_entries(
    data: dict[str, Any],
    manifest_path: Path,
) -> list[RawManifestEntry]:
    raw_entries = data.get("modules", [])
    if not isinstance(raw_entries, list):
        raise ValueError(f"{manifest_path} modules must be an array of tables")
    return raw_entries_for_table(
        cast(list[object], raw_entries),
        table_name="modules",
        scope="legacy",
        manifest_path=manifest_path,
    )


def raw_entries_for_table(
    entries: list[object],
    *,
    table_name: str,
    scope: ManifestScope,
    manifest_path: Path,
) -> list[RawManifestEntry]:
    parsed: list[RawManifestEntry] = []
    for index, item in enumerate(entries, start=1):
        if not isinstance(item, dict):
            raise ValueError(f"{manifest_path} {table_name} entry #{index} must be a table")
        parsed.append(
            RawManifestEntry(
                table_name=table_name,
                scope=scope,
                entry_index=index,
                item=cast(dict[str, Any], item),
            )
        )
    return parsed


def manifest_declarations_to_tracked(
    repo: Path,
    declarations: Iterable[ManagedFileDeclaration],
) -> list[TrackedFile]:
    tracked: list[TrackedFile] = []
    for declaration in declarations:
        repo_path = repo / declaration.repo_path
        expected_kind = declaration.kind
        object_id = ""
        if repo_path.is_file():
            try:
                content = repo_path.read_bytes()
            except OSError:
                content = None
            if content is not None:
                expected_kind = expected_kind or classify_bytes(content)

        tracked.append(
            TrackedFile(
                repo_path=declaration.repo_path,
                managed_path=declaration.managed_path,
                git_mode=declaration.git_mode,
                object_id=object_id,
                expected_kind=expected_kind,
                install_mode=declaration.mode,
                declared=True,
            )
        )

    return tracked


def manifest_directory_covers_path(
    directory: ManagedDirectoryDeclaration,
    path: Path,
) -> bool:
    if not path_is_within(path, directory.managed_path):
        return False
    relative = path.relative_to(directory.managed_path)
    return path_included_by_directory(
        relative,
        directory.include,
    ) and not path_ignored_by_directory(relative, directory.ignore)


def path_ignored_by_directory(path: Path, patterns: tuple[str, ...]) -> bool:
    value = path.as_posix()
    return any(fnmatch.fnmatchcase(value, pattern) for pattern in patterns)


def path_included_by_directory(path: Path, patterns: tuple[str, ...]) -> bool:
    if not patterns:
        return True
    value = path.as_posix()
    return any(fnmatch.fnmatchcase(value, pattern) for pattern in patterns)


def generate_manifest_text(
    repo: Path,
    tracked_files: Iterable[TrackedFile],
    *,
    home: Path,
    system_root: Path,
    mode_source: ModeSource,
    include_kind: bool,
) -> str:
    lines = [
        "#:schema ./schemas/managed-files.schema.json",
        "# Declarative map of managed config paths.",
        "# Append [[root.files]], [[user.files]], [[root.directories]],",
        "# or [[user.directories]] entries as needed.",
        "",
    ]

    files, directories = compact_manifest_outputs(
        repo,
        tracked_files,
        existing_directories=[],
        home=home,
        system_root=system_root,
        mode_source=mode_source,
        include_kind=include_kind,
    )
    append_manifest_outputs(lines, files, directories)

    return format_manifest_text("\n".join(lines))


def generate_manifest_declarations_text(
    repo: Path,
    file_declarations: Iterable[ManagedFileDeclaration],
    directory_declarations: Iterable[ManagedDirectoryDeclaration],
    *,
    module_declarations: Iterable[ManagedModuleDeclaration] = (),
    home: Path,
    system_root: Path,
    mode_source: ModeSource,
    include_kind: bool,
) -> str:
    lines = [
        "#:schema ./schemas/managed-files.schema.json",
        "# Declarative map of managed config paths.",
        "# Append [[root.files]], [[user.files]], [[root.directories]],",
        "# or [[user.directories]] entries as needed.",
        "",
    ]

    files, directories = compact_manifest_outputs(
        repo,
        manifest_declarations_to_tracked(repo, file_declarations),
        existing_directories=directory_declarations,
        home=home,
        system_root=system_root,
        mode_source=mode_source,
        include_kind=include_kind,
    )
    append_manifest_outputs(lines, files, directories)
    append_module_entries(lines, module_declarations)

    return format_manifest_text("\n".join(lines))


def format_manifest_text(text: str) -> str:
    command = find_tombi_command()
    if command is None:
        return ensure_trailing_newline(text)

    try:
        result = subprocess.run(
            [
                str(command),
                "format",
                "--offline",
                "--quiet",
                "--stdin-filename",
                DEFAULT_MANIFEST_FILENAME,
                "-",
            ],
            input=text.encode("utf-8"),
            capture_output=True,
            check=False,
        )
    except OSError:
        return ensure_trailing_newline(text)

    if result.returncode != 0 or not result.stdout:
        return ensure_trailing_newline(text)
    return result.stdout.decode("utf-8", "replace")


def find_tombi_command() -> Path | None:
    discovered = shutil.which("tombi")
    if discovered is not None:
        return Path(discovered)

    executable_dir = Path(sys.executable).parent
    candidates = [executable_dir / "tombi", executable_dir / "tombi.exe"]
    for candidate in candidates:
        if candidate.is_file():
            return candidate
    return None


def ensure_trailing_newline(text: str) -> str:
    if text.endswith("\n"):
        return text
    return f"{text}\n"


def compact_manifest_outputs(
    repo: Path,
    tracked_files: Iterable[TrackedFile],
    *,
    existing_directories: Iterable[ManagedDirectoryDeclaration],
    home: Path,
    system_root: Path,
    mode_source: ModeSource,
    include_kind: bool,
) -> tuple[list[ManifestFileOutput], list[ManifestDirectoryOutput]]:
    files = [
        ManifestFileOutput(
            managed_path=tracked.managed_path,
            mode=mode_for_tracked(
                repo,
                tracked,
                home=home,
                system_root=system_root,
                source=mode_source,
            ),
            kind=tracked.expected_kind if include_kind else None,
            git_mode=tracked.git_mode,
        )
        for tracked in tracked_files
    ]
    existing = [
        ManifestDirectoryOutput(
            managed_path=declaration.managed_path,
            kind=declaration.kind if include_kind else None,
            include=declaration.include,
            ignore=declaration.ignore,
        )
        for declaration in existing_directories
    ]

    compacted = compact_directory_outputs(files, home=home, system_root=system_root)
    compacted.extend(existing)
    return compacted_file_outputs(files, compacted), sorted_outputs(compacted)


def append_manifest_outputs(
    lines: list[str],
    files: Iterable[ManifestFileOutput],
    directories: Iterable[ManifestDirectoryOutput],
) -> None:
    entries: list[ManifestOutputItem] = [*files, *directories]

    for entry in sorted(entries, key=manifest_entry_sort_key):
        if isinstance(entry, ManifestFileOutput):
            append_file_entry(lines, entry.managed_path, mode=entry.mode, kind=entry.kind)
        else:
            append_directory_entry(
                lines,
                entry.managed_path,
                kind=entry.kind,
                include=entry.include,
                ignore=entry.ignore,
            )


def manifest_entry_sort_key(
    item: ManifestOutputItem,
) -> tuple[int, str, int]:
    entry_kind: Literal["files", "directories"] = (
        "files" if isinstance(item, ManifestFileOutput) else "directories"
    )
    table_name, display_path = scoped_manifest_path(item.managed_path, entry_kind)
    scope_order = 0 if table_name.startswith("root.") else 1
    entry_kind_order = 0 if entry_kind == "directories" else 1
    return scope_order, display_path, entry_kind_order


def sorted_outputs(items: Iterable[ManifestOutput]) -> list[ManifestOutput]:
    return sorted(
        items,
        key=lambda item: (
            manifest_table_order(scoped_manifest_path(item.managed_path, "files")[0]),
            scoped_manifest_path(item.managed_path, "files")[1],
        ),
    )


def entries_for_table(
    items: Iterable[ManifestOutput],
    table_name: str,
) -> list[ManifestOutput]:
    return [
        item
        for item in items
        if scoped_manifest_path(item.managed_path, table_name_entry_kind(table_name))[0]
        == table_name
    ]


def table_name_entry_kind(table_name: str) -> Literal["files", "directories"]:
    if table_name.endswith(".directories"):
        return "directories"
    return "files"


def manifest_table_order(table_name: str) -> int:
    order = {
        "root.files": 0,
        "root.directories": 1,
        "user.files": 2,
        "user.directories": 3,
    }
    return order.get(table_name, len(order))


def compacted_file_outputs(
    files: Iterable[ManifestFileOutput],
    directories: Iterable[ManifestDirectoryOutput],
) -> list[ManifestFileOutput]:
    selected_directories = [directory.managed_path for directory in directories]
    return [
        file
        for file in files
        if not any(
            path_is_within(file.managed_path, directory) for directory in selected_directories
        )
    ]


def compact_directory_outputs(
    files: list[ManifestFileOutput],
    *,
    home: Path,
    system_root: Path,
) -> list[ManifestDirectoryOutput]:
    candidates = sorted(candidate_directory_paths(files), key=lambda path: len(path.parts))
    selected: list[ManifestDirectoryOutput] = []

    for candidate in candidates:
        if any(path_is_within(candidate, directory.managed_path) for directory in selected):
            continue

        contained = [file for file in files if path_is_within(file.managed_path, candidate)]
        if not should_compact_directory(candidate, contained):
            continue
        if not directory_output_can_preserve(contained):
            continue

        live_paths = live_directory_leaf_paths(candidate, home=home, system_root=system_root)
        if live_paths is None:
            continue

        stored_paths = {file.managed_path.relative_to(candidate) for file in contained}
        if stored_paths != live_paths:
            continue

        kind = contained[0].kind
        selected.append(ManifestDirectoryOutput(managed_path=candidate, kind=kind))

    return selected


def candidate_directory_paths(files: Iterable[ManifestFileOutput]) -> set[Path]:
    candidates: set[Path] = set()
    for file in files:
        candidates.update(candidate_paths_for_file(file.managed_path))
    return candidates


def candidate_paths_for_file(managed_path: Path) -> list[Path]:
    if len(managed_path.parts) < 3:
        return []

    if managed_path.parts[:2] == ("user", ".config"):
        return [Path(*managed_path.parts[:index]) for index in range(3, len(managed_path.parts))]

    paths: list[Path] = []
    for index in range(2, len(managed_path.parts)):
        candidate = Path(*managed_path.parts[:index])
        if candidate.parts[0] in {"etc", "usr"} and is_dot_d_directory(candidate):
            paths.append(candidate)
    return paths


def should_compact_directory(candidate: Path, files: list[ManifestFileOutput]) -> bool:
    if len(files) >= 2:
        return True
    return len(files) == 1 and is_dot_d_directory(candidate)


def is_dot_d_directory(path: Path) -> bool:
    return path.name == "conf.d" or path.name.endswith(".d")


def directory_output_can_preserve(files: Iterable[ManifestFileOutput]) -> bool:
    file_list = list(files)
    if not file_list:
        return False

    expected_kind = file_list[0].kind
    for file in file_list:
        if file.kind != expected_kind:
            return False

        if file.mode == 0o755 and file.git_mode == "100755":
            continue
        if file.mode == DEFAULT_FILE_MODE and file.git_mode != "100755":
            continue
        return False
    return True


def live_directory_leaf_paths(
    managed_path: Path,
    *,
    home: Path,
    system_root: Path,
) -> set[Path] | None:
    root = mapped_system_path(managed_path, home, system_root)
    try:
        metadata = root.lstat()
    except OSError:
        return None
    if not stat.S_ISDIR(metadata.st_mode):
        return None

    paths: set[Path] = set()
    try:
        children = list(root.rglob("*"))
    except OSError:
        return None

    for path in children:
        try:
            child_metadata = path.lstat()
        except OSError:
            return None
        if stat.S_ISDIR(child_metadata.st_mode):
            continue
        if not stat.S_ISREG(child_metadata.st_mode):
            return None
        paths.add(path.relative_to(root))
    return paths


def append_file_entry(
    lines: list[str],
    managed_path: Path,
    *,
    mode: int,
    kind: FileKind | None,
) -> None:
    table_name, display_path = scoped_manifest_path(managed_path, "files")
    lines.append(f"[[{table_name}]]")
    lines.append(f"path = {format_toml_string(display_path)}")
    if mode != DEFAULT_FILE_MODE:
        lines.append(f"mode = {format_toml_string(f'{mode:04o}')}")
    if kind is not None and kind is not DEFAULT_FILE_KIND:
        lines.append(f"kind = {format_toml_string(kind.value)}")
    lines.append("")


def append_directory_entry(
    lines: list[str],
    managed_path: Path,
    *,
    kind: FileKind | None,
    include: tuple[str, ...] = (),
    ignore: tuple[str, ...] = (),
) -> None:
    table_name, display_path = scoped_manifest_path(managed_path, "directories")
    lines.append(f"[[{table_name}]]")
    lines.append(f"path = {format_toml_string(display_path)}")
    if kind is not None and kind is not DEFAULT_FILE_KIND:
        lines.append(f"kind = {format_toml_string(kind.value)}")
    if include:
        lines.append("include = [")
        for pattern in include:
            lines.append(f"  {format_toml_string(pattern)},")
        lines.append("]")
    if ignore:
        lines.append("ignore = [")
        for pattern in ignore:
            lines.append(f"  {format_toml_string(pattern)},")
        lines.append("]")
    lines.append("")


def append_module_entries(
    lines: list[str],
    modules: Iterable[ManagedModuleDeclaration],
) -> None:
    for module in modules:
        lines.append("[[modules]]")
        lines.append(f"kind = {format_toml_string(module.kind)}")
        if module.name != module.kind:
            lines.append(f"name = {format_toml_string(module.name)}")
        for key in sorted(module.props):
            value = module.props[key]
            if isinstance(value, bool):
                lines.append(f"{key} = {str(value).lower()}")
            elif isinstance(value, int):
                lines.append(f"{key} = {value}")
            elif isinstance(value, str):
                lines.append(f"{key} = {format_toml_string(value)}")
        if module.ignore:
            lines.append("ignore = [")
            for pattern in module.ignore:
                lines.append(f"  {format_toml_string(pattern)},")
            lines.append("]")
        lines.append("")


def scoped_manifest_path(
    managed_path: Path,
    entry_kind: Literal["files", "directories"],
) -> tuple[str, str]:
    if managed_path.parts and managed_path.parts[0] == "user":
        return f"user.{entry_kind}", Path(*managed_path.parts[1:]).as_posix()
    return f"root.{entry_kind}", managed_path.as_posix()


def format_toml_string(value: str) -> str:
    return json.dumps(value, ensure_ascii=False)


def parse_manifest_entry(
    entry: RawManifestEntry,
    layout: StoreLayout,
    manifest_path: Path,
) -> ManagedFileDeclaration:
    item = entry.item
    raw_path = item.get("path")
    if not isinstance(raw_path, str):
        raise ValueError(
            f"{manifest_path} {entry.table_name} entry #{entry.entry_index} needs string path"
        )

    managed_path = managed_path_from_manifest_path(raw_path, entry.scope, manifest_path, entry)
    repo_path = layout.repo_path_for(managed_path)
    if repo_path is None:
        raise ValueError(
            f"{manifest_path} {entry.table_name} entry #{entry.entry_index} "
            f"has unsupported path: {raw_path}"
        )

    raw_mode = item.get("mode", f"{DEFAULT_FILE_MODE:04o}")
    mode = parse_mode(raw_mode, manifest_path, entry.table_name, entry.entry_index)

    raw_kind = item.get("kind")
    kind = parse_kind(
        raw_kind,
        manifest_path,
        entry.table_name,
        entry.entry_index,
        default=DEFAULT_FILE_KIND,
    )

    return ManagedFileDeclaration(
        managed_path=managed_path,
        repo_path=repo_path,
        mode=mode,
        kind=kind,
    )


def parse_manifest_directory_entry(
    entry: RawManifestEntry,
    layout: StoreLayout,
    manifest_path: Path,
) -> ManagedDirectoryDeclaration:
    item = entry.item
    raw_path = item.get("path")
    if not isinstance(raw_path, str):
        raise ValueError(
            f"{manifest_path} {entry.table_name} entry #{entry.entry_index} needs string path"
        )
    if "mode" in item:
        raise ValueError(
            f"{manifest_path} {entry.table_name} entry #{entry.entry_index} must not set mode; "
            "directory entries are copied with user-level file-copy permissions"
        )

    managed_path = managed_path_from_manifest_path(raw_path, entry.scope, manifest_path, entry)
    repo_path = layout.repo_path_for(managed_path)
    if repo_path is None:
        raise ValueError(
            f"{manifest_path} {entry.table_name} entry #{entry.entry_index} "
            f"has unsupported path: {raw_path}"
        )

    raw_kind = item.get("kind")
    kind = parse_kind(
        raw_kind,
        manifest_path,
        entry.table_name,
        entry.entry_index,
        default=None,
    )
    ignore = parse_ignore(
        item.get("ignore", []),
        manifest_path,
        entry.table_name,
        entry.entry_index,
    )
    include = parse_globs(
        item.get("include", []),
        manifest_path,
        entry.table_name,
        entry.entry_index,
        field_name="include",
    )
    return ManagedDirectoryDeclaration(
        managed_path=managed_path,
        repo_path=repo_path,
        kind=kind,
        include=include,
        ignore=ignore,
    )


def parse_module_entry(
    entry: RawManifestEntry,
    manifest_path: Path,
) -> ManagedModuleDeclaration:
    item = entry.item
    raw_kind = item.get("kind")
    if not isinstance(raw_kind, str) or not raw_kind:
        raise ValueError(
            f"{manifest_path} {entry.table_name} entry #{entry.entry_index} "
            "kind must be a non-empty string"
        )
    raw_name = item.get("name", raw_kind)
    if not isinstance(raw_name, str):
        raise ValueError(
            f"{manifest_path} {entry.table_name} entry #{entry.entry_index} name must be a string"
        )
    ignore = parse_ignore(
        item.get("ignore", []),
        manifest_path,
        entry.table_name,
        entry.entry_index,
    )
    props = {key: value for key, value in item.items() if key not in {"kind", "name", "ignore"}}
    return ManagedModuleDeclaration(kind=raw_kind, name=raw_name, props=props, ignore=ignore)


def parse_ignore(
    raw_ignore: object,
    manifest_path: Path,
    table_name: str,
    index: int,
) -> tuple[str, ...]:
    return parse_globs(
        raw_ignore,
        manifest_path,
        table_name,
        index,
        field_name="ignore",
    )


def parse_globs(
    raw_patterns: object,
    manifest_path: Path,
    table_name: str,
    index: int,
    *,
    field_name: str,
) -> tuple[str, ...]:
    if not isinstance(raw_patterns, list):
        raise ValueError(
            f"{manifest_path} {table_name} entry #{index} {field_name} must be an array"
        )
    patterns: list[str] = []
    for item in cast(list[object], raw_patterns):
        if not isinstance(item, str):
            raise ValueError(
                f"{manifest_path} {table_name} entry #{index} {field_name} values must be strings"
            )
        if not item or item.startswith("/") or ".." in Path(item).parts:
            raise ValueError(
                f"{manifest_path} {table_name} entry #{index} "
                f"{field_name} pattern is unsafe: {item}"
            )
        patterns.append(item)
    return tuple(patterns)


def parse_mode(raw_mode: object, manifest_path: Path, table_name: str, index: int) -> int:
    if isinstance(raw_mode, int):
        mode = raw_mode
    elif isinstance(raw_mode, str):
        try:
            mode = int(raw_mode, 8)
        except ValueError as exc:
            raise ValueError(
                f"{manifest_path} {table_name} entry #{index} mode must be an octal string"
            ) from exc
    else:
        raise ValueError(
            f"{manifest_path} {table_name} entry #{index} mode must be a string or integer"
        )

    if mode < 0 or mode > 0o777:
        raise ValueError(f"{manifest_path} {table_name} entry #{index} mode must fit 0000..0777")
    return mode


def parse_kind(
    raw_kind: object,
    manifest_path: Path,
    table_name: str,
    index: int,
    *,
    default: FileKind | None,
) -> FileKind | None:
    if raw_kind is None:
        return default
    if raw_kind == FileKind.TEXT.value:
        return FileKind.TEXT
    if raw_kind == FileKind.BINARY.value:
        return FileKind.BINARY
    raise ValueError(f"{manifest_path} {table_name} entry #{index} kind must be 'text' or 'binary'")


def managed_path_from_manifest_path(
    raw_path: str,
    scope: ManifestScope,
    manifest_path: Path,
    entry: RawManifestEntry,
) -> Path:
    path = Path(raw_path)
    if path.is_absolute() or ".." in path.parts:
        raise ValueError(
            f"{manifest_path} {entry.table_name} entry #{entry.entry_index} "
            f"has unsafe path: {raw_path}"
        )
    if scope == "legacy":
        return path
    if scope == "user":
        if path.parts and path.parts[0] == "user":
            raise ValueError(
                f"{manifest_path} {entry.table_name} entry #{entry.entry_index} "
                "paths are relative to $HOME and must not start with user/"
            )
        return Path("user") / path
    if not path.parts or path.parts[0] not in {"etc", "usr"}:
        raise ValueError(
            f"{manifest_path} {entry.table_name} entry #{entry.entry_index} "
            "paths must start with etc/ or usr/"
        )
    return path


def validate_manifest_overlaps(
    manifest_path: Path,
    files: Iterable[ManagedFileDeclaration],
    directories: Iterable[ManagedDirectoryDeclaration],
) -> None:
    directory_paths = [item.managed_path for item in directories]

    sorted_directories = sorted(directory_paths, key=lambda path: len(path.parts))
    for index, parent in enumerate(sorted_directories):
        for child in sorted_directories[index + 1 :]:
            if path_is_within(child, parent):
                raise ValueError(
                    f"{manifest_path} directory {child.as_posix()} is already covered by "
                    f"directory {parent.as_posix()}"
                )

    for file in files:
        for directory in directories:
            if manifest_directory_covers_path(directory, file.managed_path):
                raise ValueError(
                    f"{manifest_path} file {file.managed_path.as_posix()} is already covered by "
                    f"directory {directory.managed_path.as_posix()}"
                )


def path_is_within(path: Path, directory: Path) -> bool:
    if path == directory:
        return True
    try:
        path.relative_to(directory)
    except ValueError:
        return False
    return True


def mode_for_tracked(
    repo: Path,
    tracked: TrackedFile,
    *,
    home: Path,
    system_root: Path,
    source: ModeSource,
) -> int:
    if source == "system":
        path = mapped_system_path(tracked.managed_path, home, system_root)
        try:
            return stat.S_IMODE(path.stat().st_mode)
        except OSError:
            pass

    repo_path = repo / tracked.repo_path
    try:
        return stat.S_IMODE(repo_path.stat().st_mode)
    except OSError:
        pass

    if tracked.install_mode is not None:
        return tracked.install_mode
    if tracked.git_mode == "100755":
        return 0o755
    return 0o644
