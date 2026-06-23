from __future__ import annotations

import shutil
from importlib import resources
from pathlib import Path

MANPAGE_NAMES = ("easy-configs.1", "easy-configs-bundle.1")


def default_man_dir() -> Path:
    return Path.home() / ".local/share/man/man1"


def read_manpage(name: str) -> str:
    if name not in MANPAGE_NAMES:
        raise ValueError(f"unknown man page: {name}")
    resource = resources.files("easy_config_manager").joinpath("man", name)
    return resource.read_text(encoding="utf-8")


def install_manpages(destination: Path) -> list[Path]:
    destination.mkdir(parents=True, exist_ok=True)
    installed: list[Path] = []

    for name in MANPAGE_NAMES:
        target = destination / name
        source = resources.files("easy_config_manager").joinpath("man", name)
        with resources.as_file(source) as source_path:
            shutil.copy2(source_path, target)
        installed.append(target)

    return installed
