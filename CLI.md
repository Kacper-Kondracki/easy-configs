# CLI Reference

The public command shape is:

```sh
easy-configs [--workspace PATH] COMMAND
```

Inside a workspace, no global option is needed. Everyday defaults live in
`easy-configs.toml`; advanced overrides are available through `--help-all`.

## Commands

Normal workflow:

```sh
easy-configs status
easy-configs diff
easy-configs pull
easy-configs install
easy-configs script
easy-configs bundle
easy-configs git-bundle
```

Workspace maintenance:

```sh
easy-configs init [PATH]
easy-configs manifest
easy-configs manifest add
easy-configs manifest fmt
easy-configs manifest regenerate
easy-configs manifest check
easy-configs schemas
easy-configs permissions
easy-configs modules list
easy-configs modules show KIND
easy-configs modules suggest
easy-configs modules check
easy-configs modules optimize
easy-configs modules new KIND --file PATH
easy-configs man print easy-configs
easy-configs man install [DIR]
```

## Write Behavior

Write commands write by default:

- `pull` copies safe live changes into `files/`
- `install` installs workspace files onto the live system
- `manifest` refreshes `managed-files.toml`
- `manifest add` adds uncovered repo mirror files
- `manifest fmt` formats and sorts `managed-files.toml`
- `manifest regenerate` rebuilds the manifest from repo inventory
- `schemas` writes workspace schemas
- `permissions` writes the file and directory permission lock
- `modules optimize` rewrites the manifest without entries covered by declared modules
- `man install` writes packaged man pages

Use `--dry-run` on write commands that support previews.
Generated install scripts also support `--dry-run` or `-n` when you run the
script itself.

## Generated Scripts

`easy-configs script` writes a standalone Bash installer. The generated script
resolves the workspace relative to its own location, uses `/...` for root
entries, uses `$HOME/...` for user entries, and keeps backups under the
workspace by default.

Generated scripts accept:

```sh
./install-configs.sh --dry-run
./install-configs.sh -n
```

## Manifest Preservation

`manifest` and `manifest add` preserve user intent. They do not collapse
explicit file entries into directories, and they do not explode explicit
directory or module declarations into file lists.

`manifest fmt` writes the same canonical manifest shape as refresh: Tombi-style
formatting when available, with entries sorted by scope and path.

`manifest regenerate` is the command that may rebuild grouping from the repo
mirror. Automatic directory compaction happens when multiple files are present
and the selected files exactly cover the live directory. `conf.d` and `*.d`
directories are compacted even when they contain one file.

## Directory Filters

Directory entries support safe relative glob filters:

```toml
[user]
directories = [
  { path = ".config/app/snippets", include = ["*.toml"], ignore = ["cache/*"] },
]
```

An empty or omitted `include` means all files. `ignore` excludes after
`include`. Patterns must be non-empty relative paths and must not contain `..`.
Explicit file entries win over directory filters.

## Modules And Schemas

Workspace modules live under `modules/*.toml`. Create a starter definition with:

```sh
easy-configs modules list
easy-configs modules show fish
easy-configs modules suggest
easy-configs modules check
easy-configs modules optimize
easy-configs modules new demo --file user/.config/demo/config.toml
```

`modules suggest` and its `modules check` alias report explicit manifest paths
that an available module could cover and print a ready `[modules]` snippet.
`modules optimize` removes explicit manifest entries already covered by
declared modules.

`permissions` writes `managed-permissions.toml` with file and directory modes.
Install commands preserve existing live permissions by default and use locked
or manifest modes for new paths. Use `--permission-mode locked` to enforce
locked modes on existing paths.

`easy-configs schemas` writes workspace-aware schemas. The main manifest schema
is generated from packaged and workspace module definitions, so known module
kinds and typed options autocomplete in editors. Unknown module kinds are schema
errors until a definition exists and schemas are regenerated.
