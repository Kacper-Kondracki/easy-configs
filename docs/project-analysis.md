# EasyConfigs Project Analysis

This document describes the current shape of the project and the main remaining
work. It is not the user guide; normal usage lives in `README.md`, and
contributor commands live in `docs/development.md`.

## Current Shape

EasyConfigs is a packaged Python CLI for managing a separate Git-backed config
workspace. The CLI can be installed with `uv tool install .`, while the config
workspace is created wherever the user wants with:

```sh
easy-configs init ~/Projects/EasyConfigs
```

The workspace layout is intentionally simple:

- `managed-files.toml` declares the managed files and directory batches.
- `files/` mirrors selected live config files.
- `bundles/` is the default local output directory for tar and Git bundles.

Managed path mapping:

- `files/etc/...` maps to `/etc/...`
- `files/usr/...` maps to `/usr/...`
- `files/user/...` maps to `$HOME/...`

The package exposes two console scripts:

- `easy-configs`
- `easy-configs-bundle`

The main command set is:

- `init`
- `check`
- `pull`
- `install`
- `manifest`
- `bundle`
- `man`

## Packaging And Tooling

The project is in `uv` package mode with `uv_build`. It is installable as a
tool:

```sh
uv tool install .
uv tool install ".[format]"
```

The optional `format` extra installs Tombi into the same tool environment. When
Tombi is available, manifest generation uses it to format TOML. If Tombi is not
available, the built-in emitter still writes stable, valid TOML.

Development tooling currently includes:

- strict Pyright
- Ruff
- Tombi for `pyproject.toml`
- unit tests under `tests/`
- `groff -mandoc` validation for bundled man pages

`dist/`, `files/`, `bundles/`, and local generated manifests are ignored.

## Implemented Features

### Workspace Initialization

`easy-configs init [PATH]` creates a workspace directory, initializes Git,
creates `files/`, creates `bundles/`, writes `.gitignore`, and writes an initial
empty `managed-files.toml`.

Commands normally run from inside the workspace. They can also target a
workspace explicitly with `--repo`.

### Declarative Manifest

`managed-files.toml` is the primary inventory source when present. The preferred
form separates root paths from home paths:

```toml
[[root.files]]
path = "etc/example.conf"

[[user.files]]
path = ".config/example/config.toml"
mode = "0600"

[[user.directories]]
path = ".config/example/snippets"
```

Current manifest semantics:

- `mode = "0644"` is implicit for file entries.
- `kind = "text"` is implicit for files and directories.
- `mode` is intentionally not supported on directory entries.
- `kind` can be `text` or `binary`.
- older unscoped `[[files]]` and `[[directories]]` forms still parse.

Manifest generation now:

- groups entries as `root.files`, `root.directories`, `user.files`,
  `user.directories`
- omits implicit `0644` and `text`
- uses Tombi formatting when available
- smartly compacts complete `$HOME/.config/...` directories
- smartly compacts complete `/etc/*.conf.d` directories
- avoids compaction when the live directory contains extra untracked files
- avoids compaction when directory entries would lose meaningful mode
  information, such as `0600`

### Inventory Loading

If `managed-files.toml` exists, it is authoritative. Declared files can be
pulled from the live system even when they do not exist under `files/` yet.

Directory entries expand to files already present in the repo mirror. For
`check` and `pull`, they also inspect files present in the live source directory
so newly added files can be discovered.

If no manifest exists, the inventory falls back to Git-tracked files under
`files/`.

### Check

`easy-configs check` compares managed workspace files with live system paths.

It reports:

- unchanged files
- changed files
- missing source files
- missing repo targets
- unreadable sources or repo targets
- unsafe file types such as symlinks or non-regular files
- text/binary kind mismatches
- files that exceed size limits

It is read-only. Exit code `1` means changes were found; exit code `2` means a
safety or read problem was found.

### Pull

`easy-configs pull` previews copying live system changes into the workspace
mirror.

`easy-configs pull --apply` writes validated changes.

Safety behavior:

- dry-run by default
- checks dirty tracked paths before writing
- rechecks dirty targets immediately before writing
- refuses missing, unreadable, unsafe, oversized, or kind-mismatched sources by
  default
- writes through a temporary file and atomic replace
- copies source mode unless a manifest file entry declares a mode
- supports `--allow-partial` to apply safe changes while skipping unrelated
  problem paths

### Install

`easy-configs install` previews installing workspace files back onto the live
system.

`easy-configs install --apply` writes files.

Safety behavior:

- dry-run by default
- refuses to overwrite changed live files unless `--overwrite` is passed
- refuses missing parent directories unless `--create-parents` is passed
- supports `--interactive`
- validates repo source kind and size before writing
- uses manifest-declared modes for individual file entries
- uses user-level copy modes for directory batch entries

The install flow is functional and conservative, but it is still less polished
than check/pull.

### Bundling

`easy-configs bundle` and `easy-configs-bundle` create copyable artifacts.

Tar bundle behavior:

- default output directory is workspace-local `bundles/`
- includes managed files
- includes available project/workspace metadata such as `managed-files.toml`,
  README, source, scripts, `pyproject.toml`, and lockfile
- refuses symlinks, non-regular files, and entries above the configured size
  limit
- supports gzip by default
- supports zstd with `--compression zstd`, requiring the system `zstd` command

Git bundle behavior:

- includes committed Git history
- defaults to `--all`
- supports repeatable `--git-ref`
- refuses dirty worktrees unless `--allow-dirty` is passed

### Manual Pages

The package bundles `man(1)` pages:

- `easy-configs(1)`
- `easy-configs-bundle(1)`

`easy-configs man` can list, print, or install them. The default install target
is `~/.local/share/man/man1`. After installation, Fish can generate
completions from them with:

```sh
fish_update_completions
```

The wheel contains the man pages, and the installed wheel has been verified to
print and install them.

## Module Map

- `cli.py`: command-line interface and command dispatch
- `inventory.py`: manifest or Git-tracked inventory loading
- `manifest.py`: manifest parsing, default handling, compaction, and generation
- `scan.py`: repo-vs-system comparison and pull writes
- `install.py`: system installation planning and writes
- `bundle.py`: tar and Git bundle creation
- `git.py`: Git command wrappers
- `io_safety.py`: file classification, safe reads, and size parsing
- `manpages.py`: package-resource access and installation for bundled man pages
- `model.py`: shared dataclasses, enums, defaults, and layout rules
- `paths.py`: managed-path to live-path mapping

## What Works Well

The workspace split is now clear: the installed CLI is separate from the config
workspace. This makes `uv tool install` a natural distribution path and keeps
user config history independent from the source checkout.

The safety model is coherent. Writes require explicit flags, dirty repo targets
are guarded during pull, and install refuses changed destinations unless the
user opts in.

The manifest has become compact enough to maintain by hand while still being
explicit where it matters. The default `0644`/`text` behavior reduces noise, and
directory compaction avoids claiming partial live directories as fully managed.

The packaging story is now better than a source-only tool: console scripts,
optional formatter dependency, bundled man pages, wheel verification, and
workspace-local bundle defaults all line up.

## Current Limitations

### No Diff View

The tool reports that files changed and shows sizes, but it does not show a
unified diff. This is the biggest workflow gap before `pull --apply` and
`install --apply`.

Useful future command:

```sh
easy-configs diff
easy-configs diff --path user/.config/fish/config.fish
```

It should only show textual diffs for valid UTF-8 text files and summarize
binary changes without dumping content.

### Scan Reads Full File Contents

The current scan reads repo and live file contents before comparing. For the
current scope this is fine, but future improvements would help:

- reject oversized files from metadata before reading bytes
- avoid storing changed bytes during plain `check`
- reread selected files only during `pull --apply`
- use streaming hashes for large allowed files
- use `git cat-file --batch` in fallback inventory mode instead of one Git call
  per tracked file

### Install UX Is Conservative But Basic

Install has guardrails, but the recovery flow is still plain.

Possible improvements:

- show diffs before applying
- create backups before overwrites
- add `--backup-dir`
- richer interactive prompt with per-file choices
- final written/skipped/failed summary
- rollback plan for partial failure

### Manifest Validation Is Implicit

Manifest parsing validates duplicates, path safety, unsupported roots, and
overlaps, but there is no dedicated validation command.

A future `validate` command could report:

- duplicate or overlapping entries
- invalid roots
- missing repo files
- missing live files
- mode sanity issues
- text/binary mismatches
- declared entries not present in repo
- tracked fallback files not declared in the manifest

### No Path Or Tag Filtering

Most commands operate on the whole inventory. Useful near-term filtering:

```sh
--path user/.config/fish/config.fish
```

Tags or profiles would require manifest fields that do not exist yet.

### Directory Entries Are Non-Destructive

Directory entries discover and copy files, but they are not destructive sync
roots.

Current behavior:

- `check` and `pull` inspect repo mirror files and live source files
- `pull --apply` can create new repo files discovered in a directory batch
- `install` copies repo files into destination trees
- extra destination files are never deleted
- per-file modes are not represented for directory batches

This is a good default for config management, but it means directory entries are
not suitable when exact deletion/pruning semantics are desired.

### Privileged System Install Is Still Manual

System paths under `/etc` and `/usr` often need elevated permissions. The tool
does not attempt privilege escalation.

Possible future designs:

- emit exact commands for the user to run with `sudo`
- write a staged install plan
- support `--emit-shell-plan`
- add a separate privileged helper later

Avoid making the main tool silently escalate.

## Suggested Next Goals

1. Add a read-only `diff` command.
2. Add path filtering for check, pull, install, manifest, and bundle flows.
3. Improve install UX with diffs, backups, and better summaries.
4. Add a dedicated `validate` command for manifest and workspace consistency.
5. Optimize scan internals without changing behavior.
6. Add a report command for workspace audits before bundling or installing.

## Longer-Term Ideas

### Profiles Or Groups

Future manifest entries could support:

```toml
tags = ["shell", "fish"]
profiles = ["desktop"]
```

This could let the same workspace manage different machines or installation
modes. It should wait until basic diff/install flows are excellent.

### Bundle Verification

Tar bundles already include `BUNDLE-MANIFEST.json` with paths, sizes, and
SHA-256 hashes. A future verifier could check a bundle before copying it to a
new machine.

### Machine Audit Report

A report command could summarize:

- total managed files
- changed files
- missing files
- binary files
- executable files
- files declared but not present in repo
- files in repo but not declared

This would be useful before bundling or installing on another machine.
