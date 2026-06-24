from __future__ import annotations

import json
from pathlib import Path
from typing import Any, TypeAlias, cast

from jsonschema import Draft202012Validator

from easy_config_manager.model import DEFAULT_SCHEMA_ROOT
from easy_config_manager.modules import ModuleDefinition, load_module_definitions

SCHEMA_VERSION = "0.1.0"
JsonValue: TypeAlias = str | int | float | bool | None | dict[str, "JsonValue"] | list["JsonValue"]


def schema_names() -> tuple[str, ...]:
    return (
        "managed-files",
        "managed-permissions",
        "managed-modules-lock",
        "module-definition",
    )


def schema_filename(name: str) -> str:
    normalized = normalize_schema_name(name)
    return f"{normalized}.schema.json"


def normalize_schema_name(name: str) -> str:
    aliases = {
        "permissions": "managed-permissions",
        "managed-permissions.toml": "managed-permissions",
        "modules": "managed-modules-lock",
        "managed-modules.lock.toml": "managed-modules-lock",
        "module": "module-definition",
        "module-definition.toml": "module-definition",
        "manifest": "managed-files",
        "managed-files.toml": "managed-files",
    }
    normalized = aliases.get(name, name)
    if normalized not in schema_names():
        raise ValueError(f"unknown schema: {name}")
    return normalized


def schema_comment(name: str) -> str:
    return f"#:schema ./{DEFAULT_SCHEMA_ROOT.as_posix()}/{schema_filename(name)}"


def schema_for(name: str, *, repo: Path | None = None) -> dict[str, Any]:
    normalized = normalize_schema_name(name)
    if normalized == "managed-files":
        return managed_files_schema(repo=repo)
    if normalized == "managed-permissions":
        return managed_permissions_schema()
    if normalized == "managed-modules-lock":
        return managed_modules_lock_schema()
    return module_definition_schema()


def schema_text(name: str, *, repo: Path | None = None) -> str:
    return json.dumps(schema_for(name, repo=repo), indent=2, sort_keys=True) + "\n"


def write_workspace_schemas(repo: Path, schema_root: Path = DEFAULT_SCHEMA_ROOT) -> list[Path]:
    destination = repo / schema_root
    destination.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    for name in schema_names():
        path = destination / schema_filename(name)
        path.write_text(schema_text(name, repo=repo), encoding="utf-8")
        written.append(path)
    return written


def validate_schema_data(name: str, data: JsonValue, *, repo: Path | None = None) -> list[str]:
    validator = cast(Any, Draft202012Validator(schema_for(name, repo=repo)))
    errors = validator.iter_errors(cast(Any, data))
    return [error.message for error in sorted(errors, key=str)]


def workspace_schema_warnings(repo: Path, schema_root: Path = DEFAULT_SCHEMA_ROOT) -> list[str]:
    warnings: list[str] = []
    for name in schema_names():
        path = repo / schema_root / schema_filename(name)
        expected = schema_text(name, repo=repo)
        try:
            actual = path.read_text(encoding="utf-8")
        except FileNotFoundError:
            warnings.append(f"{path.relative_to(repo).as_posix()} is missing")
            continue
        except OSError as exc:
            warnings.append(f"{path.relative_to(repo).as_posix()} cannot be read: {exc}")
            continue
        if actual != expected:
            warnings.append(f"{path.relative_to(repo).as_posix()} is outdated")
    return warnings


def base_schema(title: str) -> dict[str, Any]:
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "title": title,
        "x-easy-configs-schema-version": SCHEMA_VERSION,
        "type": "object",
    }


def path_entry_schema(*, directory: bool) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "path": {"type": "string", "minLength": 1},
        "kind": {"enum": ["text", "binary"]},
    }
    if directory:
        properties["mode"] = {
            "anyOf": [
                {"type": "string", "pattern": "^[0-7]{3,4}$"},
                {"type": "integer", "minimum": 0, "maximum": 511},
            ]
        }
        properties["ignore"] = {"type": "array", "items": {"type": "string"}}
        properties["include"] = {"type": "array", "items": {"type": "string", "minLength": 1}}
    else:
        properties["mode"] = {
            "anyOf": [
                {"type": "string", "pattern": "^[0-7]{3,4}$"},
                {"type": "integer", "minimum": 0, "maximum": 511},
            ]
        }
    table_schema = {
        "type": "object",
        "additionalProperties": False,
        "required": ["path"],
        "properties": properties,
    }
    return {
        "anyOf": [
            {"type": "string", "minLength": 1},
            table_schema,
        ],
    }


def scoped_manifest_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "files": {"type": "array", "items": path_entry_schema(directory=False)},
            "directories": {"type": "array", "items": path_entry_schema(directory=True)},
        },
    }


def managed_files_schema(*, repo: Path | None = None) -> dict[str, Any]:
    schema = base_schema("EasyConfigs managed-files.toml")
    schema.update(
        {
            "additionalProperties": False,
            "properties": {
                "root": scoped_manifest_schema(),
                "user": scoped_manifest_schema(),
                "modules": module_entries_schema(repo=repo),
            },
        }
    )
    return schema


def module_entries_schema(*, repo: Path | None) -> dict[str, Any]:
    definitions = load_module_definitions(repo or Path.cwd())
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            definition.kind: module_manifest_entry_schema(definition)
            for definition in sorted(definitions.values(), key=lambda item: item.kind)
        },
    }


def module_manifest_entry_schema(definition: ModuleDefinition) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "name": {"type": "string"},
        "ignore": {"type": "array", "items": {"type": "string"}},
    }
    for option in definition.options.values():
        properties[option.name] = option_value_schema(option.type)
    return {
        "anyOf": [
            {"const": True},
            {
                "type": "object",
                "additionalProperties": False,
                "properties": properties,
            },
        ],
    }


def option_value_schema(option_type: str) -> dict[str, Any]:
    if option_type == "boolean":
        return {"type": "boolean"}
    if option_type == "string":
        return {"type": "string"}
    return {"type": "integer"}


def managed_permissions_schema() -> dict[str, Any]:
    schema = base_schema("EasyConfigs managed-permissions.toml")
    schema.update(
        {
            "additionalProperties": False,
            "required": ["version", "source"],
            "properties": {
                "version": {"const": 1},
                "source": {"enum": ["repo", "live"]},
                "root": scoped_permissions_schema(),
                "user": scoped_permissions_schema(),
            },
        }
    )
    return schema


def scoped_permissions_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "properties": {
            "files": {"type": "array", "items": permission_entry_schema()},
            "directories": {"type": "array", "items": permission_entry_schema()},
        },
    }


def permission_entry_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["path", "mode"],
        "properties": {
            "path": {"type": "string"},
            "mode": {"type": "string", "pattern": "^[0-7]{3,4}$"},
        },
    }


def managed_modules_lock_schema() -> dict[str, Any]:
    schema = base_schema("EasyConfigs managed-modules.lock.toml")
    schema.update(
        {
            "additionalProperties": False,
            "required": ["version"],
            "properties": {
                "version": {"const": 1},
                "modules": {
                    "type": "array",
                    "items": {
                        "type": "object",
                        "additionalProperties": False,
                        "required": ["kind", "name", "paths"],
                        "properties": {
                            "kind": {"type": "string"},
                            "name": {"type": "string"},
                            "paths": {"type": "array", "items": {"type": "string"}},
                        },
                    },
                },
            },
        }
    )
    return schema


def module_path_definition_schema(*, directory: bool) -> dict[str, Any]:
    properties: dict[str, Any] = {
        "path": {"type": "string", "minLength": 1},
        "option": {"type": "string", "minLength": 1},
        "kind": {"enum": ["text", "binary"]},
        "ignore": {"type": "array", "items": {"type": "string"}},
        "ignore_path": {"type": "string", "minLength": 1},
    }
    if directory:
        properties["include"] = {"type": "array", "items": {"type": "string", "minLength": 1}}
    if not directory:
        properties["mode"] = {
            "anyOf": [
                {"type": "string", "pattern": "^[0-7]{3,4}$"},
                {"type": "integer", "minimum": 0, "maximum": 511},
            ]
        }
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["path"],
        "properties": properties,
    }


def module_option_definition_schema() -> dict[str, Any]:
    return {
        "type": "object",
        "additionalProperties": False,
        "required": ["type", "default"],
        "properties": {
            "type": {"enum": ["boolean", "string", "integer"]},
            "default": {
                "oneOf": [
                    {"type": "boolean"},
                    {"type": "string"},
                    {"type": "integer"},
                ]
            },
        },
    }


def module_definition_schema() -> dict[str, Any]:
    schema = base_schema("EasyConfigs module definition")
    schema.update(
        {
            "additionalProperties": False,
            "required": ["version", "kind"],
            "properties": {
                "version": {"const": 1},
                "kind": {"type": "string", "minLength": 1},
                "description": {"type": "string"},
                "options": {
                    "type": "object",
                    "additionalProperties": module_option_definition_schema(),
                },
                "files": {
                    "type": "array",
                    "items": module_path_definition_schema(directory=False),
                },
                "directories": {
                    "type": "array",
                    "items": module_path_definition_schema(directory=True),
                },
            },
        }
    )
    return schema
