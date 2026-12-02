# Repository Guide

## Project Overview

Posit Bakery is a command-line tool for building, testing, and managing containerized images. It provides a structured approach to create, build, and test Docker images with variant support (e.g., Standard vs Minimal), version management, OS variants, and dependency constraints.

The tool uses a YAML configuration file (`bakery.yaml`) and Jinja2 templates to define image builds, with support for parallel building via Docker Buildx Bake.

Follow the [Bakery skill](https://github.com/posit-dev/images-shared/blob/main/plugins/bakery/skills/bakery/SKILL.md) for critical invariants and common workflows when working on Bakery or its image repositories.

## Sibling Repositories

This project is part of a multi-repo ecosystem for Posit container images. **When making
changes that affect bakery config, templates, macros, or CLI behavior, read the AGENTS.md
and `bakery.yaml` in each affected sibling repo before making changes there.**

Do not make changes directly on `main`; use a topic branch.

- `../images/` - Meta repository with documentation, design principles, and links across all image repos. No `bakery.yaml`; no buildable images.
- `../images-connect/` - Posit Connect images: `connect` (Standard/Minimal variants), `connect-content` (matrix of R x Python), `connect-content-init`. Uses dependency constraints for R, Python, and Quarto.
- `../images-package-manager/` - Posit Package Manager image: `package-manager` (Standard/Minimal variants). Supports multi-platform builds (amd64/arm64).
- `../images-workbench/` - Posit Workbench images: `workbench` (Standard/Minimal variants), `workbench-session` (R x Python matrix), `workbench-session-init`. Uses Go for session init builds.
- `../images-examples/` - Examples for using and extending Posit container images. Contains both Bakery-based examples (`bakery/`) and Containerfile-based extension examples (`extending/`). Has its own AGENTS.md.
- `../helm/` - Helm charts for Posit products: Connect, Workbench, Package Manager, and Chronicle.

All product image repos (`images-connect`, `images-package-manager`, `images-workbench`)
share the same structure: a `bakery.yaml` at the root, image directories with `template/`
subdirectories containing Jinja2 templates, and rendered version directories. They all use
`posit-bakery` (from this repo) as their build tool and share the same CI workflows.

## Rebasing

If asked to rebase a PR, prioritize caution and clarity over speed. Take the time to understand the changes in the base branch and how they interact with your changes. If there are conflicts, resolve them thoughtfully, ensuring that you don't accidentally remove important changes from the base branch or your PR. If you are unsure about how to resolve a conflict, ask for help or clarification. Never drop a feature or change without consulting the user.

## Posit Product Naming

| Current Name | Legacy Name | ENV Prefix | Legacy Prefix | Helm Chart |
|---|---|---|---|---|
| Posit Connect | RStudio Connect | `PCT_` | `RSC_` | `rstudio-connect` |
| Posit Workbench | RStudio Workbench | `PWB_` | `RSW_`, `RSP_` | `rstudio-workbench` |
| Posit Package Manager | RStudio Package Manager | `PPM_` | `RSPM_` | `rstudio-pm` |

Legacy env var prefixes are supported via fallback in each product's `startup.sh`.
When adding or modifying env vars, always use the current prefix and maintain backward
compatibility with the legacy prefix.

## Development Environment Setup

Run these commands from the `posit-bakery/` directory:

```bash
# Install dependencies
just setup

# Install the project locally
just install

# Run tests (skipping slow tests)
just test

# Run all tests
just test-all
```

**Always use `uv` instead of `python`** for invoking Python commands, running scripts, or
executing tools like `pytest`. For example:

- `uv run pytest` instead of `python -m pytest` or `pytest`
- `uv run python script.py` instead of `python script.py`
- `uv run bakery ...` instead of `bakery ...` (when running outside of `just`)

This ensures the correct virtual environment and dependencies are used automatically
without requiring manual activation.

## Repository Structure

This is a monorepo containing multiple projects:

- `posit-bakery/` - The main Posit Bakery CLI tool
  - `posit_bakery/` - Core Python package
    - `cli/` - Command-line interface implementation
    - `config/` - Configuration handling and validation
      - `dependencies/` - Dependency management (Python, R, Quarto versions)
      - `image/` - Image configuration models (variants, versions, matrices)
      - `templating/` - Jinja2 template definitions and macros
      - `tools/` - Tool configurations (goss)
    - `image/` - Image building and management
      - `bake/` - Docker Buildx Bake integration
      - `goss/` - Goss testing integration
    - `registry_management/` - Registry APIs (DockerHub, GHCR)
    - `services/` - Registry container services
  - `test/` - Test suite
- `setup-bakery/` - Bakery setup utilities
- `setup-goss/` - Goss testing setup utilities
- `presentations/` - Project presentations

## Bakery CLI

Run `bakery --help` and `bakery <command> --help` for full command reference.
Commands have aliases: `build`/`b`, `create`/`c`, `run`/`r`, `update`/`u`, `remove`/`rm`.

Key commands for product repos: `bakery build`, `bakery build --plan`, `bakery dgoss run`,
`bakery update files`, `bakery create version`, `bakery ci matrix`.

## Image Templating System

**Always edit Jinja2 templates in `template/`, never the rendered files in version directories.**
After changing templates, re-render with `bakery update files`.

Bakery uses Jinja2 for templating with shared macros in `posit_bakery/config/templating/macros/`:

| Macro | Purpose |
|---|---|
| `apt.j2` | APT package setup, install, and cleanup |
| `dnf.j2` | DNF package management (RHEL) |
| `python.j2` | Python installation via UV multi-stage builds |
| `r.j2` | R installation via rstd.io/r-install |
| `quarto.j2` | Quarto and TinyTeX installation |
| `goss.j2` | Goss test helpers |

Key Python/UV pattern — multi-stage build:
```jinja2
{{ python.build_stage(Dependencies.python) }}  {# Separate UV builder stage #}
FROM base-image
{{ python.copy_from_build_stage() }}           {# Copy /opt/python from builder #}
```

Alternative — uv installed in the final image (no builder stage; `uv` stays available to users):
```jinja2
{{ python.run_install_uv() }}                        {# ADD installer; new uv release busts cache #}
{{ python.run_install_python(Dependencies.python) }} {# One RUN per version #}
```
The in-image path has `uv_`-prefixed package/Jupyter macros (e.g. `run_uv_install_packages`). Keep both paths; downstream repos migrate gradually.

UV installs to `cpython-{version}-linux-{arch}/`; macros normalize paths to `/opt/python/{version}/`.

Template variables available:
- `Image.Version`, `Image.Variant`, `Image.OS` (with `.Name`, `.Family`, `.Version`, `.Codename`), `Image.IsDevelopmentVersion`
- `Path.Base`, `Path.Image`, `Path.Version`
- `Dependencies.python`, `Dependencies.R`, `Dependencies.quarto` (lists of version strings)

Custom Jinja2 filters: `tagSafe`, `stripMetadata`, `condense`, `regexReplace`, `quote`, `split`

## Pre-commit

A pre-commit hook is installed and runs automatically on `git commit`. If the hook fails,
read the output — many hooks (trailing whitespace, end-of-file fixer, ruff format, shfmt)
auto-fix files in place. After a hook failure, re-stage the fixed files and commit again.

Do not skip hooks with `--no-verify`.

## Python Coding Conventions

### Imports

Prefer file-level (top-of-file) imports over locally-scoped imports. Local imports should
only be used when there is a legitimate reason, such as:

- Avoiding a circular import
- Avoiding importing a large or optional dependency unless it is actually needed
- Deferring an import for performance in a rarely-used code path

When a local import is used, add a comment explaining why it is local rather than at the
top of the file.

### Tests

Build multi-line string literals in tests (e.g. inline `bakery.yaml` fixtures) with
`textwrap.dedent("""\ ... """)`, not `"line\n" "line\n"` concatenation. Dedent is the
established pattern across `test/`.

## CI/CD Architecture

This repo provides shared reusable GitHub Actions workflows that all product image repos call:

| Workflow | Purpose |
|---|---|
| `bakery-build-native.yml` | Native multi-platform builds (amd64/arm64 on separate runners), merges with `bakery ci merge` |
| `bakery-build.yml` | QEMU-based builds (single runner, slower but simpler) |
| `clean.yml` | Registry cleanup (dangling caches, temporary images) |

### How product repos use these workflows

Each product repo has 2-3 workflow files that call the shared workflows:

- **production.yml** — weekly + PR + push to main. Builds release versions, pushes to Docker Hub + GHCR.
- **development.yml** — daily/hourly + PR + push to main. Builds dev channel versions, pushes to GHCR/ECR.
- **content.yml / session.yml** — weekly + PR + push to main. Builds matrix images (R x Python combinations).

### Build pipeline flow

1. `bakery ci matrix` generates a JSON matrix of image/version/platform combinations
2. Each combination builds on a separate runner (`bakery build --strategy bake --push`)
3. Build artifacts push to a temp registry (`--temp-registry ghcr.io/posit-dev`)
4. `bakery ci merge` creates multi-platform manifests and pushes final tags

### Debugging CI failures

Use the `gh` CLI to inspect workflow runs without leaving the terminal:

```bash
# List recent workflow runs
gh run list -R posit-dev/images-connect

# View a specific run (shows jobs and status)
gh run view <run-id> -R posit-dev/images-connect

# View logs for a failed job
gh run view <run-id> -R posit-dev/images-connect --log-failed
```

### Common CI failure modes

For the full failure-mode reference, see [CONTRIBUTING.md](CONTRIBUTING.md#diagnose-a-build-failure).
