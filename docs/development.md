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
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv run pyright
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv run ruff check .
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv run tombi format --check pyproject.toml
```

Validate the bundled manual pages when touching `src/easy_config_manager/man/`:

```sh
groff -mandoc -Tutf8 src/easy_config_manager/man/easy-configs.1 >/tmp/easy-configs.1.txt
groff -mandoc -Tutf8 src/easy_config_manager/man/easy-configs-bundle.1 >/tmp/easy-configs-bundle.1.txt
```

Build and inspect package artifacts:

```sh
UV_CACHE_DIR=/tmp/easy-configs-uv-cache uv build
unzip -l dist/easy_configs-0.1.0-py3-none-any.whl
```

## Module Map

- `cli.py`: command-line interface
- `inventory.py`: manifest or Git-tracked inventory loading
- `manifest.py`: declarative file map parsing, compaction, and generation
- `scan.py`: repo-vs-system comparison and pull writes
- `install.py`: system installation planning and writes
- `bundle.py`: tar and Git bundle creation
- `git.py`: Git command wrappers
- `io_safety.py`: file classification and size parsing helpers
- `manpages.py`: access and installation for bundled man pages

Ruff intentionally excludes managed payload files under `files/`; those files
are config data, not project source.
