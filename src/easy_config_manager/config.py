from __future__ import annotations

import tomllib
from dataclasses import dataclass, field
from pathlib import Path
from typing import cast

from easy_config_manager.io_safety import parse_size
from easy_config_manager.model import (
    DEFAULT_BUNDLE_OUTPUT_DIR,
    DEFAULT_CONFIG_PATH,
    DEFAULT_MANIFEST_PATH,
    DEFAULT_MAX_BINARY_BYTES,
    DEFAULT_MAX_BUNDLE_ENTRY_BYTES,
    DEFAULT_MAX_TEXT_BYTES,
    DEFAULT_STORE_ROOT,
    Limits,
    StoreLayout,
    TarCompression,
)


@dataclass(frozen=True)
class BundleConfig:
    output_dir: Path = DEFAULT_BUNDLE_OUTPUT_DIR
    compression: TarCompression = TarCompression.ZSTD
    include_tools: bool = True


@dataclass(frozen=True)
class WorkspaceConfig:
    path: Path = DEFAULT_CONFIG_PATH
    store_root: Path = DEFAULT_STORE_ROOT
    manifest: Path = DEFAULT_MANIFEST_PATH
    home: Path = Path("~")
    system_root: Path = Path("/")
    limits: Limits = field(default_factory=Limits)
    max_bundle_entry_bytes: int = DEFAULT_MAX_BUNDLE_ENTRY_BYTES
    bundle: BundleConfig = field(default_factory=BundleConfig)

    @property
    def layout(self) -> StoreLayout:
        return StoreLayout.from_user_input(self.store_root)


def default_config_text() -> str:
    return "\n".join(
        [
            'store_root = "files"',
            'manifest = "managed-files.toml"',
            'home = "~"',
            'system_root = "/"',
            "",
            "[limits]",
            'text = "2MiB"',
            'binary = "5MiB"',
            'bundle_entry = "10MiB"',
            "",
            "[bundle]",
            'output_dir = "bundles"',
            'compression = "zstd"',
            "include_tools = true",
            "",
        ]
    )


def load_workspace_config(repo: Path, path: Path = DEFAULT_CONFIG_PATH) -> WorkspaceConfig:
    config_path = repo / path
    try:
        data = tomllib.loads(config_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return WorkspaceConfig(path=path)
    except tomllib.TOMLDecodeError as exc:
        raise ValueError(f"could not parse {path}: {exc}") from exc
    except OSError as exc:
        raise ValueError(f"could not read {path}: {exc}") from exc

    return WorkspaceConfig(
        path=path,
        store_root=relative_path_value(data, "store_root", DEFAULT_STORE_ROOT),
        manifest=relative_path_value(data, "manifest", DEFAULT_MANIFEST_PATH),
        home=Path(string_value(data, "home", "~")),
        system_root=Path(string_value(data, "system_root", "/")),
        limits=parse_limits(data.get("limits", {})),
        max_bundle_entry_bytes=parse_bundle_entry_limit(data.get("limits", {})),
        bundle=parse_bundle_config(data.get("bundle", {})),
    )


def parse_limits(raw_limits: object) -> Limits:
    if not isinstance(raw_limits, dict):
        raise ValueError("[limits] must be a table")
    limits = cast(dict[str, object], raw_limits)
    return Limits(
        max_text_bytes=size_value(limits, "text", DEFAULT_MAX_TEXT_BYTES),
        max_binary_bytes=size_value(limits, "binary", DEFAULT_MAX_BINARY_BYTES),
    )


def parse_bundle_config(raw_bundle: object) -> BundleConfig:
    if not isinstance(raw_bundle, dict):
        raise ValueError("[bundle] must be a table")
    bundle = cast(dict[str, object], raw_bundle)
    compression = string_value(bundle, "compression", TarCompression.ZSTD.value)
    if compression == TarCompression.ZSTD.value:
        tar_compression = TarCompression.ZSTD
    elif compression == TarCompression.GZIP.value:
        tar_compression = TarCompression.GZIP
    else:
        raise ValueError("[bundle] compression must be gzip or zstd")
    return BundleConfig(
        output_dir=relative_path_value(bundle, "output_dir", DEFAULT_BUNDLE_OUTPUT_DIR),
        compression=tar_compression,
        include_tools=bool_value(bundle, "include_tools", True),
    )


def parse_bundle_entry_limit(raw_limits: object) -> int:
    if not isinstance(raw_limits, dict):
        raise ValueError("[limits] must be a table")
    return size_value(
        cast(dict[str, object], raw_limits), "bundle_entry", DEFAULT_MAX_BUNDLE_ENTRY_BYTES
    )


def relative_path_value(data: dict[str, object], key: str, default: Path) -> Path:
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    path = Path(value)
    if path.is_absolute() or ".." in path.parts or not path.parts:
        raise ValueError(f"{key} must be a non-empty workspace-relative path")
    return path


def string_value(data: dict[str, object], key: str, default: str) -> str:
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a string")
    return value


def bool_value(data: dict[str, object], key: str, default: bool) -> bool:
    value = data.get(key)
    if value is None:
        return default
    if not isinstance(value, bool):
        raise ValueError(f"{key} must be a boolean")
    return value


def size_value(data: dict[str, object], key: str, default: int) -> int:
    value = data.get(key)
    if value is None:
        return default
    if isinstance(value, int):
        if value < 0:
            raise ValueError(f"{key} must not be negative")
        return value
    if not isinstance(value, str):
        raise ValueError(f"{key} must be a size string or integer")
    return parse_size(value)


def resolve_config_path(path: Path, *, base: Path) -> Path:
    expanded = Path(str(path)).expanduser()
    if expanded.is_absolute():
        return expanded.resolve()
    return (base / expanded).resolve()
