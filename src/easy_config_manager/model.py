from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from pathlib import Path

DEFAULT_STORE_ROOT = Path("files")
DEFAULT_CONFIG_PATH = Path("easy-configs.toml")
DEFAULT_MANIFEST_PATH = Path("managed-files.toml")
DEFAULT_PERMISSIONS_PATH = Path("managed-permissions.toml")
DEFAULT_MODULE_LOCK_PATH = Path("managed-modules.lock.toml")
DEFAULT_MODULE_DEFINITIONS_ROOT = Path("modules")
DEFAULT_SCHEMA_ROOT = Path("schemas")
DEFAULT_BUNDLE_OUTPUT_DIR = Path("bundles")
DEFAULT_FILE_MODE = 0o644
DEFAULT_DIRECTORY_MODE = 0o755
DEFAULT_MAX_TEXT_BYTES = 2 * 1024 * 1024
DEFAULT_MAX_BINARY_BYTES = 5 * 1024 * 1024
DEFAULT_MAX_BUNDLE_ENTRY_BYTES = 10 * 1024 * 1024
SUPPORTED_MANAGED_ROOTS = frozenset({"etc", "usr", "user"})


class FileKind(Enum):
    TEXT = "text"
    BINARY = "binary"


class GitBundleMode(Enum):
    ALL = "all"
    REFS = "refs"


class TarCompression(Enum):
    GZIP = "gzip"
    ZSTD = "zstd"


class ColorMode(Enum):
    AUTO = "auto"
    ALWAYS = "always"
    NEVER = "never"


class CompareStrategy(Enum):
    CONTENT = "content"
    HASH = "hash"
    FULL_BYTES = "full-bytes"


class ManifestSeverity(Enum):
    ERROR = "error"
    WARNING = "warning"


class Status(Enum):
    SAME = "same"
    CHANGED = "changed"
    UPDATED = "updated"
    DIRTY_REPO_TARGET = "dirty-repo-target"
    KIND_MISMATCH = "kind-mismatch"
    MISSING_REPO_TARGET = "missing-repo-target"
    MISSING_SOURCE = "missing-source"
    TOO_LARGE = "too-large"
    UNREADABLE_REPO_TARGET = "unreadable-repo-target"
    UNREADABLE_SOURCE = "unreadable-source"
    UNSAFE_REPO_TARGET = "unsafe-repo-target"
    UNSUPPORTED_REPO_PATH = "unsupported-repo-path"
    UNSUPPORTED_SOURCE_TYPE = "unsupported-source-type"
    WRITE_FAILED = "write-failed"

    @property
    def is_write_failure(self) -> bool:
        return self is Status.WRITE_FAILED


class InstallStatus(Enum):
    SAME = "same"
    WOULD_CREATE = "would-create"
    WOULD_UPDATE = "would-update"
    WOULD_CHMOD = "would-chmod"
    CREATED = "created"
    UPDATED = "updated"
    CHMODDED = "chmodded"
    BLOCKED_EXISTING_CHANGE = "blocked-existing-change"
    KIND_MISMATCH = "kind-mismatch"
    MISSING_PARENT = "missing-parent"
    TOO_LARGE = "too-large"
    UNREADABLE_REPO_SOURCE = "unreadable-repo-source"
    UNREADABLE_DESTINATION = "unreadable-destination"
    UNSAFE_DESTINATION = "unsafe-destination"
    WRITE_FAILED = "write-failed"
    SKIPPED = "skipped"

    @classmethod
    def problem_statuses(cls) -> set[InstallStatus]:
        return {
            cls.BLOCKED_EXISTING_CHANGE,
            cls.KIND_MISMATCH,
            cls.MISSING_PARENT,
            cls.TOO_LARGE,
            cls.UNREADABLE_REPO_SOURCE,
            cls.UNREADABLE_DESTINATION,
            cls.UNSAFE_DESTINATION,
            cls.WRITE_FAILED,
        }

    @classmethod
    def change_statuses(cls) -> set[InstallStatus]:
        return {
            cls.WOULD_CREATE,
            cls.WOULD_UPDATE,
            cls.WOULD_CHMOD,
            cls.CREATED,
            cls.UPDATED,
            cls.CHMODDED,
        }


PROBLEM_STATUSES = {
    Status.DIRTY_REPO_TARGET,
    Status.KIND_MISMATCH,
    Status.MISSING_REPO_TARGET,
    Status.MISSING_SOURCE,
    Status.TOO_LARGE,
    Status.UNREADABLE_REPO_TARGET,
    Status.UNREADABLE_SOURCE,
    Status.UNSAFE_REPO_TARGET,
    Status.UNSUPPORTED_REPO_PATH,
    Status.UNSUPPORTED_SOURCE_TYPE,
    Status.WRITE_FAILED,
}


@dataclass(frozen=True)
class StoreLayout:
    store_root: Path = DEFAULT_STORE_ROOT

    @classmethod
    def from_user_input(cls, value: str | Path) -> StoreLayout:
        store_root = Path(value)
        if store_root.is_absolute():
            raise ValueError("store root must be relative to the repository")
        if ".." in store_root.parts:
            raise ValueError("store root must not contain '..'")
        if not store_root.parts:
            raise ValueError("store root must not be empty")
        return cls(store_root)

    def managed_path_for(self, repo_path: Path) -> Path | None:
        if repo_path.is_absolute() or ".." in repo_path.parts:
            return None
        try:
            managed_path = repo_path.relative_to(self.store_root)
        except ValueError:
            return None
        if not managed_path.parts or managed_path.parts[0] not in SUPPORTED_MANAGED_ROOTS:
            return None
        return managed_path

    def repo_path_for(self, managed_path: Path) -> Path | None:
        if managed_path.is_absolute() or ".." in managed_path.parts:
            return None
        if not managed_path.parts or managed_path.parts[0] not in SUPPORTED_MANAGED_ROOTS:
            return None
        return self.store_root / managed_path


@dataclass(frozen=True)
class Limits:
    max_text_bytes: int = DEFAULT_MAX_TEXT_BYTES
    max_binary_bytes: int = DEFAULT_MAX_BINARY_BYTES

    def limit_for(self, kind: FileKind) -> int:
        if kind is FileKind.TEXT:
            return self.max_text_bytes
        return self.max_binary_bytes


@dataclass(frozen=True)
class ManagedFileDeclaration:
    managed_path: Path
    repo_path: Path
    mode: int
    kind: FileKind | None = None
    explicit_mode: bool = False

    @property
    def git_mode(self) -> str:
        if self.mode & 0o111:
            return "100755"
        return "100644"


@dataclass(frozen=True)
class ManagedDirectoryDeclaration:
    managed_path: Path
    repo_path: Path
    mode: int = DEFAULT_DIRECTORY_MODE
    kind: FileKind | None = None
    include: tuple[str, ...] = ()
    ignore: tuple[str, ...] = ()
    explicit_mode: bool = False


@dataclass(frozen=True)
class ManagedModuleDeclaration:
    kind: str
    name: str
    props: dict[str, object]
    ignore: tuple[str, ...] = ()


@dataclass(frozen=True)
class TrackedFile:
    repo_path: Path
    managed_path: Path
    git_mode: str
    object_id: str
    expected_kind: FileKind | None
    install_mode: int | None = None
    install_mode_explicit: bool = False
    declared: bool = False
    origin: str | None = None


@dataclass(frozen=True)
class TrackedDirectory:
    repo_path: Path
    managed_path: Path
    install_mode: int = DEFAULT_DIRECTORY_MODE
    install_mode_explicit: bool = False
    declared: bool = True
    origin: str | None = None


@dataclass(frozen=True)
class SourceSnapshot:
    path: Path
    size: int
    kind: FileKind
    content: bytes


@dataclass(frozen=True)
class ScanResult:
    tracked: TrackedFile
    source_path: Path | None
    status: Status
    detail: str = ""
    repo_size: int | None = None
    source_size: int | None = None
    content: bytes | None = None

    @property
    def is_problem(self) -> bool:
        return self.status in PROBLEM_STATUSES

    @property
    def is_change(self) -> bool:
        return self.status is Status.CHANGED


@dataclass(frozen=True)
class InstallResult:
    tracked: TrackedFile
    destination_path: Path
    status: InstallStatus
    detail: str = ""
    source_size: int | None = None
    destination_size: int | None = None
    content: bytes | None = None
    needs_parent_creation: bool = False
    backup_path: Path | None = None

    @property
    def is_problem(self) -> bool:
        return self.status in InstallStatus.problem_statuses()

    @property
    def is_change(self) -> bool:
        return self.status in InstallStatus.change_statuses()

    @property
    def repo_path(self) -> Path:
        return self.tracked.repo_path

    def with_status(self, status: InstallStatus, detail: str = "") -> InstallResult:
        return replace(self, status=status, detail=detail)

    @classmethod
    def placeholder(cls, status: InstallStatus, detail: str) -> InstallResult:
        return cls(
            tracked=TrackedFile(
                repo_path=Path("<unknown>"),
                managed_path=Path("<unknown>"),
                git_mode="100644",
                object_id="",
                expected_kind=FileKind.TEXT,
                install_mode=None,
                install_mode_explicit=False,
                declared=False,
                origin=None,
            ),
            destination_path=Path("<unknown>"),
            status=status,
            detail=detail,
        )


@dataclass(frozen=True)
class DirectoryInstallResult:
    tracked: TrackedDirectory
    destination_path: Path
    status: InstallStatus
    detail: str = ""
    current_mode: int | None = None
    target_mode: int | None = None

    @property
    def is_problem(self) -> bool:
        return self.status in InstallStatus.problem_statuses()

    @property
    def is_change(self) -> bool:
        return self.status in InstallStatus.change_statuses()

    def with_status(self, status: InstallStatus, detail: str = "") -> DirectoryInstallResult:
        return replace(self, status=status, detail=detail)


@dataclass(frozen=True)
class BundleEntry:
    rel_path: Path
    source_path: Path
    size: int
    sha256: str


@dataclass(frozen=True)
class ManifestDiagnostic:
    severity: ManifestSeverity
    message: str
    path: Path | None = None


@dataclass(frozen=True)
class BackupPlan:
    destination_path: Path
    backup_path: Path


@dataclass(frozen=True)
class BackupResult:
    destination_path: Path
    backup_path: Path
    ok: bool
    detail: str = ""
