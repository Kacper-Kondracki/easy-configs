from __future__ import annotations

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
                    "--repo",
                    str(self.repo),
                    "pull",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--apply",
                    "--allow-partial",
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
            exit_code = cc.main(["--repo", str(self.repo), "bundle", "--name", "configs"])

        archive = self.repo / "bundles/configs.tar.gz"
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
            '[[root.files]]\npath = "etc/example.conf"',
            text,
        )
        self.assertIn(
            '[[user.files]]\npath = ".local/bin/tool"\nmode = "0755"',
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

        self.assertIn('[[user.directories]]\npath = ".config/app"', text)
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

        self.assertIn('[[user.files]]\npath = ".config/app/a.conf"', text)
        self.assertNotIn('[[user.directories]]\npath = ".config/app"', text)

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

        self.assertIn('[[root.directories]]\npath = "etc/example.conf.d"', text)
        self.assertNotIn('path = "etc/example.conf.d/a.conf"', text)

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
            '[[user.files]]\npath = ".config/app/secret.conf"\nmode = "0600"',
            text,
        )
        self.assertNotIn('[[user.directories]]\npath = ".config/app"', text)

    def test_manifest_pull_can_create_declared_missing_repo_file(self) -> None:
        self.write_manifest(
            """
[[files]]
path = "etc/new.conf"
mode = "0600"
kind = "text"
""".lstrip()
        )
        self.write_system_file("etc/new.conf", b"system\n")

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--repo",
                    str(self.repo),
                    "pull",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--apply",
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
[[files]]
path = "user/.config/app/secret.conf"
mode = "0600"
kind = "text"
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
[[root.files]]
path = "etc/example.conf"
""".lstrip()
        )

        inventory = self.inventory()

        self.assertEqual(inventory[0].install_mode, 0o644)
        self.assertEqual(inventory[0].expected_kind, cc.FileKind.TEXT)

    def test_directory_manifest_pull_discovers_new_user_file(self) -> None:
        self.write_manifest(
            """
[[user.directories]]
path = ".config/app"
kind = "text"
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
                    "--repo",
                    str(self.repo),
                    "pull",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                    "--apply",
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
[[user.directories]]
path = ".config/app"
kind = "text"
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
[[root.files]]
path = "etc/example.conf"
mode = "0644"
kind = "text"

[[user.files]]
path = ".config/app/config.toml"
mode = "0600"
kind = "text"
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
[[user.directories]]
path = ".config/app"
kind = "text"
""".lstrip()
        )
        self.write_repo_file("user/.config/app/config.toml", b"user\n")

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(
                [
                    "--repo",
                    str(self.repo),
                    "manifest",
                    "--home",
                    str(self.home),
                    "--system-root",
                    str(self.system_root),
                ]
            )

        self.assertEqual(exit_code, 0)
        self.assertIn(
            '[[user.directories]]\npath = ".config/app"',
            stdout.getvalue(),
        )
        self.assertNotIn('path = ".config/app/config.toml"', stdout.getvalue())

    def test_init_creates_git_workspace_layout(self) -> None:
        workspace = self.root / "workspace"

        stdout = StringIO()
        with redirect_stdout(stdout):
            init_exit = cc.main(["init", str(workspace)])
            check_exit = cc.main(["--repo", str(workspace), "check"])

        self.assertEqual(init_exit, 0)
        self.assertEqual(check_exit, 0)
        self.assertTrue((workspace / ".git").is_dir())
        self.assertTrue((workspace / "files").is_dir())
        self.assertTrue((workspace / "bundles").is_dir())
        self.assertTrue((workspace / "managed-files.toml").is_file())
        self.assertIn("/bundles/", (workspace / ".gitignore").read_text(encoding="utf-8"))

    def test_man_command_prints_bundled_page(self) -> None:
        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["man", "--print", "easy-configs"])

        self.assertEqual(exit_code, 0)
        self.assertIn(".TH EASY-CONFIGS 1", stdout.getvalue())
        self.assertIn("\\-\\-repo", stdout.getvalue())

    def test_man_command_installs_bundled_pages(self) -> None:
        destination = self.root / "man1"

        stdout = StringIO()
        with redirect_stdout(stdout):
            exit_code = cc.main(["man", "--install", str(destination)])

        self.assertEqual(exit_code, 0)
        self.assertTrue((destination / "easy-configs.1").is_file())
        self.assertTrue((destination / "easy-configs-bundle.1").is_file())
        self.assertIn("fish_update_completions", stdout.getvalue())


if __name__ == "__main__":
    unittest.main()
