# Development

This document is for people changing EasyConfigs itself. The README is kept for
normal installation and usage.

## Local Commands

Run the CLI from the checkout:

```sh
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv run easy-configs --help
```

Run checks:

```sh
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv run python -m unittest discover -s tests
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv run --group dev pyright
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv run ruff check .
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv run tombi format --check pyproject.toml
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv build
```

Validate the bundled manual pages when touching `src/easy_config_manager/man/`:

```sh
groff -mandoc -Tutf8 src/easy_config_manager/man/easy-configs.1 >/tmp/easy-configs.1.txt
```

Build and inspect package artifacts:

```sh
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv build
unzip -l dist/easy_configs-0.1.0-py3-none-any.whl
```

When touching generated install scripts, check both the printed form and the
generated script's own dry-run path. The unit suite has coverage for root/user
helper calls, relative workspace lookup, and `./install-configs.sh --dry-run`.

## Module Map

- `cli.py`: command-line interface
- `compare.py`: comparison strategies
- `diff.py`: diff rendering
- `output.py`: status and color output helpers
- `backup.py`: preflight backup helpers
- `executors.py`: install executor interface
- `install_script.py`: generated Bash install scripts with root/user helpers and dry-run
- `inventory.py`: manifest or Git-tracked inventory loading
- `manifest.py`: declarative file map parsing, compaction, and generation
- `manifest_actions.py`: manifest command actions
- `manifest_validate.py`: schema-backed manifest validation
- `schemas.py`: packaged JSON Schema definitions
- `permissions.py`: permission lock parsing and generation
- `modules.py`: declarative module loading, expansion, and coverage suggestions/checks
- `module_definitions/`: packaged TOML module definitions
- `scan.py`: repo-vs-system comparison and pull writes
- `install.py`: system installation planning and writes
- `bundle.py`: tar and Git bundle creation
- `git.py`: Git command wrappers
- `io_safety.py`: file classification and size parsing helpers
- `manpages.py`: access and installation for bundled man pages

Ruff intentionally excludes managed payload files under `files/`; those files
are config data, not project source.
