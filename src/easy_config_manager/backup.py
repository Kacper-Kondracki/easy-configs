from __future__ import annotations

import os
import shutil
import tempfile
from collections.abc import Sequence
from datetime import datetime
from pathlib import Path

from easy_config_manager.model import BackupPlan, BackupResult, InstallResult, InstallStatus


def default_backup_dir(repo: Path) -> Path:
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    return repo / "backups" / stamp


def plan_backups(results: Sequence[InstallResult], backup_dir: Path) -> list[BackupPlan]:
    plans: list[BackupPlan] = []
    for result in results:
        if result.status is not InstallStatus.WOULD_UPDATE:
            continue
        relative = absolute_path_fragment(result.destination_path)
        plans.append(
            BackupPlan(
                destination_path=result.destination_path,
                backup_path=backup_dir / relative,
            )
        )
    return plans


def create_preflight_backups(plans: Sequence[BackupPlan]) -> list[BackupResult]:
    results: list[BackupResult] = []
    for plan in plans:
        temporary: Path | None = None
        try:
            plan.backup_path.parent.mkdir(parents=True, exist_ok=True)
            fd, temporary_name = tempfile.mkstemp(
                prefix=f".{plan.backup_path.name}.tmp-",
                dir=plan.backup_path.parent,
            )
            os.close(fd)
            temporary = Path(temporary_name)
            shutil.copy2(plan.destination_path, temporary, follow_symlinks=False)
            temporary.replace(plan.backup_path)
        except OSError as exc:
            if temporary is not None:
                cleanup_path(temporary)
            results.append(
                BackupResult(
                    destination_path=plan.destination_path,
                    backup_path=plan.backup_path,
                    ok=False,
                    detail=str(exc),
                )
            )
            continue
        results.append(
            BackupResult(
                destination_path=plan.destination_path,
                backup_path=plan.backup_path,
                ok=True,
            )
        )
    return results


def absolute_path_fragment(path: Path) -> Path:
    if path.is_absolute():
        return Path(*path.parts[1:])
    return path


def cleanup_path(path: Path) -> None:
    try:
        path.unlink()
    except FileNotFoundError:
        pass
    except OSError:
        pass
