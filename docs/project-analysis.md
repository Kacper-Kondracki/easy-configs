# EasyConfigs Project Analysis

This document tracks the current implementation shape for contributors. Normal
usage belongs in `README.md`.

## Current Shape

EasyConfigs is a packaged Python CLI for managing a Git-backed config
workspace. The package exposes one console script:

- `easy-configs`

The workspace layout is:

- `easy-configs.toml`: workspace defaults
- `managed-files.toml`: managed file and directory declarations
- `managed-permissions.toml`: generated file and directory permission lock
- `managed-modules.lock.toml`: generated module expansion state
- `modules/*.toml`: workspace-local module definitions
- `schemas/`: workspace-local JSON Schemas
- `files/`: managed config mirror
- `bundles/`: default bundle output directory

Managed path mapping:

- `files/etc/...` maps to `/etc/...`
- `files/usr/...` maps to `/usr/...`
- `files/user/...` maps to `$HOME/...`

The main command set is:

- `init`
- `status`
- `diff`
- `pull`
- `install`
- `script`
- `bundle`
- `git-bundle`
- `manifest`
- `manifest add`
- `manifest fmt`
- `manifest regenerate`
- `manifest check`
- `schemas`
- `permissions`
- `modules`
- `modules list`
- `modules show`
- `modules suggest`
- `modules check`
- `modules optimize`
- `man`

## Manifest Semantics

Preferred manifest entries are scoped:

```toml
[root]
files = [
  "etc/example.conf",
]

[user]
files = [
  ".config/app/config.toml",
]
directories = [
  { path = ".config/app/snippets", include = ["*.toml"], ignore = ["cache/*"] },
]

[modules]
fish = true
```

Current semantics:

- `mode = "0644"` is implicit for file entries.
- `mode = "0755"` is implicit for directory entries.
- `kind = "text"` is implicit for file entries.
- omitted `kind` on directories means per-file inference.
- directory `include` selects relative leaf paths; omitted means all files.
- directory `ignore` excludes after includes.
- explicit file entries win over directory filters.
- legacy table-array manifest syntax is intentionally unsupported.
- modules are loaded from packaged or workspace TOML definitions and expand into
  normal entries.
- `modules suggest` and its `modules check` alias compare explicit manifest
  declarations with available module definitions and print replaceable coverage
  candidates.
- `modules optimize` removes explicit manifest declarations already covered by
  declared modules and rewrites the canonical manifest.

`manifest`, `manifest add`, and `manifest fmt` preserve
file-vs-directory-vs-module decisions. `manifest regenerate` rebuilds from repo
inventory and may compact directories. Single-file `conf.d` and `*.d`
directories are still treated as directory batches because those paths are
usually semantic include directories.

`managed-permissions.toml` records file and directory modes. Installs preserve
existing live permissions by default, use manifest or locked modes for missing
paths, and only rewrite existing modes when `--permission-mode locked` is used.

## Install Scripts

`script` generates a standalone Bash installer. Generated scripts resolve the
workspace relative to their own location, split root paths and user paths into
`install_root` and `install_user` calls, and use `$HOME` at runtime for
user-managed files. They support `--dry-run` and `-n`; dry runs validate repo
source files and print the planned backup/install operations without writing.

Tar bundles include a portable `install-configs.sh` helper when tool metadata is
included.

## Tooling

The project is in `uv` package mode with `uv_build`. Development checks are:

```sh
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv run python -m unittest discover -s tests
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv run ruff check .
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv run pyright
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv build
```

Tombi is optional at runtime through the `format` extra and is included in the
development dependency group.

## Module Map

- `cli.py`: command-line interface and workspace config plumbing
- `config.py`: `easy-configs.toml` parsing and defaults
- `manifest.py`: manifest parsing, generation, and conservative compaction
- `manifest_actions.py`: manifest refresh/add/regenerate/optimize helpers
- `manifest_validate.py`: schema and semantic validation
- `modules.py`: packaged and workspace module definition loading plus coverage suggestions/checks
- `schemas.py`: JSON Schema generation and validation
- `inventory.py`: manifest or Git-tracked inventory loading
- `scan.py`: repo-vs-system status and pull writes
- `install.py`: install planning and writes
- `install_script.py`: portable install script generation
- `bundle.py`: tar and Git bundle creation
- `permissions.py`: permission lock parsing and generation
- `manpages.py`: bundled man page access
