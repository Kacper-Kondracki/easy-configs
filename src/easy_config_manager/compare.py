from __future__ import annotations

import hashlib
from pathlib import Path

from easy_config_manager.model import CompareStrategy


def contents_equal(left: bytes, right: bytes, strategy: CompareStrategy) -> bool:
    if strategy is CompareStrategy.HASH:
        return digest_bytes(left) == digest_bytes(right)
    return left == right


def digest_bytes(content: bytes) -> str:
    return hashlib.sha256(content).hexdigest()


def digest_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def cast_compare_strategy(value: str) -> CompareStrategy:
    for strategy in CompareStrategy:
        if value == strategy.value:
            return strategy
    raise ValueError(f"unsupported compare strategy: {value}")
