from __future__ import annotations

import fnmatch
import tomllib
from collections.abc import Iterable
from dataclasses import dataclass
from importlib import resources
from pathlib import Path
from typing import Any, Literal, cast

from easy_config_manager.model import (
    DEFAULT_FILE_MODE,
    DEFAULT_MODULE_DEFINITIONS_ROOT,
    FileKind,
    ManagedDirectoryDeclaration,
    ManagedFileDeclaration,
    ManagedModuleDeclaration,
    StoreLayout,
)

MODULE_DEFINITION_VERSION = 1
MODULE_DEFINITION_PACKAGE = "easy_config_manager.module_definitions"
OptionType = Literal["boolean", "string", "integer"]


@dataclass(frozen=True)
class ModuleOptionDefinition:
    name: str
    type: OptionType
    default: bool | str | int


@dataclass(frozen=True)
class ModulePathDefinition:
    path: Path
    option: str | None
    kind: FileKind | None
    mode: int | None
    include: tuple[str, ...]
    ignore: tuple[str, ...]
    ignore_path: Path | None


@dataclass(frozen=True)
class ModuleDefinition:
    kind: str
    description: str
    options: dict[str, ModuleOptionDefinition]
    files: tuple[ModulePathDefinition, ...]
    directories: tuple[ModulePathDefinition, ...]
    source: str


@dataclass(frozen=True)
class ModuleExpansion:
    files: list[ManagedFileDeclaration]
    directories: list[ManagedDirectoryDeclaration]

    @property
    def paths(self) -> list[Path]:
        return [file.managed_path for file in self.files] + [
            directory.managed_path for directory in self.directories
        ]


@dataclass(frozen=True)
class ModuleCoverageSuggestion:
    kind: str
    description: str
    source: str
    paths: tuple[Path, ...]
    enabled_options: tuple[str, ...]


def expand_modules(
    modules: list[ManagedModuleDeclaration],
    layout: StoreLayout,
    *,
    repo: Path,
) -> ModuleExpansion:
    definitions = load_module_definitions(repo)
    files: list[ManagedFileDeclaration] = []
    directories: list[ManagedDirectoryDeclaration] = []
    for module in modules:
        definition = definitions.get(module.kind)
        if definition is None:
            raise ValueError(f"unsupported module kind: {module.kind}")
        options = resolved_module_options(module, definition)
        for path in definition.files:
            if not should_include_path(path, module, options):
                continue
            repo_path = layout.repo_path_for(path.path)
            if repo_path is None:
                raise ValueError(
                    f"module {module.kind} generated unsupported path: {path.path.as_posix()}"
                )
            files.append(
                ManagedFileDeclaration(
                    managed_path=path.path,
                    repo_path=repo_path,
                    mode=path.mode or DEFAULT_FILE_MODE,
                    kind=path.kind or FileKind.TEXT,
                )
            )
        for path in definition.directories:
            if not should_include_path(path, module, options):
                continue
            repo_path = layout.repo_path_for(path.path)
            if repo_path is None:
                raise ValueError(
                    f"module {module.kind} generated unsupported path: {path.path.as_posix()}"
                )
            directories.append(
                ManagedDirectoryDeclaration(
                    managed_path=path.path,
                    repo_path=repo_path,
                    kind=path.kind,
                    include=path.include,
                    ignore=module.ignore + path.ignore,
                )
            )
    return ModuleExpansion(files=files, directories=directories)


def load_module_definitions(repo: Path) -> dict[str, ModuleDefinition]:
    definitions: dict[str, ModuleDefinition] = {}
    for data, source in packaged_module_definition_data():
        definition = parse_module_definition(data, source)
        add_module_definition(definitions, definition)

    workspace_root = repo / DEFAULT_MODULE_DEFINITIONS_ROOT
    if workspace_root.is_dir():
        for path in sorted(workspace_root.glob("*.toml")):
            try:
                data = tomllib.loads(path.read_text(encoding="utf-8"))
            except tomllib.TOMLDecodeError as exc:
                raise ValueError(f"could not parse {path.relative_to(repo)}: {exc}") from exc
            except OSError as exc:
                raise ValueError(f"could not read {path.relative_to(repo)}: {exc}") from exc
            definition = parse_module_definition(data, path.relative_to(repo).as_posix())
            add_module_definition(definitions, definition)
    return definitions


def packaged_module_definition_data() -> Iterable[tuple[dict[str, Any], str]]:
    root = resources.files(MODULE_DEFINITION_PACKAGE)
    for resource in sorted(root.iterdir(), key=lambda item: item.name):
        if not resource.name.endswith(".toml"):
            continue
        try:
            text = resource.read_text(encoding="utf-8")
        except OSError as exc:
            raise ValueError(f"could not read packaged module {resource.name}: {exc}") from exc
        try:
            yield tomllib.loads(text), f"packaged module {resource.name}"
        except tomllib.TOMLDecodeError as exc:
            raise ValueError(f"could not parse packaged module {resource.name}: {exc}") from exc


def add_module_definition(
    definitions: dict[str, ModuleDefinition],
    definition: ModuleDefinition,
) -> None:
    if definition.kind in definitions:
        previous = definitions[definition.kind]
        raise ValueError(
            f"duplicate module kind {definition.kind!r} in {definition.source}; "
            f"already defined by {previous.source}"
        )
    definitions[definition.kind] = definition


def parse_module_definition(data: dict[str, Any], source: str) -> ModuleDefinition:
    version = data.get("version")
    if version != MODULE_DEFINITION_VERSION:
        raise ValueError(f"{source} version must be {MODULE_DEFINITION_VERSION}")
    raw_kind = data.get("kind")
    if not isinstance(raw_kind, str) or not raw_kind:
        raise ValueError(f"{source} kind must be a non-empty string")
    raw_description = data.get("description", "")
    if not isinstance(raw_description, str):
        raise ValueError(f"{source} description must be a string")
    options = parse_module_options(data.get("options", {}), source)
    files = parse_module_paths(data.get("files", []), source, table_name="files", directory=False)
    directories = parse_module_paths(
        data.get("directories", []),
        source,
        table_name="directories",
        directory=True,
    )
    validate_module_path_options(files + directories, options, source)
    if not files and not directories:
        raise ValueError(f"{source} must declare at least one file or directory")
    return ModuleDefinition(
        kind=raw_kind,
        description=raw_description,
        options=options,
        files=files,
        directories=directories,
        source=source,
    )


def suggest_module_coverage(
    *,
    repo: Path,
    file_declarations: Iterable[ManagedFileDeclaration],
    directory_declarations: Iterable[ManagedDirectoryDeclaration],
    module_declarations: Iterable[ManagedModuleDeclaration],
) -> list[ModuleCoverageSuggestion]:
    definitions = load_module_definitions(repo)
    active_module_kinds = {module.kind for module in module_declarations}
    files = tuple(file_declarations)
    directories = tuple(directory_declarations)
    suggestions: list[ModuleCoverageSuggestion] = []

    for definition in definitions.values():
        if definition.kind in active_module_kinds:
            continue
        matched_paths: set[Path] = set()
        enabled_options: set[str] = set()
        for path in definition.files:
            matched = matching_declared_paths(path, files, directories, directory=False)
            if not matched:
                continue
            matched_paths.update(matched)
            add_enabled_option(enabled_options, definition, path)
        for path in definition.directories:
            matched = matching_declared_paths(path, files, directories, directory=True)
            if not matched:
                continue
            matched_paths.update(matched)
            add_enabled_option(enabled_options, definition, path)
        if not matched_paths:
            continue
        suggestions.append(
            ModuleCoverageSuggestion(
                kind=definition.kind,
                description=definition.description,
                source=definition.source,
                paths=tuple(sorted(matched_paths)),
                enabled_options=tuple(sorted(enabled_options)),
            )
        )

    return sorted(suggestions, key=lambda item: (-len(item.paths), item.kind))


def matching_declared_paths(
    path: ModulePathDefinition,
    files: tuple[ManagedFileDeclaration, ...],
    directories: tuple[ManagedDirectoryDeclaration, ...],
    *,
    directory: bool,
) -> set[Path]:
    matches: set[Path] = set()
    if directory:
        for declaration in directories:
            if declaration.managed_path == path.path or declaration_directory_covers_path(
                declaration,
                path.path,
                directory=True,
            ):
                matches.add(declaration.managed_path)
        for declaration in files:
            if module_directory_covers_path(path, declaration.managed_path):
                matches.add(declaration.managed_path)
        return matches

    for declaration in files:
        if declaration.managed_path == path.path:
            matches.add(declaration.managed_path)
    for declaration in directories:
        if declaration_directory_covers_path(declaration, path.path, directory=False):
            matches.add(declaration.managed_path)
    return matches


def declaration_directory_covers_path(
    declaration: ManagedDirectoryDeclaration,
    path: Path,
    *,
    directory: bool,
) -> bool:
    if not path_is_within(path, declaration.managed_path):
        return False
    relative = path.relative_to(declaration.managed_path)
    if directory and declaration.include:
        return False
    if declaration.include and not glob_matches(relative, declaration.include):
        return False
    if glob_matches(relative, declaration.ignore):
        return False
    if directory and relative.parts:
        return not glob_matches(relative / ".easy-configs-probe", declaration.ignore)
    return True


def module_directory_covers_path(path: ModulePathDefinition, managed_path: Path) -> bool:
    if not path_is_within(managed_path, path.path):
        return False
    relative = managed_path.relative_to(path.path)
    if path.include and not glob_matches(relative, path.include):
        return False
    return not glob_matches(relative, path.ignore)


def path_is_within(path: Path, directory: Path) -> bool:
    if path == directory:
        return True
    try:
        path.relative_to(directory)
    except ValueError:
        return False
    return True


def glob_matches(path: Path, patterns: tuple[str, ...]) -> bool:
    value = path.as_posix()
    return any(fnmatch.fnmatchcase(value, pattern) for pattern in patterns)


def add_enabled_option(
    enabled_options: set[str],
    definition: ModuleDefinition,
    path: ModulePathDefinition,
) -> None:
    if path.option is None:
        return
    option = definition.options.get(path.option)
    if option is not None and option.type == "boolean" and option.default is not True:
        enabled_options.add(path.option)


def validate_module_path_options(
    paths: tuple[ModulePathDefinition, ...],
    options: dict[str, ModuleOptionDefinition],
    source: str,
) -> None:
    for path in paths:
        if path.option is not None and path.option not in options:
            raise ValueError(
                f"{source} path {path.path.as_posix()} references undefined option {path.option}"
            )


def parse_module_options(raw_options: object, source: str) -> dict[str, ModuleOptionDefinition]:
    if not isinstance(raw_options, dict):
        raise ValueError(f"{source} [options] must be a table")
    options: dict[str, ModuleOptionDefinition] = {}
    typed_options = cast(dict[str, object], raw_options)
    for name, raw_option in typed_options.items():
        if not isinstance(raw_option, dict):
            raise ValueError(f"{source} option {name} must be an inline table")
        typed_option = cast(dict[str, object], raw_option)
        raw_type = typed_option.get("type")
        if raw_type not in {"boolean", "string", "integer"}:
            raise ValueError(f"{source} option {name} type must be boolean, string, or integer")
        option_type = cast(OptionType, raw_type)
        default = typed_option.get("default")
        if not value_matches_option_type(default, option_type):
            raise ValueError(f"{source} option {name} default must be {option_type}")
        options[name] = ModuleOptionDefinition(
            name=name,
            type=option_type,
            default=cast(bool | str | int, default),
        )
    return options


def parse_module_paths(
    raw_paths: object,
    source: str,
    *,
    table_name: str,
    directory: bool,
) -> tuple[ModulePathDefinition, ...]:
    if not isinstance(raw_paths, list):
        raise ValueError(f"{source} {table_name} must be an array of tables")
    paths: list[ModulePathDefinition] = []
    for index, raw_path in enumerate(cast(list[object], raw_paths), start=1):
        if not isinstance(raw_path, dict):
            raise ValueError(f"{source} {table_name} entry #{index} must be a table")
        paths.append(
            parse_module_path(
                cast(dict[str, object], raw_path),
                source,
                table_name,
                index,
                directory,
            )
        )
    return tuple(paths)


def parse_module_path(
    raw_path: dict[str, object],
    source: str,
    table_name: str,
    index: int,
    directory: bool,
) -> ModulePathDefinition:
    raw_managed_path = raw_path.get("path")
    if not isinstance(raw_managed_path, str):
        raise ValueError(f"{source} {table_name} entry #{index} path must be a string")
    managed_path = Path(raw_managed_path)
    if managed_path.is_absolute() or ".." in managed_path.parts:
        raise ValueError(f"{source} {table_name} entry #{index} path is unsafe")

    raw_option = raw_path.get("option")
    if raw_option is not None and not isinstance(raw_option, str):
        raise ValueError(f"{source} {table_name} entry #{index} option must be a string")

    raw_kind = raw_path.get("kind")
    kind = parse_definition_kind(raw_kind, source, table_name, index)

    raw_mode = raw_path.get("mode")
    mode = parse_definition_mode(raw_mode, source, table_name, index)
    if directory and mode is not None:
        raise ValueError(f"{source} {table_name} entry #{index} must not set mode")

    include = parse_definition_globs(
        raw_path.get("include", []),
        source,
        table_name,
        index,
        field_name="include",
    )
    ignore = parse_definition_ignore(raw_path.get("ignore", []), source, table_name, index)
    raw_ignore_path = raw_path.get("ignore_path")
    ignore_path: Path | None = None
    if raw_ignore_path is not None:
        if not isinstance(raw_ignore_path, str):
            raise ValueError(f"{source} {table_name} entry #{index} ignore_path must be a string")
        ignore_path = Path(raw_ignore_path)
        if ignore_path.is_absolute() or ".." in ignore_path.parts:
            raise ValueError(f"{source} {table_name} entry #{index} ignore_path is unsafe")

    return ModulePathDefinition(
        path=managed_path,
        option=raw_option,
        kind=kind,
        mode=mode,
        include=include,
        ignore=ignore,
        ignore_path=ignore_path,
    )


def parse_definition_kind(
    raw_kind: object,
    source: str,
    table_name: str,
    index: int,
) -> FileKind | None:
    if raw_kind is None:
        return None
    if raw_kind == "text":
        return FileKind.TEXT
    if raw_kind == "binary":
        return FileKind.BINARY
    raise ValueError(f"{source} {table_name} entry #{index} kind must be text or binary")


def parse_definition_mode(
    raw_mode: object,
    source: str,
    table_name: str,
    index: int,
) -> int | None:
    if raw_mode is None:
        return None
    if isinstance(raw_mode, int):
        mode = raw_mode
    elif isinstance(raw_mode, str):
        try:
            mode = int(raw_mode, 8)
        except ValueError as exc:
            raise ValueError(
                f"{source} {table_name} entry #{index} mode must be an octal string"
            ) from exc
    else:
        raise ValueError(f"{source} {table_name} entry #{index} mode must be a string or integer")
    if mode < 0 or mode > 0o777:
        raise ValueError(f"{source} {table_name} entry #{index} mode must fit 0000..0777")
    return mode


def parse_definition_ignore(
    raw_ignore: object,
    source: str,
    table_name: str,
    index: int,
) -> tuple[str, ...]:
    return parse_definition_globs(
        raw_ignore,
        source,
        table_name,
        index,
        field_name="ignore",
    )


def parse_definition_globs(
    raw_patterns: object,
    source: str,
    table_name: str,
    index: int,
    *,
    field_name: str,
) -> tuple[str, ...]:
    if not isinstance(raw_patterns, list):
        raise ValueError(f"{source} {table_name} entry #{index} {field_name} must be an array")
    patterns: list[str] = []
    for item in cast(list[object], raw_patterns):
        if not isinstance(item, str):
            raise ValueError(
                f"{source} {table_name} entry #{index} {field_name} values must be strings"
            )
        if not item or item.startswith("/") or ".." in Path(item).parts:
            raise ValueError(
                f"{source} {table_name} entry #{index} {field_name} pattern is unsafe: {item}"
            )
        patterns.append(item)
    return tuple(patterns)


def resolved_module_options(
    module: ManagedModuleDeclaration,
    definition: ModuleDefinition,
) -> dict[str, bool | str | int]:
    options: dict[str, bool | str | int] = {
        name: option.default for name, option in definition.options.items()
    }
    for name, value in module.props.items():
        option = definition.options.get(name)
        if option is None:
            raise ValueError(f"module {module.name} does not define option {name}")
        if not value_matches_option_type(value, option.type):
            raise ValueError(f"module {module.name} option {name} must be {option.type}")
        options[name] = cast(bool | str | int, value)
    return options


def value_matches_option_type(value: object, option_type: OptionType) -> bool:
    if option_type == "boolean":
        return isinstance(value, bool)
    if option_type == "string":
        return isinstance(value, str)
    return isinstance(value, int) and not isinstance(value, bool)


def should_include_path(
    path: ModulePathDefinition,
    module: ManagedModuleDeclaration,
    options: dict[str, bool | str | int],
) -> bool:
    if path.option is not None and options.get(path.option) is not True:
        return False
    ignore_path = path.ignore_path or path.path
    return not ignored(ignore_path, module.ignore)


def ignored(path: Path, patterns: tuple[str, ...]) -> bool:
    value = path.as_posix()
    return any(fnmatch.fnmatchcase(value, pattern) for pattern in patterns)


def generated_module_lock_text(
    modules: list[ManagedModuleDeclaration],
    layout: StoreLayout,
    *,
    repo: Path,
) -> str:
    lines = [
        "#:schema ./schemas/managed-modules-lock.schema.json",
        "# Generated module expansion state.",
        "version = 1",
        "",
    ]
    for module in modules:
        expansion = expand_modules([module], layout, repo=repo)
        lines.append("[[modules]]")
        lines.append(f'kind = "{module.kind}"')
        lines.append(f'name = "{module.name}"')
        lines.append("paths = [")
        for path in expansion.paths:
            lines.append(f'  "{path.as_posix()}",')
        lines.append("]")
        lines.append("")
    return "\n".join(lines)
