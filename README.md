# EasyConfigs

Small `uv` project for safely tracking selected local config files.

The tool is built around dry runs, explicit writes, and a declarative file map.
It can compare live system files against the repo, pull live changes into the
repo mirror, install repo files back to the system, and create copyable bundles.
The CLI can be installed anywhere; the config workspace is just a Git repository
created with `easy-configs init`.

## Layout

Managed files live under `files/`:

- `files/etc/...` maps to `/etc/...`
- `files/usr/...` maps to `/usr/...`
- `files/user/...` maps to `$HOME/...`

`managed-files.toml` declares the paths the tool manages. The cleaner scoped
form separates root paths from home-directory paths:

```toml
[[root.files]]
path = "etc/example.conf"

[[user.files]]
path = ".config/example/config.toml"
mode = "0600"

[[user.directories]]
path = ".config/example/snippets"
```

Fields:

- `path`: for `root.*`, a root-relative path under `etc/` or `usr/`; for
  `user.*`, a home-relative path such as `.config/app/config.toml`
- `mode`: octal file mode to use when creating or installing an individual
  file; omitted means `0644`
- `kind`: `text` or `binary`; omitted means `text`

The older unscoped `[[files]]` and `[[directories]]` form still works. In that
form, paths are managed paths under `etc/`, `usr/`, or `user/`.

Directory entries are collapsed batches for semantic config directories. During
`check` and `pull`, they walk both the repo mirror and the live source directory,
so new files inside that directory can be discovered and pulled. During
`install` and tar bundling, they only use files already present in the repo.

Directory batches intentionally do not support `mode`. They are user-level copy
groups, roughly like copying a directory tree yourself. Git only preserves the
executable bit, tar preserves more metadata, and neither form represents system
ownership or ACLs. Keep permission-sensitive paths, secrets, executables, and
root-owned files as individual `[[root.files]]` or `[[user.files]]` entries when
the exact mode matters.

If `managed-files.toml` exists, it is the inventory source. If it does not exist,
the tool falls back to Git-tracked files under `files/`.

`easy-configs manifest` also compacts complete semantic config directories
where that does not change install behavior. It can collapse complete
`$HOME/.config/...` directories and complete `/etc/*.conf.d` directories. It
keeps individual files when the live directory contains extra untracked files or
when a file needs a mode that a directory entry cannot preserve.

## Install The CLI

Install the CLI from this checkout:

```sh
uv tool install .
```

Install it with the optional Tombi formatter available to manifest generation:

```sh
uv tool install ".[format]"
```

Check that the command is available:

```sh
easy-configs --help
```

## Create A Workspace

Create a config-tracking workspace wherever you keep local projects:

```sh
easy-configs init ~/Projects/EasyConfigs
cd ~/Projects/EasyConfigs
```

Commands default to the current Git worktree, so normal usage is from inside the
workspace:

```sh
easy-configs check
easy-configs pull
easy-configs bundle
```

You can also run the installed CLI from anywhere by passing the workspace path:

```sh
easy-configs --repo ~/Projects/EasyConfigs check
```

Relative workspace paths, such as bundle output directories, are resolved from
that repository. `--store-root` defaults to `files`. `--manifest` defaults to
`managed-files.toml`.

Install bundled man pages for local shell tooling:

```sh
easy-configs man --install
fish_update_completions
```

The default man-page destination is `~/.local/share/man/man1`. To install into
another directory, pass it explicitly:

```sh
easy-configs man --install ~/.local/share/man/man1
```

## Commands

### Init

Create a config-tracking workspace:

```sh
easy-configs init ~/Projects/EasyConfigs
cd ~/Projects/EasyConfigs
```

`init` creates the directory if needed, runs `git init`, creates `files/`,
`bundles/`, `.gitignore`, and an empty `managed-files.toml`. Run later commands
from inside that workspace, or pass `--repo ~/Projects/EasyConfigs`.

### Check

Compare managed repo files with their live system paths:

```sh
easy-configs check
```

Useful options:

```sh
easy-configs check --verbose
easy-configs --repo ~/Projects/EasyConfigs check
easy-configs check --max-text-bytes 2MiB --max-binary-bytes 5MiB
```

`check` is read-only. It reports changed, missing, unreadable, oversized, unsafe,
and kind-mismatched files.

### Pull

Preview copying live system changes into the repo mirror:

```sh
easy-configs pull
```

Apply after reviewing:

```sh
easy-configs pull --apply
```

Apply safe changes while skipping unrelated problem paths:

```sh
easy-configs pull --apply --allow-partial
```

If a file is declared in `managed-files.toml` but not present under `files/`,
`pull --apply` can create it from the live system after the normal validation
checks. Directory entries can also discover new files under the declared live
directory and create the matching repo mirror paths.

### Install

Preview installing the repo mirror back to the live system:

```sh
easy-configs install
```

Write files:

```sh
easy-configs install --apply
```

Useful install options:

```sh
easy-configs install --apply --overwrite
easy-configs install --apply --create-parents
easy-configs install --apply --interactive
```

`install` is conservative. It refuses changed live files unless `--overwrite` is
passed, refuses missing parent directories unless `--create-parents` is passed,
and uses `mode` from `managed-files.toml` when writing individual file entries.
Directory entries use user-level copy modes instead of per-file manifest modes.

### Manifest

Print a manifest generated from the current inventory:

```sh
easy-configs manifest
```

Write or refresh `managed-files.toml`:

```sh
easy-configs manifest --mode-source system --write
```

Generate without `kind` fields:

```sh
easy-configs manifest --no-kind
```

`--mode-source repo` uses modes from files under `files/`. `--mode-source system`
uses modes from live system files where possible and falls back to repo modes.
Generated manifests omit `mode = "0644"` and `kind = "text"` because those are
the manifest defaults.

### Bundle

Create a tar archive:

```sh
easy-configs bundle
```

Copy it to a mounted network drive:

```sh
easy-configs-bundle --copy-to /run/media/$USER/BackupDrive
```

Create a Git bundle instead of a tar archive:

```sh
easy-configs bundle --format git --copy-to /run/media/$USER/BackupDrive
```

Useful bundle options:

```sh
easy-configs bundle --name configs.tar.gz
easy-configs bundle --compression zstd
easy-configs bundle --no-include-tools
easy-configs bundle --format git --git-ref main
easy-configs bundle --format git --allow-dirty
```

Tar bundles default to `bundles/` inside the workspace. They include managed
files plus workspace metadata such as `managed-files.toml`, `README.md`, and
project files when those files exist. `--compression zstd` writes `.tar.zst`
archives and requires the `zstd` command. Git bundles include committed Git
history, not uncommitted changes, so dirty worktrees are refused unless
`--allow-dirty` is passed.

### Man Pages

List the bundled man pages:

```sh
easy-configs man
```

Print one page:

```sh
easy-configs man --print easy-configs
easy-configs man --print easy-configs-bundle
```

Install the pages into a `man1` directory:

```sh
easy-configs man --install
```

Fish can generate option completions from installed manual pages with
`fish_update_completions`.

## Exit Codes

- `0`: no changes or operation completed cleanly
- `1`: changes were found, but no write was requested
- `2`: safety problem, read/write problem, invalid input, or blocked operation

For example, `check` returns `1` when files differ and `2` when it finds missing
or unsafe paths.

## Safety Defaults

- `pull` and `install` are dry-run unless `--apply` is passed.
- Dirty repo targets are not overwritten by `pull`.
- Untracked repo targets are also treated as dirty for pull safety.
- Missing, unreadable, symlinked, or non-regular files are reported instead of
  crashing.
- Text files must stay valid UTF-8 text unless the manifest or tracked blob says
  the file is binary.
- Default size limits are `2MiB` for text files, `5MiB` for binary files, and
  `10MiB` per tar bundle entry.
- Git bundles refuse dirty worktrees by default.

## More Documentation

Contributor notes live in [`docs/development.md`](docs/development.md). Current
capabilities and possible future work are tracked in
[`docs/project-analysis.md`](docs/project-analysis.md).
