from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tarfile
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "scripts" / "easy_configs.py"


class SmokeTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tempdir = tempfile.TemporaryDirectory(dir="/tmp", prefix="easy-configs-smoke-")
        self.root = Path(self.tempdir.name)
        self.repo = self.root / "workspace"
        self.home = self.root / "home"
        self.system_root = self.root / "system"
        self.home.mkdir()
        self.system_root.mkdir()

    def tearDown(self) -> None:
        self.tempdir.cleanup()

    def run_cli(self, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["PYTHONPATH"] = str(ROOT / "src")
        return subprocess.run(
            [sys.executable, str(CLI), *args],
            cwd=cwd or self.root,
            env=env,
            text=True,
            capture_output=True,
            check=False,
        )

    def git(self, *args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            ["git", *args],
            cwd=self.repo,
            text=True,
            capture_output=True,
            check=False,
        )

    def init_workspace(self) -> None:
        result = self.run_cli("init", str(self.repo))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.git("config", "user.email", "smoke@example.invalid")
        self.git("config", "user.name", "Smoke Test")

    def write_repo_file(self, rel: str, content: str, *, mode: int = 0o644) -> None:
        path = self.repo / "files" / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(content, encoding="utf-8")
        path.chmod(mode)

    def write_manifest(self, text: str) -> None:
        (self.repo / "managed-files.toml").write_text(text, encoding="utf-8")

    def commit_workspace(self) -> None:
        self.git("add", ".")
        result = self.git("commit", "-m", "smoke fixture")
        self.assertEqual(result.returncode, 0, result.stderr)

    def workspace_args(self) -> list[str]:
        return [
            "--workspace",
            str(self.repo),
            "install",
            "--home",
            str(self.home),
            "--system-root",
            str(self.system_root),
        ]

    def test_common_install_status_pull_and_bundle_flow(self) -> None:
        self.init_workspace()
        self.write_manifest(
            """
[root]
files = [
  "etc/example.conf",
]

[user]
files = [
  { path = ".config/app/config.toml", mode = "0600" },
]
""".lstrip()
        )
        self.write_repo_file("etc/example.conf", "enabled = true\n")
        self.write_repo_file("user/.config/app/config.toml", "theme = 'dark'\n", mode=0o600)
        self.commit_workspace()

        install = self.run_cli(*self.workspace_args())
        self.assertEqual(install.returncode, 0, install.stderr)
        self.assertEqual((self.system_root / "etc/example.conf").read_text(), "enabled = true\n")
        user_config = self.home / ".config/app/config.toml"
        self.assertEqual(user_config.read_text(), "theme = 'dark'\n")
        self.assertEqual(user_config.stat().st_mode & 0o777, 0o600)

        status = self.run_cli(
            "--workspace",
            str(self.repo),
            "status",
            "--home",
            str(self.home),
            "--system-root",
            str(self.system_root),
        )
        self.assertEqual(status.returncode, 0, status.stdout + status.stderr)

        (self.system_root / "etc/example.conf").write_text("enabled = false\n", encoding="utf-8")
        changed = self.run_cli(
            "--workspace",
            str(self.repo),
            "status",
            "--home",
            str(self.home),
            "--system-root",
            str(self.system_root),
        )
        self.assertEqual(changed.returncode, 1, changed.stdout + changed.stderr)
        self.assertIn("CHANGED", changed.stdout)

        pull = self.run_cli(
            "--workspace",
            str(self.repo),
            "pull",
            "--home",
            str(self.home),
            "--system-root",
            str(self.system_root),
        )
        self.assertEqual(pull.returncode, 0, pull.stdout + pull.stderr)
        self.assertEqual(
            (self.repo / "files/etc/example.conf").read_text(encoding="utf-8"),
            "enabled = false\n",
        )

        bundle = self.run_cli(
            "--workspace",
            str(self.repo),
            "bundle",
            "--gzip",
            "--configs-only",
            "--name",
            "smoke",
        )
        self.assertEqual(bundle.returncode, 0, bundle.stdout + bundle.stderr)
        archive_path = self.repo / "bundles/smoke.tar.gz"
        self.assertTrue(archive_path.is_file())
        with tarfile.open(archive_path, "r:gz") as archive:
            names = set(archive.getnames())
        self.assertIn("smoke/files/etc/example.conf", names)
        self.assertIn("smoke/BUNDLE-MANIFEST.json", names)

    def test_manifest_rejects_unsafe_paths_before_writing(self) -> None:
        self.init_workspace()
        self.write_manifest(
            """
[root]
files = [
  "../outside.conf",
]
""".lstrip()
        )
        self.write_repo_file("etc/placeholder.conf", "safe\n")
        self.commit_workspace()

        result = self.run_cli(
            "--workspace",
            str(self.repo),
            "status",
            "--home",
            str(self.home),
            "--system-root",
            str(self.system_root),
        )

        self.assertEqual(result.returncode, 2)
        self.assertIn("unsafe path", result.stderr)
        self.assertFalse((self.root / "outside.conf").exists())

    def test_install_refuses_to_overwrite_live_symlink(self) -> None:
        self.init_workspace()
        self.write_manifest(
            """
[user]
files = [
  ".config/app/config.toml",
]
""".lstrip()
        )
        self.write_repo_file("user/.config/app/config.toml", "repo\n")
        self.commit_workspace()
        outside = self.root / "outside-target"
        outside.write_text("outside\n", encoding="utf-8")
        destination = self.home / ".config/app/config.toml"
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.symlink_to(outside)

        result = self.run_cli(*self.workspace_args())

        self.assertEqual(result.returncode, 2, result.stdout + result.stderr)
        self.assertIn("UNSAFE-DESTINATION", result.stdout)
        self.assertEqual(outside.read_text(encoding="utf-8"), "outside\n")
        self.assertTrue(destination.is_symlink())

    def test_bundle_and_git_bundle_reject_path_traversal_names(self) -> None:
        self.init_workspace()
        self.write_manifest(
            """
[root]
files = [
  "etc/example.conf",
]
""".lstrip()
        )
        self.write_repo_file("etc/example.conf", "repo\n")
        self.commit_workspace()

        tar_result = self.run_cli(
            "--workspace",
            str(self.repo),
            "bundle",
            "--gzip",
            "--name",
            "../escape",
        )
        self.assertEqual(tar_result.returncode, 2)
        self.assertIn("tar bundle name must be a plain file name", tar_result.stderr)

        git_result = self.run_cli(
            "--workspace",
            str(self.repo),
            "git-bundle",
            "--name",
            "../escape",
        )
        self.assertEqual(git_result.returncode, 2)
        self.assertIn("git bundle name must be a plain file name", git_result.stderr)
        self.assertFalse((self.root / "escape.tar.gz").exists())
        self.assertFalse((self.root / "escape.bundle").exists())

    @unittest.skipUnless(shutil.which("bash"), "bash is required for generated-script smoke test")
    def test_generated_install_script_escapes_backtick_command_substitution(self) -> None:
        self.init_workspace()
        marker = self.root / "script-pwned"
        payload_path = f".config/app/`touch {marker}`"
        self.write_manifest(
            "\n".join(
                [
                    "[user]",
                    "files = [",
                    f"  {json.dumps(payload_path)},",
                    "]",
                    "",
                ]
            )
        )
        self.write_repo_file(f"user/{payload_path}", "repo\n")
        self.commit_workspace()

        script_path = self.repo / "install-configs.sh"
        generated = self.run_cli(
            "--workspace",
            str(self.repo),
            "script",
            str(script_path),
            "--home",
            str(self.home),
            "--system-root",
            str(self.system_root),
        )
        self.assertEqual(generated.returncode, 0, generated.stdout + generated.stderr)
        script = script_path.read_text(encoding="utf-8")
        self.assertIn("\\`touch", script)

        dry_run = subprocess.run(
            ["bash", str(script_path), "--dry-run"],
            cwd=self.repo,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(dry_run.returncode, 0, dry_run.stdout + dry_run.stderr)
        self.assertFalse(marker.exists())

    def test_directory_batch_pull_discovers_new_live_files_with_filters(self) -> None:
        self.init_workspace()
        self.write_manifest(
            "\n".join(
                [
                    "[user]",
                    "directories = [",
                    '  { path = ".config/app", kind = "text", '
                    'include = ["*.toml", "conf.d/*.conf"], '
                    'ignore = ["ignored.toml", "conf.d/skip.conf"] },',
                    "]",
                    "",
                ]
            )
        )
        self.commit_workspace()
        app_dir = self.home / ".config/app"
        app_dir.mkdir(parents=True)
        (app_dir / "settings.toml").write_text("enabled = true\n", encoding="utf-8")
        (app_dir / "ignored.toml").write_text("ignored = true\n", encoding="utf-8")
        (app_dir / "notes.txt").write_text("not included\n", encoding="utf-8")
        (app_dir / "conf.d").mkdir()
        (app_dir / "conf.d/extra.conf").write_text("extra\n", encoding="utf-8")
        (app_dir / "conf.d/skip.conf").write_text("skip\n", encoding="utf-8")

        pull = self.run_cli(
            "--workspace",
            str(self.repo),
            "pull",
            "--home",
            str(self.home),
            "--system-root",
            str(self.system_root),
        )

        self.assertEqual(pull.returncode, 0, pull.stdout + pull.stderr)
        self.assertEqual(
            (self.repo / "files/user/.config/app/settings.toml").read_text(encoding="utf-8"),
            "enabled = true\n",
        )
        self.assertEqual(
            (self.repo / "files/user/.config/app/conf.d/extra.conf").read_text(
                encoding="utf-8"
            ),
            "extra\n",
        )
        self.assertFalse((self.repo / "files/user/.config/app/ignored.toml").exists())
        self.assertFalse((self.repo / "files/user/.config/app/notes.txt").exists())
        self.assertFalse((self.repo / "files/user/.config/app/conf.d/skip.conf").exists())

    def test_manifest_refresh_preserves_module_declaration_and_writes_lock(self) -> None:
        self.init_workspace()
        self.write_manifest(
            """
[modules]
fish = { functions = true }
""".lstrip()
        )
        self.write_repo_file("user/.config/fish/config.fish", "set fish_greeting\n")
        self.write_repo_file("user/.config/fish/functions/prompt.fish", "function prompt\nend\n")
        self.commit_workspace()

        refresh = self.run_cli(
            "--workspace",
            str(self.repo),
            "manifest",
            "--home",
            str(self.home),
            "--system-root",
            str(self.system_root),
        )

        self.assertEqual(refresh.returncode, 0, refresh.stdout + refresh.stderr)
        manifest = (self.repo / "managed-files.toml").read_text(encoding="utf-8")
        self.assertIn("[modules]", manifest)
        self.assertIn("fish = { functions = true }", manifest)
        self.assertIn("functions = true", manifest)
        self.assertNotIn('path = ".config/fish/config.fish"', manifest)
        lock = self.repo / "managed-modules.lock.toml"
        self.assertTrue(lock.is_file())
        lock_text = lock.read_text(encoding="utf-8")
        self.assertIn('kind = "fish"', lock_text)
        self.assertIn('"user/.config/fish/functions"', lock_text)

    def test_install_update_creates_preflight_backup(self) -> None:
        self.init_workspace()
        self.write_manifest(
            """
[root]
files = [
  "etc/example.conf",
]
""".lstrip()
        )
        self.write_repo_file("etc/example.conf", "repo\n")
        live = self.system_root / "etc/example.conf"
        live.parent.mkdir(parents=True)
        live.write_text("live\n", encoding="utf-8")
        self.commit_workspace()
        backup_dir = self.root / "backups"

        install = self.run_cli(*self.workspace_args(), "--backup-dir", str(backup_dir))

        self.assertEqual(install.returncode, 0, install.stdout + install.stderr)
        self.assertIn("BACKED-UP", install.stdout)
        self.assertEqual(live.read_text(encoding="utf-8"), "repo\n")
        backups = list(backup_dir.rglob("example.conf"))
        self.assertEqual(len(backups), 1)
        self.assertEqual(backups[0].read_text(encoding="utf-8"), "live\n")

    def test_git_bundle_happy_path_creates_verifiable_bundle(self) -> None:
        self.init_workspace()
        self.write_manifest(
            """
[root]
files = [
  "etc/example.conf",
]
""".lstrip()
        )
        self.write_repo_file("etc/example.conf", "repo\n")
        self.commit_workspace()

        bundle = self.run_cli(
            "--workspace",
            str(self.repo),
            "git-bundle",
            "--name",
            "history",
        )

        self.assertEqual(bundle.returncode, 0, bundle.stdout + bundle.stderr)
        bundle_path = self.repo / "bundles/history.bundle"
        self.assertTrue(bundle_path.is_file())
        verified = subprocess.run(
            ["git", "bundle", "verify", str(bundle_path)],
            cwd=self.repo,
            text=True,
            capture_output=True,
            check=False,
        )
        self.assertEqual(verified.returncode, 0, verified.stdout + verified.stderr)

    def test_status_reports_kind_mismatch_and_size_limit_failures(self) -> None:
        self.init_workspace()
        self.write_manifest(
            """
[root]
files = [
  { path = "etc/text.conf", kind = "text" },
]

[user]
files = [
  { path = ".config/app/blob.bin", kind = "binary" },
]
""".lstrip()
        )
        self.write_repo_file("etc/text.conf", "repo\n")
        self.write_repo_file("user/.config/app/blob.bin", "repo\n")
        self.commit_workspace()
        text_source = self.system_root / "etc/text.conf"
        text_source.parent.mkdir(parents=True)
        text_source.write_bytes(b"\x00binary")
        blob_source = self.home / ".config/app/blob.bin"
        blob_source.parent.mkdir(parents=True)
        blob_source.write_bytes(b"0123456789")

        status = self.run_cli(
            "--workspace",
            str(self.repo),
            "status",
            "--home",
            str(self.home),
            "--system-root",
            str(self.system_root),
            "--max-binary-bytes",
            "4",
        )

        self.assertEqual(status.returncode, 2, status.stdout + status.stderr)
        self.assertIn("KIND-MISMATCH", status.stdout)
        self.assertIn("TOO-LARGE", status.stdout)


if __name__ == "__main__":
    unittest.main()
