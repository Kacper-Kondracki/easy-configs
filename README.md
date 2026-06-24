# EasyConfigs

Small `uv` project for safely tracking selected local config files in a Git
workspace.

The CLI can compare live files with a workspace mirror, show diffs, pull live
changes into the mirror, install workspace files back to the system with
backups, create install scripts, refresh schema-backed manifests, and make
copyable bundles.

## Install

Install from this checkout:

```sh
uv tool install .
```

Install with the optional Tombi formatter available to manifest generation:

```sh
uv tool install ".[format]"
```

## Workspace

Create a workspace wherever you keep local projects:

```sh
easy-configs init ~/Projects/EasyConfigs
cd ~/Projects/EasyConfigs
```

Commands normally run from inside the workspace. From elsewhere, pass the
workspace path:

```sh
easy-configs --workspace ~/Projects/EasyConfigs status
```

`init` creates `easy-configs.toml`, `managed-files.toml`, `files/`, `bundles/`,
`modules/`, `schemas/`, and a Git repository if one is not already present.

The config file stores everyday defaults:

```toml
store_root = "files"
manifest = "managed-files.toml"
home = "~"
system_root = "/"

[limits]
text = "2MiB"
binary = "5MiB"
bundle_entry = "10MiB"

[bundle]
output_dir = "bundles"
compression = "zstd"
include_tools = true
```

## Manifest

Managed files live under `files/`:

- `files/etc/...` maps to `/etc/...`
- `files/usr/...` maps to `/usr/...`
- `files/user/...` maps to `$HOME/...`

`managed-files.toml` declares what the tool manages:

```toml
#:schema ./schemas/managed-files.schema.json

[root]
files = [
  "etc/example.conf",
]

[user]
files = [
  { path = ".config/app/config.toml", mode = "0600" },
]
directories = [
  { path = ".config/app/snippets", include = ["*.toml"], ignore = ["cache/*"] },
]

[modules]
fish = true
```

Fields:

- `path`: root entries are relative to `/`; user entries are relative to `$HOME`
- `mode`: octal install mode; omitted means `0644` for files and `0755` for
  directories
- `kind`: `text` or `binary`; omitted means text for files and per-file
  inference for directories
- `include`: relative glob patterns for directory entries; omitted means all
  files
- `ignore`: relative glob patterns excluded after `include`

Explicit file entries win over directory filters. Legacy table-array manifest
syntax is intentionally unsupported.

`managed-permissions.toml` is a generated permission lock. By default,
`install` and generated install scripts preserve permissions on paths that
already exist, while using manifest or locked modes for new files and
directories. Pass `--permission-mode locked` to enforce locked modes on
existing paths.

## Commands

Inspect live state:

```sh
easy-configs status
easy-configs diff
```

Copy safe live changes into the workspace:

```sh
easy-configs pull
easy-configs pull --dry-run
```

Install workspace files onto the live system:

```sh
easy-configs install
easy-configs install --dry-run
```

Generate a portable install script. The script resolves the workspace relative
to its own location, uses `$HOME` for user-managed files, and supports its own
dry-run mode:

```sh
easy-configs script
easy-configs script ./install-configs.sh
easy-configs script -
./install-configs.sh --dry-run
```

Maintain manifests and generated metadata:

```sh
easy-configs manifest
easy-configs manifest add
easy-configs manifest fmt
easy-configs manifest regenerate
easy-configs manifest check
easy-configs schemas
easy-configs permissions
easy-configs modules list
easy-configs modules show vscode
easy-configs modules suggest
easy-configs modules check
easy-configs modules optimize
```

Create bundles:

```sh
easy-configs bundle
easy-configs bundle /run/media/$USER/BackupDrive
easy-configs git-bundle
easy-configs git-bundle /run/media/$USER/BackupDrive
```

Tar bundles include the managed files, tool metadata, and a portable
`install-configs.sh` helper unless `--configs-only` is used.

Print or install manual pages:

```sh
easy-configs man print easy-configs
easy-configs man install
```

Normal help stays focused. Use `--help-all` to show advanced overrides for
testing or unusual workspaces.

## Modules

Modules are declarative shortcuts that expand into ordinary manifest entries.
The package ships definitions for `fish`, `theme`, `mpv`, `qbittorrent`, and
`vscode`. Workspace modules live under `modules/*.toml`.

Inspect available modules:

```sh
easy-configs modules list
easy-configs modules show vscode
easy-configs modules suggest
easy-configs modules check
easy-configs modules optimize
```

`modules suggest` and its `modules check` alias print module entries that could
replace explicit file or directory declarations. `modules optimize` rewrites
the manifest by removing explicit entries already covered by declared modules.

Create a starter module:

```sh
easy-configs modules new demo \
  --file user/.config/demo/config.toml \
  --directory user/.config/demo/snippets
```

Run `easy-configs schemas` after adding or changing workspace modules. The main
manifest schema is regenerated from packaged and workspace modules, so editors
can autocomplete known module kinds and typed options.

## Exit Codes

- `0`: command completed cleanly
- `1`: differences were found by a read-only command, or a dry run has changes
- `2`: invalid input, safety problem, blocked operation, or read/write failure
