from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass

from easy_config_manager.install import write_install_result
from easy_config_manager.model import InstallResult


class InstallExecutor:
    def apply(self, results: Sequence[InstallResult]) -> list[InstallResult]:
        raise NotImplementedError


@dataclass(frozen=True)
class LocalInstallExecutor(InstallExecutor):
    def apply(self, results: Sequence[InstallResult]) -> list[InstallResult]:
        return [
            write_install_result(result, permission_mode="preserve-live")
            for result in results
            if result.is_change
        ]


@dataclass(frozen=True)
class DisabledPrivilegedInstallExecutor(InstallExecutor):
    def apply(self, results: Sequence[InstallResult]) -> list[InstallResult]:
        raise PermissionError("privileged install executor is intentionally disabled")
