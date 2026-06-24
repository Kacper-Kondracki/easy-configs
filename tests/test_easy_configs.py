from __future__ import annotations

import os
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
import unittest
from contextlib import redirect_stderr, redirect_stdout
from io import StringIO
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

import easy_config_manager as cc  # noqa: E402
import easy_config_manager.manifest as manifest_module  # noqa: E402
import easy_config_manager.modules as modules_module  # noqa: E402


class EasyConfigsTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory()
        self.root = Path(self.tempdir.name)
        self.repo = self.root / "repo"
        self.system_root = self.root / "system"
        self.home = self.root / "home"
        self.layout = cc.StoreLayout()
        self.repo.mkdir()
        self.system_root.mkdir()
        self.home.mkdir()
        self.git("init")
        self.git("config", "user.email", "test@example.invalid")
        self.git("config", "user.name", "Test User")

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def git(self, *args: str) -> None:
        subprocess.run(
            ["git", *args],
            cwd=self.repo,
            check=True,
            capture_output=True,
        )

    def write_repo_file(self, rel: str, content: bytes) -> None:
        path = self.repo / self.layout.store_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def write_system_file(self, rel: str, content: bytes) -> None:
        if rel.startswith("user/"):
            path = self.home / rel.removeprefix("user/")
        else:
            path = self.system_root / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)

    def commit_repo(self) -> None:
        self.git("add", ".")
        self.git("commit", "-m", "initial")

    def write_manifest(self, content: str) -> None:
        (self.repo / "managed-files.toml").write_text(content, encoding="utf-8")

    def tracked(self) -> list[cc.TrackedFile]:
        return cc.load_tracked_files(self.repo, self.layout)

    def inventory(self) -> list[cc.TrackedFile]:
        return cc.load_inventory_files(self.repo, self.layout, cc.DEFAULT_MANIFEST_PATH)

    def scan(self, *, dirty: set[Path] | None = None) -> list[cc.ScanResult]:
        return cc.scan_tracked_files(
            self.repo,
            self.tracked(),
            home=self.home,
            system_root=self.system_root,
            limits=cc.Limits(max_text_bytes=1024, max_binary_bytes=1024),
            dirty_paths=dirty,
        )

    def test_maps_tracked_paths_to_system_and_home(self) -> None:
        self.write_repo_file("etc/example.conf", b"old\n")
        self.write_repo_file("user/.config/app/config.toml", b"name = 'old'\n")
        self.write_system_file("etc/example.conf", b"new\n")
        self.write_system_file("user/.config/app/config.toml", b"name = 'new'\n")
        self.commit_repo()

        results = {result.tracked.managed_path.as_posix(): result for result in self.scan()}

        self.assertEqual(results["etc/example.conf"].status, cc.Status.CHANGED)
        self.assertEqual(
            results["etc/example.conf"].source_path,
            self.system_root / "etc/example.conf",
        )
        self.assertEqual(results["user/.config/app/config.toml"].status, cc.Status.CHANGED)
        self.assertEqual(
            results["user/.config/app/config.toml"].source_path,
            self.home / ".config/app/config.toml",
        )

    def test_rejects_binary_source_for_tracked_text_file(self) -> None:
        self.write_repo_file("etc/example.conf", b"text\n")
        self.write_system_file("etc/example.conf", b"\x00\xffbinary")
        self.commit_repo()

        result = self.scan()[0]

        self.assertEqual(result.status, cc.Status.KIND_MISMATCH)
        self.assertIn("expected text", result.detail)

    def test_pull_scan_marks_dirty_repo_target_as_blocking(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_system_file("etc/example.conf", b"system\n")
        self.commit_repo()
        (self.repo / "files/etc/example.conf").write_bytes(b"unstaged\n")

        dirty = cc.dirty_tracked_paths(self.repo)
        result = self.scan(dirty=dirty)[0]

        self.assertEqual(result.status, cc.Status.DIRTY_REPO_TARGET)

    def test_partial_pull_updates_safe_changes_and_keeps_problem_exit(self) -> None:
        self.write_repo_file("etc/changed.conf", b"repo\n")
        self.write_repo_file("etc/missing.conf", b"repo\n")
        self.write_system_file("etc/changed.conf", b"system\n")
        self.commit_repo()

        stdout = StringIO()
        stderr = StringIO()
        with redirect_stdout(stdout), redirect_stderr(stderr):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "pull",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                ]
            )

        self.assertEqual(exit_code, 2)
        self.assertEqual((self.repo / "files/etc/changed.conf").read_bytes(), b"system\n")
        self.assertEqual((self.repo / "files/etc/missing.conf").read_bytes(), b"repo\n")
        self.assertIn("MISSING-SOURCE", stdout.getvalue())
        self.assertIn("Partial pull", stderr.getvalue())

    def test_bundle_writes_manifest_and_tracked_files(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_system_file("etc/example.conf", b"repo\n")
        self.commit_repo()
        output_dir = self.root / "out"

        archive_path, copied_path, problems = cc.create_tar_bundle(
            self.repo,
            self.tracked(),
            output_dir=output_dir,
            archive_name="configs.tar.gz",
            copy_to=None,
            include_tools=False,
            max_entry_bytes=1024,
        )

        self.assertEqual(problems, [])
        self.assertIsNone(copied_path)
        self.assertTrue(archive_path.is_file())
        with tarfile.open(archive_path, "r:gz") as archive:
            names = set(archive.getnames())
        self.assertIn("configs/BUNDLE-MANIFEST.json", names)
        self.assertIn("configs/files/etc/example.conf", names)

    def test_bundle_command_defaults_to_workspace_bundles_directory(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.commit_repo()

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "bundle", "--name", "configs"])

        archive = self.repo / "bundles/configs.tar.zst"
        self.assertEqual(exit_code, 0)
        self.assertTrue(archive.is_file())
        self.assertIn(f"Bundle written: {archive}", stdout.getvalue())

    @unittest.skipUnless(shutil.which("zstd"), "zstd command is not installed")
    def test_tar_bundle_can_use_zstd_compression(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.commit_repo()

        archive_path, copied_path, problems = cc.create_tar_bundle(
            self.repo,
            self.tracked(),
            output_dir=self.root / "out",
            archive_name="configs",
            copy_to=None,
            include_tools=False,
            compression=cc.TarCompression.ZSTD,
            max_entry_bytes=1024,
        )

        self.assertEqual(problems, [])
        self.assertIsNone(copied_path)
        self.assertEqual(archive_path.name, "configs.tar.zst")
        self.assertTrue(archive_path.is_file())

    def test_tar_bundle_includes_portable_install_script_with_tools(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.commit_repo()

        archive_path, copied_path, problems = cc.create_tar_bundle(
            self.repo,
            self.tracked(),
            output_dir=self.root / "out",
            archive_name="configs",
            copy_to=None,
            include_tools=True,
            home=self.home,
            system_root=self.system_root,
            compression=cc.TarCompression.GZIP,
            max_entry_bytes=1024,
        )

        self.assertEqual(problems, [])
        self.assertIsNone(copied_path)
        with tarfile.open(archive_path, "r:gz") as archive:
            script_member = archive.getmember("configs/install-configs.sh")
            script = archive.extractfile(script_member)
            self.assertIsNotNone(script)
            assert script is not None
            text = script.read().decode("utf-8")
        self.assertEqual(script_member.mode & 0o777, 0o755)
        self.assertIn('repo_root="${script_dir}"', text)
        self.assertIn("install_root", text)
        self.assertIn('install -D -m "$mode"', text)

    def test_install_dry_run_blocks_overwriting_changed_live_file(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_system_file("etc/example.conf", b"system\n")
        self.commit_repo()

        results = cc.plan_install(
            self.repo,
            self.tracked(),
            home=self.home,
            system_root=self.system_root,
            limits=cc.Limits(max_text_bytes=1024, max_binary_bytes=1024),
            overwrite=False,
            create_parents=False,
        )

        self.assertEqual(results[0].status, cc.InstallStatus.BLOCKED_EXISTING_CHANGE)

    def test_manifest_generation_is_clean_and_append_friendly(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_repo_file("usr/local/bin/root-tool", b"#!/bin/sh\n")
        (self.repo / "files/usr/local/bin/root-tool").chmod(0o755)
        self.write_repo_file("user/.local/bin/tool", b"#!/bin/sh\n")
        (self.repo / "files/user/.local/bin/tool").chmod(0o755)
        self.commit_repo()

        text = cc.generate_manifest_text(
            self.repo,
            self.tracked(),
            home=self.home,
            system_root=self.system_root,
            mode_source="repo",
            include_kind=True,
        )

        self.assertIn(
            '"etc/example.conf"',
            text,
        )
        self.assertIn(
            '{ path = ".local/bin/tool", mode = "0755" }',
            text,
        )
        self.assertLess(
            text.index('path = "usr/local/bin/root-tool"'),
            text.index('path = ".local/bin/tool"'),
        )
        self.assertNotIn('mode = "0644"', text)
        self.assertNotIn('kind = "text"', text)

    @unittest.skipUnless(shutil.which("tombi"), "tombi command is not installed")
    def test_plain_manifest_generation_matches_tombi_formatting(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_repo_file("usr/local/bin/root-tool", b"#!/bin/sh\n")
        (self.repo / "files/usr/local/bin/root-tool").chmod(0o755)
        self.write_repo_file("user/.config/app/config.toml", b"name = 'app'\n")
        self.write_system_file("etc/example.conf", b"repo\n")
        self.write_system_file("usr/local/bin/root-tool", b"#!/bin/sh\n")
        self.write_system_file("user/.config/app/config.toml", b"name = 'app'\n")
        self.commit_repo()

        original_find_tombi = manifest_module.find_tombi_command
        manifest_module.find_tombi_command = lambda: None
        try:
            plain = cc.generate_manifest_text(
                self.repo,
                self.tracked(),
                home=self.home,
                system_root=self.system_root,
                mode_source="repo",
                include_kind=True,
            )
        finally:
            manifest_module.find_tombi_command = original_find_tombi

        tombi = cc.generate_manifest_text(
            self.repo,
            self.tracked(),
            home=self.home,
            system_root=self.system_root,
            mode_source="repo",
            include_kind=True,
        )

        self.assertEqual(plain, tombi)

    def test_manifest_generation_compacts_complete_config_directory(self) -> None:
        self.write_repo_file("user/.config/app/a.conf", b"a\n")
        self.write_repo_file("user/.config/app/b.conf", b"b\n")
        self.write_system_file("user/.config/app/a.conf", b"a\n")
        self.write_system_file("user/.config/app/b.conf", b"b\n")
        self.commit_repo()

        text = cc.generate_manifest_text(
            self.repo,
            self.tracked(),
            home=self.home,
            system_root=self.system_root,
            mode_source="repo",
            include_kind=True,
        )

        self.assertIn('directories = [\n  ".config/app",', text)
        self.assertNotIn('path = ".config/app/a.conf"', text)
        self.assertNotIn('kind = "text"', text)

    def test_manifest_generation_keeps_partial_config_directory_as_files(self) -> None:
        self.write_repo_file("user/.config/app/a.conf", b"a\n")
        self.write_system_file("user/.config/app/a.conf", b"a\n")
        self.write_system_file("user/.config/app/b.conf", b"b\n")
        self.commit_repo()

        text = cc.generate_manifest_text(
            self.repo,
            self.tracked(),
            home=self.home,
            system_root=self.system_root,
            mode_source="repo",
            include_kind=True,
        )

        self.assertIn('files = [\n  ".config/app/a.conf",', text)
        self.assertNotIn('directories = [\n  ".config/app",', text)

    def test_manifest_generation_keeps_single_complete_file_as_file(self) -> None:
        self.write_repo_file("user/.config/app/config.toml", b"name = 'app'\n")
        self.write_system_file("user/.config/app/config.toml", b"name = 'app'\n")
        self.commit_repo()

        text = cc.generate_manifest_text(
            self.repo,
            self.tracked(),
            home=self.home,
            system_root=self.system_root,
            mode_source="repo",
            include_kind=True,
        )

        self.assertIn('files = [\n  ".config/app/config.toml",', text)
        self.assertNotIn('directories = [\n  ".config/app",', text)

    def test_manifest_generation_compacts_complete_conf_d_directory(self) -> None:
        self.write_repo_file("etc/example.conf.d/a.conf", b"a\n")
        self.write_repo_file("etc/example.conf.d/b.conf", b"b\n")
        self.write_system_file("etc/example.conf.d/a.conf", b"a\n")
        self.write_system_file("etc/example.conf.d/b.conf", b"b\n")
        self.commit_repo()

        text = cc.generate_manifest_text(
            self.repo,
            self.tracked(),
            home=self.home,
            system_root=self.system_root,
            mode_source="repo",
            include_kind=True,
        )

        self.assertIn('directories = [\n  "etc/example.conf.d",', text)
        self.assertNotIn('path = "etc/example.conf.d/a.conf"', text)

    def test_manifest_generation_compacts_single_file_dot_d_directories(self) -> None:
        self.write_repo_file("etc/conf.d/example.conf", b"example\n")
        self.write_repo_file("etc/example.d/only.conf", b"only\n")
        self.write_system_file("etc/conf.d/example.conf", b"example\n")
        self.write_system_file("etc/example.d/only.conf", b"only\n")
        self.commit_repo()

        text = cc.generate_manifest_text(
            self.repo,
            self.tracked(),
            home=self.home,
            system_root=self.system_root,
            mode_source="repo",
            include_kind=True,
        )

        self.assertIn('"etc/conf.d"', text)
        self.assertIn('"etc/example.d"', text)
        self.assertNotIn('path = "etc/conf.d/example.conf"', text)
        self.assertNotIn('path = "etc/example.d/only.conf"', text)

    def test_manifest_generation_does_not_compact_nonstandard_modes(self) -> None:
        self.write_repo_file("user/.config/app/secret.conf", b"secret\n")
        (self.repo / "files/user/.config/app/secret.conf").chmod(0o600)
        self.write_system_file("user/.config/app/secret.conf", b"secret\n")
        self.commit_repo()

        text = cc.generate_manifest_text(
            self.repo,
            self.tracked(),
            home=self.home,
            system_root=self.system_root,
            mode_source="repo",
            include_kind=True,
        )

        self.assertIn(
            '{ path = ".config/app/secret.conf", mode = "0600" }',
            text,
        )
        self.assertNotIn('directories = [\n  ".config/app",', text)

    def test_manifest_pull_can_create_declared_missing_repo_file(self) -> None:
        self.write_manifest(
            """
[root]
files = [
  { path = "etc/new.conf", mode = "0600", kind = "text" },
]
""".lstrip()
        )
        self.write_system_file("etc/new.conf", b"system\n")

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "pull",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                ]
            )

        created = self.repo / "files/etc/new.conf"
        self.assertEqual(exit_code, 0)
        self.assertEqual(created.read_bytes(), b"system\n")
        self.assertEqual(stat.S_IMODE(created.stat().st_mode), 0o600)

    def test_manifest_install_uses_declared_mode(self) -> None:
        self.write_repo_file("user/.config/app/secret.conf", b"secret\n")
        self.write_manifest(
            """
[user]
files = [
  { path = ".config/app/secret.conf", mode = "0600", kind = "text" },
]
""".lstrip()
        )

        results = cc.plan_install(
            self.repo,
            self.inventory(),
            home=self.home,
            system_root=self.system_root,
            limits=cc.Limits(max_text_bytes=1024, max_binary_bytes=1024),
            overwrite=False,
            create_parents=True,
        )
        written = cc.apply_install(results, interactive=False)
        destination = self.home / ".config/app/secret.conf"

        self.assertEqual(written[0].status, cc.InstallStatus.CREATED)
        self.assertEqual(destination.read_bytes(), b"secret\n")
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o600)

    def test_manifest_defaults_mode_and_kind_to_common_text_file(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_manifest(
            """
[root]
files = [
  "etc/example.conf",
]
""".lstrip()
        )

        inventory = self.inventory()

        self.assertEqual(inventory[0].install_mode, 0o644)
        self.assertEqual(inventory[0].expected_kind, cc.FileKind.TEXT)

    def test_directory_manifest_pull_discovers_new_user_file(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  { path = ".config/app", kind = "text" },
]
""".lstrip()
        )
        self.write_repo_file("user/.config/app/existing.toml", b"repo\n")
        self.write_system_file("user/.config/app/existing.toml", b"system\n")
        self.write_system_file("user/.config/app/new.toml", b"new\n")
        self.commit_repo()

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "pull",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(
            (self.repo / "files/user/.config/app/existing.toml").read_bytes(),
            b"system\n",
        )
        self.assertEqual(
            (self.repo / "files/user/.config/app/new.toml").read_bytes(),
            b"new\n",
        )

    def test_directory_manifest_install_uses_user_copy_modes(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  { path = ".config/app", kind = "text" },
]
""".lstrip()
        )
        self.write_repo_file("user/.config/app/tool", b"#!/bin/sh\n")
        (self.repo / "files/user/.config/app/tool").chmod(0o755)

        results = cc.plan_install(
            self.repo,
            self.inventory(),
            home=self.home,
            system_root=self.system_root,
            limits=cc.Limits(max_text_bytes=1024, max_binary_bytes=1024),
            overwrite=False,
            create_parents=True,
        )
        written = cc.apply_install(results, interactive=False)
        destination = self.home / ".config/app/tool"

        self.assertEqual(written[0].status, cc.InstallStatus.CREATED)
        self.assertEqual(destination.read_bytes(), b"#!/bin/sh\n")
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o755)

    def test_scoped_root_and_user_manifest_sections_are_supported(self) -> None:
        self.write_manifest(
            """
[root]
files = [
  { path = "etc/example.conf", mode = "0644", kind = "text" },
]

[user]
files = [
  { path = ".config/app/config.toml", mode = "0600", kind = "text" },
]
""".lstrip()
        )
        self.write_repo_file("etc/example.conf", b"root\n")
        self.write_repo_file("user/.config/app/config.toml", b"user\n")

        inventory = {item.managed_path.as_posix(): item for item in self.inventory()}

        self.assertIn("etc/example.conf", inventory)
        self.assertIn("user/.config/app/config.toml", inventory)
        self.assertEqual(inventory["user/.config/app/config.toml"].install_mode, 0o600)

    def test_manifest_command_preserves_directory_batches(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  { path = ".config/app", kind = "text" },
]
""".lstrip()
        )
        self.write_repo_file("user/.config/app/config.toml", b"user\n")

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "manifest",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--dry-run",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertIn(
            'directories = [\n  ".config/app"',
            stdout.getvalue(),
        )
        self.assertNotIn('path = ".config/app/config.toml"', stdout.getvalue())

    def test_manifest_command_does_not_rewrite_unchanged_manifest(self) -> None:
        self.write_manifest(
            """
[root]
files = [
  "etc/example.conf",
]
""".lstrip()
        )
        self.write_repo_file("etc/example.conf", b"repo\n")
        manifest_path = self.repo / "managed-files.toml"
        with redirect_stdout(StringIO()):
            cc.main(["--workspace", str(self.repo), "manifest"])
        os.utime(manifest_path, (1_000_000_000, 1_000_000_000))
        before = manifest_path.stat().st_mtime_ns

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "manifest"])

        self.assertEqual(exit_code, 0)
        self.assertEqual(manifest_path.stat().st_mtime_ns, before)
        self.assertIn("Manifest unchanged", stdout.getvalue())

    def test_manifest_add_does_not_append_files_covered_by_directory_batches(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  { path = ".config/app", kind = "text" },
]
""".lstrip()
        )
        self.write_repo_file("user/.config/app/config.toml", b"user\n")
        self.commit_repo()

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "manifest",
                    "add",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--dry-run",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertIn('directories = [\n  ".config/app"', stdout.getvalue())
        self.assertNotIn("\nfiles = [\n", stdout.getvalue())
        self.assertNotIn('path = ".config/app/config.toml"', stdout.getvalue())

    def test_manifest_fmt_sorts_entries_by_scope_and_path(self) -> None:
        self.write_manifest(
            """
[user]
files = [
  ".config/app/z.toml",
]

[root]
files = [
  "etc/z.conf",
  "etc/a.conf",
]
""".lstrip()
        )
        self.write_repo_file("user/.config/app/z.toml", b"z\n")
        self.write_repo_file("etc/z.conf", b"z\n")
        self.write_repo_file("etc/a.conf", b"a\n")

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "manifest",
                    "fmt",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--dry-run",
                ]
            )

        text = stdout.getvalue()
        self.assertEqual(exit_code, 0)
        self.assertLess(text.index('"etc/a.conf"'), text.index('"etc/z.conf"'))
        self.assertLess(
            text.index('"etc/z.conf"'),
            text.index('".config/app/z.toml"'),
        )

    def test_removed_legacy_check_command_is_not_registered(self) -> None:
        stderr = StringIO()
        with redirect_stderr(stderr), self.assertRaises(SystemExit):
            cc.main(["--workspace", str(self.repo), "check"])

    def test_manifest_schema_command_writes_workspace_schemas(self) -> None:
        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "schemas"])

        self.assertEqual(exit_code, 0)
        self.assertTrue((self.repo / "schemas/managed-files.schema.json").is_file())
        self.assertTrue((self.repo / "schemas/managed-permissions.schema.json").is_file())
        self.assertIn("Schema written", stdout.getvalue())

    def test_check_manifest_reports_schema_warning_when_schema_missing(self) -> None:
        self.write_manifest(
            """
[root]
files = [
  "etc/example.conf",
]
""".lstrip()
        )
        self.write_repo_file("etc/example.conf", b"repo\n")

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "manifest", "check"])

        self.assertEqual(exit_code, 0)
        self.assertIn("WARNING schemas/managed-files.schema.json is missing", stdout.getvalue())

    def test_check_manifest_does_not_warn_for_explicit_default_mode(self) -> None:
        self.write_manifest(
            """
[root]
files = [
  { path = "etc/example.conf", mode = "0644" },
]
""".lstrip()
        )
        self.write_repo_file("etc/example.conf", b"repo\n")
        with redirect_stdout(StringIO()):
            cc.main(["--workspace", str(self.repo), "schemas"])

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "manifest", "check"])

        self.assertEqual(exit_code, 0)
        self.assertNotIn("explicitly sets default mode", stdout.getvalue())
        self.assertIn("Summary: manifest valid, 0 warning(s).", stdout.getvalue())

    def test_check_manifest_errors_when_declared_file_is_missing_from_repo(self) -> None:
        self.write_manifest(
            """
[root]
files = [
  "etc/missing.conf",
]
""".lstrip()
        )

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "manifest", "check"])

        self.assertEqual(exit_code, 2)
        self.assertIn("etc/missing.conf is declared in files but missing", stdout.getvalue())

    def test_check_manifest_errors_when_file_is_covered_by_directory(self) -> None:
        self.write_manifest(
            """
[root]
files = [
  "etc/app.d/extra.conf",
]
directories = [
  "etc/app.d",
]
""".lstrip()
        )
        self.write_repo_file("etc/app.d/extra.conf", b"extra\n")

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "manifest", "check"])

        self.assertEqual(exit_code, 2)
        self.assertIn("file etc/app.d/extra.conf is already covered", stdout.getvalue())

    def test_directory_ignore_excludes_directory_expansion_but_explicit_wins(self) -> None:
        self.write_manifest(
            """
[user]
files = [
  ".config/app/ignored.toml",
]
directories = [
  { path = ".config/app", ignore = ["ignored.toml"] },
]
""".lstrip()
        )
        self.write_repo_file("user/.config/app/kept.toml", b"kept\n")
        self.write_repo_file("user/.config/app/ignored.toml", b"explicit\n")

        inventory = {item.managed_path.as_posix(): item for item in self.inventory()}

        self.assertIn("user/.config/app/kept.toml", inventory)
        self.assertIn("user/.config/app/ignored.toml", inventory)
        self.assertEqual(len(inventory), 2)

    def test_directory_include_filters_directory_expansion(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  { path = ".config/app", include = ["*.toml"] },
]
""".lstrip()
        )
        self.write_repo_file("user/.config/app/config.toml", b"text\n")
        self.write_repo_file("user/.config/app/cache.bin", b"\x00\xff")

        inventory = {item.managed_path.as_posix() for item in self.inventory()}

        self.assertIn("user/.config/app/config.toml", inventory)
        self.assertNotIn("user/.config/app/cache.bin", inventory)

    def test_directory_include_then_ignore_filters_directory_expansion(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  { path = ".config/app", include = ["*.toml"], ignore = ["secret.toml"] },
]
""".lstrip()
        )
        self.write_repo_file("user/.config/app/config.toml", b"text\n")
        self.write_repo_file("user/.config/app/secret.toml", b"secret\n")

        inventory = {item.managed_path.as_posix() for item in self.inventory()}

        self.assertEqual(inventory, {"user/.config/app/config.toml"})

    def test_directory_include_rejects_unsafe_patterns(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  { path = ".config/app", include = ["../*.toml"] },
]
""".lstrip()
        )

        with self.assertRaises(ValueError):
            self.inventory()

    def test_directory_without_kind_infers_mixed_file_kinds(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  ".config/app",
]
""".lstrip()
        )
        self.write_repo_file("user/.config/app/config.toml", b"text\n")
        self.write_repo_file("user/.config/app/blob.bin", b"\x00\xff")

        inventory = {item.managed_path.as_posix(): item for item in self.inventory()}

        self.assertEqual(inventory["user/.config/app/config.toml"].expected_kind, cc.FileKind.TEXT)
        self.assertEqual(inventory["user/.config/app/blob.bin"].expected_kind, cc.FileKind.BINARY)

    def test_fish_module_expands_minimal_config(self) -> None:
        self.write_manifest(
            """
[modules]
fish = true
""".lstrip()
        )

        inventory = self.inventory()

        self.assertEqual(len(inventory), 1)
        self.assertEqual(inventory[0].managed_path.as_posix(), "user/.config/fish/config.fish")

    def test_packaged_module_definitions_are_curated(self) -> None:
        definitions = modules_module.load_module_definitions(self.repo)

        self.assertEqual(
            set(definitions),
            {"fish", "mpv", "qbittorrent", "theme", "vscode"},
        )

    def test_vscode_module_expands_settings_and_keybindings(self) -> None:
        self.write_manifest(
            """
[modules]
vscode = true
""".lstrip()
        )
        self.write_repo_file("user/.config/Code/User/settings.json", b"{}\n")
        self.write_repo_file("user/.config/Code/User/keybindings.json", b"[]\n")

        inventory = {item.managed_path.as_posix() for item in self.inventory()}

        self.assertEqual(
            inventory,
            {
                "user/.config/Code/User/settings.json",
                "user/.config/Code/User/keybindings.json",
            },
        )

    def test_modules_list_prints_available_modules(self) -> None:
        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "modules", "list"])

        self.assertEqual(exit_code, 0)
        self.assertIn("fish - Fish shell configuration.", stdout.getvalue())
        self.assertIn("vscode - Visual Studio Code user settings", stdout.getvalue())

    def test_modules_show_prints_options_and_paths(self) -> None:
        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "modules", "show", "vscode"])

        self.assertEqual(exit_code, 0)
        self.assertIn("Module: vscode", stdout.getvalue())
        self.assertIn("settings: boolean, default=true", stdout.getvalue())
        self.assertIn("keybindings: boolean, default=true", stdout.getvalue())
        self.assertIn("file user/.config/Code/User/settings.json", stdout.getvalue())
        self.assertIn("file user/.config/Code/User/keybindings.json", stdout.getvalue())

    def test_modules_suggest_reports_manifest_paths_covered_by_module(self) -> None:
        self.write_manifest(
            """
[user]
files = [
  ".config/Code/User/settings.json",
  ".config/Code/User/keybindings.json",
]
""".lstrip()
        )
        self.write_repo_file("user/.config/Code/User/settings.json", b"{}\n")
        self.write_repo_file("user/.config/Code/User/keybindings.json", b"[]\n")

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "modules", "suggest"])

        self.assertEqual(exit_code, 1)
        self.assertIn("vscode - Visual Studio Code user settings", stdout.getvalue())
        self.assertIn("[modules]", stdout.getvalue())
        self.assertIn("vscode = true", stdout.getvalue())
        self.assertIn("user/.config/Code/User/settings.json", stdout.getvalue())
        self.assertIn("user/.config/Code/User/keybindings.json", stdout.getvalue())

    def test_modules_suggest_reports_directory_covered_by_module_paths(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  ".config/fish",
]
""".lstrip()
        )

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "modules", "suggest"])

        self.assertEqual(exit_code, 1)
        self.assertIn("fish - Fish shell configuration.", stdout.getvalue())
        self.assertIn("[modules]", stdout.getvalue())
        self.assertIn(
            "fish = { completions = true, conf-d = true, functions = true, "
            "plugins = true, variables = true }",
            stdout.getvalue(),
        )
        self.assertIn("user/.config/fish", stdout.getvalue())

    def test_modules_suggest_reports_workspace_module_covered_by_directory(self) -> None:
        module_path = self.repo / "modules/demo.toml"
        module_path.parent.mkdir(parents=True, exist_ok=True)
        module_path.write_text(
            """
version = 1
kind = "demo"
description = "Demo workspace module."

[options]
extra = { type = "boolean", default = false }

[[files]]
path = "user/.config/demo/config.toml"
kind = "text"

[[directories]]
path = "user/.config/demo/extra"
option = "extra"
kind = "text"
""".lstrip(),
            encoding="utf-8",
        )
        self.write_manifest(
            """
[user]
directories = [
  ".config/demo",
]
""".lstrip()
        )

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "modules", "suggest"])

        self.assertEqual(exit_code, 1)
        self.assertIn("demo - Demo workspace module.", stdout.getvalue())
        self.assertIn("demo = { extra = true }", stdout.getvalue())
        self.assertIn("user/.config/demo", stdout.getvalue())

    def test_modules_optimize_removes_entries_covered_by_declared_module(self) -> None:
        self.write_manifest(
            """
[modules]
vscode = true

[user]
files = [
  ".config/Code/User/settings.json",
  ".config/Code/User/keybindings.json",
  ".config/Code/User/snippets/extra.json",
]
""".lstrip()
        )
        self.write_repo_file("user/.config/Code/User/settings.json", b"{}\n")
        self.write_repo_file("user/.config/Code/User/keybindings.json", b"[]\n")
        self.write_repo_file("user/.config/Code/User/snippets/extra.json", b"{}\n")

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "modules",
                    "optimize",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--dry-run",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertIn("[modules]\nvscode = true", stdout.getvalue())
        self.assertNotIn('".config/Code/User/settings.json"', stdout.getvalue())
        self.assertNotIn('".config/Code/User/keybindings.json"', stdout.getvalue())
        self.assertIn('".config/Code/User/snippets/extra.json"', stdout.getvalue())

    def test_modules_optimize_repairs_file_covered_by_module_directory(self) -> None:
        self.write_manifest(
            """
[modules]
mpv = { subdirectories = true }

[user]
files = [
  ".config/mpv/mpv.conf",
]
""".lstrip()
        )
        self.write_repo_file("user/.config/mpv/mpv.conf", b"profile=gpu\n")

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "modules",
                    "optimize",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--dry-run",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertIn("[modules]\nmpv = { subdirectories = true }", stdout.getvalue())
        self.assertNotIn('".config/mpv/mpv.conf"', stdout.getvalue())

    def test_modules_optimize_prefers_module_files_over_declared_directory(self) -> None:
        self.write_manifest(
            """
[user]
files = [
  ".cargo/config.toml",
]
directories = [
  ".config/mpv",
]

[modules]
mpv = true
""".lstrip()
        )
        self.write_repo_file("user/.cargo/config.toml", b"[net]\n")
        self.write_repo_file("user/.config/mpv/mpv.conf", b"profile=gpu\n")

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "modules",
                    "optimize",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                ]
            )

        self.assertEqual(exit_code, 0)
        text = (self.repo / "managed-files.toml").read_text(encoding="utf-8")
        self.assertIn("[modules]\nmpv = true", text)
        self.assertNotIn('".config/mpv"', text)
        self.assertIn("Module lock written:", stdout.getvalue())

    def test_modules_optimize_rejects_partially_covered_directory(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  ".config/mpv",
]

[modules]
mpv = true
""".lstrip()
        )
        self.write_repo_file("user/.config/mpv/mpv.conf", b"profile=gpu\n")
        self.write_repo_file("user/.config/mpv/scripts/autoload.lua", b"-- script\n")

        stderr = StringIO()
        with redirect_stderr(stderr):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "modules",
                    "optimize",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--dry-run",
                ]
            )

        self.assertEqual(exit_code, 2)
        self.assertIn(
            "cannot safely optimize directory user/.config/mpv",
            stderr.getvalue(),
        )

    def test_mpv_module_uses_single_subdirectory_switch(self) -> None:
        self.write_manifest(
            """
[modules]
mpv = { subdirectories = true }
""".lstrip()
        )
        self.write_repo_file("user/.config/mpv/scripts/autoload.lua", b"-- script\n")
        self.write_repo_file("user/.config/mpv/shaders/upscale.glsl", b"// shader\n")

        inventory = {item.managed_path.as_posix() for item in self.inventory()}

        self.assertIn("user/.config/mpv/mpv.conf", inventory)
        self.assertIn("user/.config/mpv/input.conf", inventory)
        self.assertIn("user/.config/mpv/scripts/autoload.lua", inventory)
        self.assertIn("user/.config/mpv/shaders/upscale.glsl", inventory)

    def test_mpv_module_skips_subdirectories_by_default(self) -> None:
        self.write_manifest(
            """
[modules]
mpv = true
""".lstrip()
        )
        self.write_repo_file("user/.config/mpv/scripts/autoload.lua", b"-- script\n")

        inventory = {item.managed_path.as_posix() for item in self.inventory()}

        self.assertIn("user/.config/mpv/mpv.conf", inventory)
        self.assertIn("user/.config/mpv/input.conf", inventory)
        self.assertNotIn("user/.config/mpv/scripts/autoload.lua", inventory)

    def test_workspace_module_definition_expands_without_python_changes(self) -> None:
        module_path = self.repo / "modules/demo.toml"
        module_path.parent.mkdir(parents=True, exist_ok=True)
        module_path.write_text(
            """
version = 1
kind = "demo"

[options]
config = { type = "boolean", default = true }
snippets = { type = "boolean", default = true }

[[files]]
path = "user/.config/demo/config.toml"
option = "config"
kind = "text"

[[directories]]
path = "user/.config/demo/snippets"
option = "snippets"
kind = "text"
""".lstrip(),
            encoding="utf-8",
        )
        self.write_manifest(
            """
[modules]
demo = true
""".lstrip()
        )
        self.write_repo_file("user/.config/demo/snippets/example.toml", b"name = 'demo'\n")

        inventory = {item.managed_path.as_posix() for item in self.inventory()}

        self.assertIn("user/.config/demo/config.toml", inventory)
        self.assertIn("user/.config/demo/snippets/example.toml", inventory)

    def test_workspace_module_definition_options_can_disable_paths(self) -> None:
        module_path = self.repo / "modules/demo.toml"
        module_path.parent.mkdir(parents=True, exist_ok=True)
        module_path.write_text(
            """
version = 1
kind = "demo"

[options]
config = { type = "boolean", default = true }
snippets = { type = "boolean", default = true }

[[files]]
path = "user/.config/demo/config.toml"
option = "config"
kind = "text"

[[directories]]
path = "user/.config/demo/snippets"
option = "snippets"
kind = "text"
""".lstrip(),
            encoding="utf-8",
        )
        self.write_manifest(
            """
[modules]
demo = { snippets = false }
""".lstrip()
        )
        self.write_repo_file("user/.config/demo/snippets/example.toml", b"name = 'demo'\n")

        inventory = {item.managed_path.as_posix() for item in self.inventory()}

        self.assertIn("user/.config/demo/config.toml", inventory)
        self.assertNotIn("user/.config/demo/snippets/example.toml", inventory)

    def test_workspace_module_definition_directory_include_filters_paths(self) -> None:
        module_path = self.repo / "modules/demo.toml"
        module_path.parent.mkdir(parents=True, exist_ok=True)
        module_path.write_text(
            """
version = 1
kind = "demo"

[[directories]]
path = "user/.config/demo/snippets"
include = ["*.toml"]
""".lstrip(),
            encoding="utf-8",
        )
        self.write_manifest(
            """
[modules]
demo = true
""".lstrip()
        )
        self.write_repo_file("user/.config/demo/snippets/example.toml", b"name = 'demo'\n")
        self.write_repo_file("user/.config/demo/snippets/blob.bin", b"\x00\xff")

        inventory = {item.managed_path.as_posix() for item in self.inventory()}

        self.assertIn("user/.config/demo/snippets/example.toml", inventory)
        self.assertNotIn("user/.config/demo/snippets/blob.bin", inventory)

    def test_manifest_refresh_write_updates_module_lock(self) -> None:
        self.write_manifest(
            """
[modules]
fish = true
""".lstrip()
        )

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "manifest",
                ]
            )

        self.assertEqual(exit_code, 0)
        lock = self.repo / "managed-modules.lock.toml"
        self.assertTrue(lock.is_file())
        self.assertIn("user/.config/fish/config.fish", lock.read_text(encoding="utf-8"))
        self.assertIn("Module lock written", stdout.getvalue())

        os.utime(lock, (1_000_000_000, 1_000_000_000))
        before = lock.stat().st_mtime_ns
        second_stdout = StringIO()
        with redirect_stdout(second_stdout):
            second_exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "manifest",
                ]
            )

        self.assertEqual(second_exit_code, 0)
        self.assertEqual(lock.stat().st_mtime_ns, before)
        self.assertIn("Module lock unchanged", second_stdout.getvalue())

    def test_schemas_include_strict_workspace_module_options(self) -> None:
        module_path = self.repo / "modules/demo.toml"
        module_path.parent.mkdir(parents=True, exist_ok=True)
        module_path.write_text(
            """
version = 1
kind = "demo"

[options]
snippets = { type = "boolean", default = true }

[[directories]]
path = "user/.config/demo/snippets"
option = "snippets"
""".lstrip(),
            encoding="utf-8",
        )

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "schemas"])

        schema_text = (self.repo / "schemas/managed-files.schema.json").read_text(
            encoding="utf-8"
        )
        self.assertEqual(exit_code, 0)
        self.assertIn('"demo"', schema_text)
        self.assertIn('"snippets"', schema_text)
        self.assertIn("Schema written", stdout.getvalue())

    def test_modules_new_creates_workspace_module_definition(self) -> None:
        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "modules",
                    "new",
                    "demo",
                    "--file",
                    "user/.config/demo/config.toml",
                    "--directory",
                    "user/.config/demo/snippets",
                ]
            )

        module_path = self.repo / "modules/demo.toml"
        text = module_path.read_text(encoding="utf-8")
        self.assertEqual(exit_code, 0)
        self.assertIn("#:schema ../schemas/module-definition.schema.json", text)
        self.assertIn('path = "user/.config/demo/config.toml"', text)
        self.assertIn('path = "user/.config/demo/snippets"', text)
        self.assertIn("Module written", stdout.getvalue())

    def test_check_manifest_errors_when_module_lock_is_missing(self) -> None:
        self.write_manifest(
            """
[modules]
fish = true
""".lstrip()
        )

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "manifest", "check"])

        self.assertEqual(exit_code, 2)
        self.assertIn("managed-modules.lock.toml is required", stdout.getvalue())

    def test_permissions_dry_run_prints_schema_comment(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_manifest(
            """
[root]
files = [
  "etc/example.conf",
]
""".lstrip()
        )

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "permissions",
                    "--dry-run",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertIn("#:schema ./schemas/managed-permissions.schema.json", stdout.getvalue())

    def test_permissions_records_directory_modes(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  ".config/app",
]
""".lstrip()
        )
        live_dir = self.home / ".config/app"
        live_dir.mkdir(parents=True)
        live_dir.chmod(0o700)

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "permissions",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--dry-run",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertIn("[user]", stdout.getvalue())
        self.assertIn("directories = [", stdout.getvalue())
        self.assertIn('{ path = ".config/app", mode = "0700" }', stdout.getvalue())

    def test_permissions_command_does_not_rewrite_unchanged_lock(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_manifest(
            """
[root]
files = [
  "etc/example.conf",
]
""".lstrip()
        )
        self.write_system_file("etc/example.conf", b"repo\n")
        permissions_path = self.repo / "managed-permissions.toml"
        with redirect_stdout(StringIO()):
            cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "permissions",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                ]
            )
        os.utime(permissions_path, (1_000_000_000, 1_000_000_000))
        before = permissions_path.stat().st_mtime_ns

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "permissions",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(permissions_path.stat().st_mtime_ns, before)
        self.assertIn("Permissions unchanged", stdout.getvalue())

    def test_install_uses_permission_lock_for_missing_directory(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  ".config/app",
]
""".lstrip()
        )
        (self.repo / "managed-permissions.toml").write_text(
            """
version = 1
source = "live"

[user]
directories = [
  { path = ".config/app", mode = "0700" },
]
""".lstrip(),
            encoding="utf-8",
        )

        with redirect_stdout(StringIO()):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "install",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                ]
            )

        destination = self.home / ".config/app"
        self.assertEqual(exit_code, 0)
        self.assertTrue(destination.is_dir())
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o700)

    def test_install_preserves_existing_directory_mode_by_default(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  ".config/app",
]
""".lstrip()
        )
        (self.repo / "managed-permissions.toml").write_text(
            """
version = 1
source = "live"

[user]
directories = [
  { path = ".config/app", mode = "0700" },
]
""".lstrip(),
            encoding="utf-8",
        )
        destination = self.home / ".config/app"
        destination.mkdir(parents=True)
        destination.chmod(0o755)

        with redirect_stdout(StringIO()):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "install",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o755)

    def test_install_locked_permission_mode_chmods_existing_directory(self) -> None:
        self.write_manifest(
            """
[user]
directories = [
  ".config/app",
]
""".lstrip()
        )
        (self.repo / "managed-permissions.toml").write_text(
            """
version = 1
source = "live"

[user]
directories = [
  { path = ".config/app", mode = "0700" },
]
""".lstrip(),
            encoding="utf-8",
        )
        destination = self.home / ".config/app"
        destination.mkdir(parents=True)
        destination.chmod(0o755)

        with redirect_stdout(StringIO()):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "install",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--permission-mode",
                    "locked",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual(stat.S_IMODE(destination.stat().st_mode), 0o700)

    def test_diff_command_prints_unified_diff_for_text_change(self) -> None:
        self.write_repo_file("etc/example.conf", b"old\n")
        self.write_system_file("etc/example.conf", b"new\n")
        self.commit_repo()

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "diff",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                ]
            )

        self.assertEqual(exit_code, 1)
        self.assertIn("--- repo/files/etc/example.conf", stdout.getvalue())
        self.assertIn("+new", stdout.getvalue())

    def test_install_cli_preflight_backup_before_overwrite(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_system_file("etc/example.conf", b"system\n")
        self.commit_repo()
        backup_dir = self.root / "backups"

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "install",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--backup-dir",
                    str(backup_dir),
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertEqual((self.system_root / "etc/example.conf").read_bytes(), b"repo\n")
        backup_path = backup_dir / self.system_root.relative_to("/") / "etc/example.conf"
        self.assertTrue(backup_path.is_file())
        self.assertIn("BACKED-UP", stdout.getvalue())

    def test_script_command_prints_full_safety_script(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_repo_file("user/.config/app/config.toml", b"repo\n")
        self.write_system_file("etc/example.conf", b"system\n")
        self.write_system_file("user/.config/app/config.toml", b"system\n")
        self.commit_repo()

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "script",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "-",
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertIn("set -euo pipefail", stdout.getvalue())
        self.assertIn("install_root", stdout.getvalue())
        self.assertIn("install_user", stdout.getvalue())
        self.assertIn("dry_run=0", stdout.getvalue())
        self.assertIn("-n|--dry-run)", stdout.getvalue())
        self.assertIn("DRY-RUN install", stdout.getvalue())
        self.assertIn('repo_root="${script_dir}"', stdout.getvalue())
        self.assertNotIn('${script_dir}/.', stdout.getvalue())
        self.assertIn('backup_root="${repo_root}/backups/', stdout.getvalue())
        self.assertIn(
            'install_root "0644" "files/etc/example.conf" "etc/example.conf"',
            stdout.getvalue(),
        )
        self.assertIn(
            'install_user "0644" "files/user/.config/app/config.toml" ".config/app/config.toml"',
            stdout.getvalue(),
        )
        self.assertIn('"${HOME}/${target}"', stdout.getvalue())
        self.assertIn('install -D -m "$mode"', stdout.getvalue())
        self.assertIn('permission_mode="preserve-live"', stdout.getvalue())
        self.assertIn('mode="$(stat -c "%a" -- "$destination")"', stdout.getvalue())
        self.assertIn("cp -p --", stdout.getvalue())
        self.assertNotIn(self.repo.as_posix(), stdout.getvalue())
        self.assertNotIn(self.home.as_posix(), stdout.getvalue())
        self.assertNotIn(self.system_root.as_posix(), stdout.getvalue())
        self.assertNotIn(".easy-configs-tmp", stdout.getvalue())

    def test_generated_install_script_dry_run_does_not_write(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_repo_file("user/.config/app/config.toml", b"repo\n")
        self.commit_repo()

        with redirect_stdout(StringIO()):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "script",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "install-configs.sh",
                ]
            )

        dry_home = self.root / "dry-home"
        dry_home.mkdir()
        result = subprocess.run(
            [str(self.repo / "install-configs.sh"), "--dry-run"],
            cwd=self.repo,
            env={**os.environ, "HOME": str(dry_home)},
            check=False,
            capture_output=True,
            text=True,
        )

        self.assertEqual(exit_code, 0)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("DRY-RUN install", result.stdout)
        self.assertIn("-> /etc/example.conf (mode 0644)", result.stdout)
        self.assertIn(f"-> {dry_home}/.config/app/config.toml (mode 0644)", result.stdout)
        self.assertFalse((dry_home / ".config/app/config.toml").exists())
        self.assertFalse((self.repo / "backups").exists())

    def test_script_written_in_subdirectory_uses_relative_repo_root(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_system_file("etc/example.conf", b"system\n")
        self.commit_repo()

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--workspace",
                    str(self.repo),
                    "script",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "scripts/install-configs.sh",
                ]
            )

        script = self.repo / "scripts/install-configs.sh"
        text = script.read_text(encoding="utf-8")
        self.assertEqual(exit_code, 0)
        self.assertIn('repo_root="$(cd -- "${script_dir}/.." && pwd)"', text)
        self.assertIn('backup_root="${repo_root}/backups/', text)
        self.assertIn('install_root "0644" "files/etc/example.conf" "etc/example.conf"', text)
        self.assertNotIn(self.repo.as_posix(), text)
        self.assertIn("Install script written", stdout.getvalue())

    def test_init_creates_git_workspace_layout(self) -> None:
        workspace = self.root / "workspace"

        stdout = StringIO()
        with redirect_stdout(stdout):
            init_exit = cc.main(["init", str(workspace)])
            check_exit = cc.main(["--workspace", str(workspace), "status"])

        self.assertEqual(init_exit, 0)
        self.assertEqual(check_exit, 0)
        self.assertTrue((workspace / ".git").is_dir())
        self.assertTrue((workspace / "files").is_dir())
        self.assertTrue((workspace / "bundles").is_dir())
        self.assertTrue((workspace / "easy-configs.toml").is_file())
        self.assertTrue((workspace / "managed-files.toml").is_file())
        self.assertIn("/bundles/", (workspace / ".gitignore").read_text(encoding="utf-8"))

    def test_workspace_config_supplies_runtime_defaults(self) -> None:
        self.write_repo_file("etc/example.conf", b"repo\n")
        self.write_system_file("etc/example.conf", b"system\n")
        self.commit_repo()
        (self.repo / "easy-configs.toml").write_text(
            "\n".join(
                [
                    'store_root = "files"',
                    'manifest = "managed-files.toml"',
                    f'home = "{self.home.as_posix()}"',
                    f'system_root = "{self.system_root.as_posix()}"',
                    "",
                ]
            ),
            encoding="utf-8",
        )

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["--workspace", str(self.repo), "status"])

        self.assertEqual(exit_code, 1)
        self.assertIn("CHANGED", stdout.getvalue())

    def test_man_command_prints_bundled_page(self) -> None:
        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["man", "print", "easy-configs"])

        self.assertEqual(exit_code, 0)
        self.assertIn(".TH EASY-CONFIGS 1", stdout.getvalue())
        self.assertIn("\\-\\-workspace", stdout.getvalue())

    def test_man_command_installs_bundled_pages(self) -> None:
        destination = self.root / "man1"

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["man", "install", str(destination)])

        self.assertEqual(exit_code, 0)
        self.assertTrue((destination / "easy-configs.1").is_file())
        self.assertIn("easy-configs.1", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
