# Templating

This document outlines the available Jinja2 macros in the Posit Bakery templating system for creating Docker images with package installations.

Macros must be explicitly imported in every file in which they are used.

References: - [Source Code](https://github.com/posit-dev/images-shared/tree/main/posit-bakery/posit_bakery/config/templating/macros) - [Jinja2 Template Designer Documentation](https://jinja.palletsprojects.com/en/stable/templates/)

## Available Variables

The following variables are available by default for use in an image’s Jinja2 templates. Additional values passed using `--value` to `bakery create` or specified in the `values` field of an image version will also be available.

Currently, `Containerfile` templates render as a unique file for each variant and OS. Using variant and OS based Jinja2 conditionals outside of `Containerfile` templates is not currently supported and will lead to unexpected results or errors.

- `Image`: A dictionary containing information about the current image, version, variant, and OS.
  - `Image.Name`: The name field of the image, e.g. `package-manager`, `workbench`, `connect`.
  - `Image.DisplayName`: The display name field of the image, e.g. `Package Manager`, `Workbench`, `Connect`.
  - `Image.Version`: The current version being rendered, e.g. `2025.08.0`.
  - `Image.Variant`: The current variant being rendered, e.g. `Standard`, `Minimal`.
  - `Image.OS`: A dictionary containing information about the current OS being rendered.
    - `Image.OS.Name`: The name field of the OS, e.g. `ubuntu`, `debian`, `rhel`.
    - `Image.OS.Family`: The generalized family of the OS, e.g. `debian` (includes Ubuntu), `rhel`.
    - `Image.OS.Version`: The version field of the OS, e.g. `26.04`, `24.04`, `9`, `8`, `8.6`, `7`.
    - `Image.OS.Codename`: The codename of the OS version if defined, e.g. `noble`, `resolute`, `bookworm`.
  - `Image.DownloadURL`: The URL to download a development version artifact for installation. Only defined for development version builds.
  - `Image.IsDevelopmentVersion`: A boolean indicating whether the current version is a development version.
- `Path`: A dictionary containing paths relative to the root build context.
  - `Path.Base`: The base path for the build context. Usually the parent directory of `bakery.yaml`.
  - `Path.Image`: The path to the current image’s directory.
  - `Path.Version`: The path to the current image version’s directory.
- `Dependencies`: A dictionary containing retrieved dependency versions to be used in the image version rendering.
  - `Dependencies.python`: A list of Python versions retrieved based on the version’s `dependencies` field (preferred if the version exists) or the image’s `dependencyConstraints` field in the `bakery.yaml` configuration. Undefined if no Python version constraints are specified.
  - `Dependencies.R`: A list of R versions retrieved based on the version’s `dependencies` field (preferred if the version exists) or the image’s `dependencyConstraints` field in the `bakery.yaml` configuration. Undefined if no R version constraints are specified.
  - `Dependencies.quarto`: A list of Quarto versions retrieved based on the version’s `dependencies` field (preferred if the version exists) or the image’s `dependencyConstraints` field in the `bakery.yaml` configuration. Undefined if no Quarto version constraints are specified.

## Custom Jinja2 Filters

In addition to the built-in Jinja2 filters, the following custom filters are available in all templates:

- `tagSafe`: Replaces disallowed characters in a tag with a hyphen (`-`).
- `stripMetadata`: Removes trailing metadata suffixes that start with `-` or `+` (e.g. `1.2.3-rc1` becomes `1.2.3`).
- `condense`: Removes spaces, periods, and hyphens.
- `regexReplace <find> <replace>`: Replaces occurrences of the `find` regex with `replace`.
- `quote`: Wraps a string in double quotes.
- `split`: Splits a string by a separator (e.g. `{ "a,b,c" | split(",") }`).
- `maxVersion`: Returns the highest version from a list or comma-separated string (e.g. `{ Dependencies.python | maxVersion }`). Versions are compared as semantic versions and ties go to the later entry. Pre-releases are skipped when any stable entry is present; pass `maxVersion(prerelease=True)` to let them win. The original string is returned. A single entry is returned as-is without parsing, so build-time placeholders such as `${PYTHON_VERSION}` pass through. Empty or unparseable input raises a render error.

## Templating Macros

### APT Package Management

#### Importing

To use the APT macros, import the `apt` module in your Jinja2 template:

``` jinja2
{%- import "apt.j2" as apt -%}
```

#### Apt Setup

Performs initial setup, including update, upgrade, installation of essential packages, installation of Posit Cloudsmith repositories, purging removed packages, and cleaning the apt cache.

Essential packages include `ca-certificates`, `curl`, `gnupg`, and `tar`.

``` jinja2
{{ apt.setup() }}
```

To wrap `setup()` in a Docker RUN statement, use:

``` jinja2
{{ apt.run_setup() }}
```

#### Setup Posit Apt Repository

Renders commands to set up a Posit apt repository. Requires `curl` to be installed prior to execution.

Available repositories:

- `"pro"` — Posit professional products (Connect, Workbench, Package Manager)
- `"open"` — Open-source Posit packages (Quarto, RStudio)

**NOTE:** This macro is called by `apt.setup()` and `quarto.install()`, so it does not typically need to be called separately.

``` jinja2
{{ apt.setup_posit_repo("pro") }}
{{ apt.setup_posit_repo("open") }}
```

To wrap in a Docker RUN statement:

``` jinja2
{{ apt.run_setup_posit_repo("pro") }}
```

#### Apt Clean Commands

Renders commands to clean and remove the apt cache to ensure minimal image layers. Clean commands should be run at the end of any RUN statement that modifies packages, but it is implicitly included in most other macros that modify packages.

``` jinja2
{{ apt.clean_command() }}
```

#### Apt Update and Upgrade

Renders commands to update the apt cache, upgrade packages, run dist-upgrade, and remove unneeded packages. Pass `False` to the `clean` argument to skip cleaning the cache if you want to append additional commands. Clean is `True` by default.

**NOTE:** This macro is called by `apt.setup()` and `apt.run_setup()`, so it does not need to be called separately unless `apt.setup()` is not used.

``` jinja2
{{ apt.update_upgrade(clean = True) }}
```

To wrap `update_upgrade()` in a Docker RUN statement, use:

``` jinja2
{{ apt.run_update_upgrade() }}
```

#### Install Packages

Renders commands to install all packages from given list and files.

If `update` is `True`, the apt cache will be updated before installation. If `clean` is `True`, the apt cache will be cleaned after installation. Both are `True` by default.

One of `packages` or `files` must be provided. `packages` can be a list, a comma-separated string, or a single string. `files` can be a list, a comma-separated string, or single string. Positional arguments are accepted for `packages` and `files`, but keyword arguments are recommended for clarity.

``` jinja2
COPY {{ Path.Version }}/deps/packages.txt /tmp/packages.txt  # Example copy command
{{ apt.install(packages=["git", "curl"], files=["/tmp/packages.txt"], update=True, clean=True) }}
```

To wrap `install()` in a Docker RUN statement, use:

``` jinja2
{{ apt.run_install(packages="git,curl", files="/tmp/packages.txt") }}
```

### DNF Package Management

#### Importing

To use the DNF macros, import the `dnf` module in your Jinja2 template:

``` jinja2
{%- import "dnf.j2" as dnf -%}
```

#### DNF Setup

Performs initial setup, including upgrade, installation of essential packages, installation of Posit Cloudsmith repositories, removal of unneeded packages, and cleaning the dnf cache.

Essential packages include `ca-certificates`, `curl`, `gnupg`, and `tar`.

``` jinja2
{{ dnf.setup() }}
```

To wrap `setup()` in a Docker RUN statement, use:

``` jinja2
{{ dnf.run_setup() }}
```

#### Setup Posit RPM Repository

Renders commands to set up a Posit rpm repository. Requires `curl` to be installed prior to execution.

Available repositories: `"pro"` and `"open"` (same as the apt variant).

**NOTE:** This macro is called by `dnf.setup()`, so it does not typically need to be called separately.

``` jinja2
{{ dnf.setup_posit_repo("pro") }}
{{ dnf.setup_posit_repo("open") }}
```

To wrap in a Docker RUN statement:

``` jinja2
{{ dnf.run_setup_posit_repo("pro") }}
```

#### DNF Clean Command

Renders commands to clean the dnf package cache. Clean commands should be run at the end of any RUN statement that modifies packages, but it is implicitly included in most other macros that modify packages.

``` jinja2
{{ dnf.clean_command() }}
```

#### DNF Update and Upgrade

Renders commands to upgrade packages, remove unneeded packages, and clean the cache. Pass `False` to the `clean` argument to skip cleaning the cache if you want to append additional commands. Clean is `True` by default.

**NOTE:** This macro is called by `dnf.setup()` and `dnf.run_setup()`, so it does not need to be called separately unless `dnf.setup()` is not used.

``` jinja2
{{ dnf.update_upgrade(clean = True) }}
```

To wrap `update_upgrade()` in a Docker RUN statement, use:

``` jinja2
{{ dnf.run_update_upgrade() }}
```

#### Install Packages

Renders commands to install all packages from given list and files.

If `clean` is `True`, the dnf cache will be cleaned after installation. Clean is `True` by default.

One of `packages` or `files` must be provided. `packages` can be a list, a comma-separated string, or a single string. `files` can be a list, a comma-separated string, or single string. Positional arguments are accepted for `packages` and `files`, but keyword arguments are recommended for clarity.

``` jinja2
{{ dnf.install(packages=["git", "curl"], files=["/tmp/packages.txt"], clean=True) }}
```

To wrap `install()` in a Docker RUN statement, use:

``` jinja2
{{ dnf.run_install(packages="git,curl", files="/tmp/packages.txt") }}
```

### Pebble Installation

On Ubuntu 22.04 and 24.04, `pebble.install()` installs Canonical’s latest stable standalone release to `/usr/local/bin/pebble` and verifies the archive against the SHA-256 published in GitHub’s release metadata for `amd64` or `arm64`. Call it in the target image stage as root, after installing `curl`, `ca-certificates`, and `jq`:

``` jinja2
{% import "pebble.j2" as pebble %}
{{ pebble.install() }}
```

The macro checks for the latest release when its Docker build step runs. Use `--no-cache` to force a fresh lookup. To avoid GitHub’s unauthenticated API rate limits, the macro mounts the optional `github_token` BuildKit secret and, when it is present, uses it only for the release lookup on `api.github.com` (never for the asset download). The builder must support secret mounts (BuildKit) even when no secret is supplied. If the secret is absent or empty, requests are unauthenticated; a supplied token that GitHub rejects fails the build rather than falling back. The token is read with shell tracing disabled and is not forwarded on redirects. Image repos provide the secret by mapping `GITHUB_TOKEN` to `github_token` in `bakery.yaml`, which runs the build with `--secret id=github_token,env=GITHUB_TOKEN`. The macro installs only the binary and its GPL license file. Address corresponding-source obligations before distributing images that include the binary.

#### Run Pebble as PID 1

Use `pebble.configure()` to check that Pebble is on PATH and set up a separate Pebble directory with your service layer. On Ubuntu 26.04, retain the base image’s `/usr/bin/pebble`. On Ubuntu 22.04 and 24.04, call `pebble.install()` before configuring:

``` jinja2
{% import "pebble.j2" as pebble %}
{{ pebble.configure(Path.Version ~ "/pebble/001-product.yaml", "app:app") }}
USER app
{{ pebble.entrypoint() }}
```

Configure the layer as root, after creating the runtime user and before switching `USER`. `owner` must match the user and group that run Pebble so it can write its socket and state. The layer path is relative to the build context.

The service layer belongs to your image. For a single foreground service, set `startup: enabled` and use `on-success: shutdown` and `on-failure: shutdown` if you want the container to stop when the service exits.

If Pebble cannot start the service command, it can stay running. `on-failure: shutdown` only applies after the service process starts and exits with an error.

`entrypoint()` starts configured services and streams their logs. Remove the old startup `CMD`: arguments appended to the entrypoint are Pebble arguments, not a replacement application command.

### Python Installation and Package Management

#### Importing

To use the Python macros, import the `python` module in your Jinja2 template:

``` jinja2
{%- import "python.j2" as python -%}
```

#### Build and Install Python using UV

Adds a build stage to build Python versions using `uv`. This should only be called prior to the final stage of the build, typically the first call in a Containerfile.

``` jinja2
{{ python.build_stage(["3.11", "3.12"]) }}
```

Usually, this should be called with `Dependencies.python` to dynamically specify versions based on the image’s `dependencyConstraints` field:

``` jinja2
{{ python.build_stage(Dependencies.python) }}
```

The macro accepts an optional `prerun` parameter to specify commands to run before the Python build. This is useful for declaring build args or executing prerequisite installations:

``` jinja2
# Example prerun to declare a build argument
{{ python.build_stage(Dependencies.python, prerun=python.declare_build_arg()) }}

# Example prerun to install additional build dependencies
{{ python.build_stage(Dependencies.python, prerun="RUN apt install -y make gcc") }}
```

To copy the Python installations from the build stage to the current stage, use:

``` jinja2
{{ python.copy_from_build_stage() }}
```

To also put a default Python on `PATH`, set `link_to_path=True`. This appends a `RUN` that points `/opt/python/default` at the newest stable version and links `python`, `python3`, `pip` and `pip3` from `/opt/python/default/bin` into `/usr/local/bin` (see [Default Interpreter Links](#default-interpreter-links)). A binary elsewhere on `PATH`, such as the system `/usr/bin/python3`, is shadowed. Anything that calls `python3` through `PATH` then gets the uv Python, which lacks distro dist-packages such as `python3-apt`. Scripts with an absolute `/usr/bin/python3` shebang are unaffected.

``` jinja2
{# Newest stable version is chosen at render time with the maxVersion filter #}
{{ python.copy_from_build_stage(Dependencies.python, link_to_path=True) }}

{# A single version, or a build-time placeholder, is used as-is. Use this to choose the default explicitly. #}
{{ python.copy_from_build_stage(python.build_arg(), link_to_path=True) }}
```

`versions` is required with `link_to_path=True`; omitting it is a render error. An empty `versions` list or string is also a render error. Calls without `link_to_path` (including `{ python.copy_from_build_stage() }`) do not need `versions`.

> **NOTE:**
>
> uv-managed Pythons include an `EXTERNALLY-MANAGED` marker (PEP 668). A `pip` on `PATH` that points at one will refuse to install packages unless `--break-system-packages` is passed. Install into a virtual environment instead.

#### Install uv and Python in the Image

An alternative to `build_stage()` and `copy_from_build_stage()`. `uv` and `uvx` are installed into `/usr/local/bin` of the final image, so downstream users can run them, and Python is installed with that `uv`. No separate `ghcr.io/astral-sh/uv` stage is pulled. Both approaches produce the same `/opt/python/<version>` layout, so `get_version_directory()`, the package macros and goss tests work with either.

`run_install_uv()` needs `curl` (or `wget`), `ca-certificates`, `tar` and `gzip`. `apt.run_setup()` and `dnf.run_setup()` install all but `gzip`, which Ubuntu base images include; install it on minimal bases that lack it. `run_install_python()` needs uv 0.10.0 or newer and GNU coreutils/findutils, and fails if the version directory already exists and is not empty. Then install one or more Python versions, one `RUN` per version:

``` jinja2
{{ python.run_install_uv() }}
{{ python.run_install_python(Dependencies.python, link_to_path=True) }}
```

For matrix images, declare the build argument in the final stage and pass it:

``` jinja2
{{ python.declare_build_arg() }}
{{ python.run_install_python(python.build_arg()) }}
```

`link_to_path` behaves as in `copy_from_build_stage()`. `install_python(version)` renders the command for one version without `RUN`.

The `uv`-based package macros take the same arguments as their `pip` counterparts: `uv_install_packages()`, `run_uv_install_packages()`, `uv_install_jupyterlab_workbench()` and `run_uv_install_jupyterlab_workbench()`. `run_uv_install_packages()` removes the requirements file only after the last version has used it. Unlike pip, uv’s `--upgrade` also upgrades already-installed dependencies of the requested packages; use constraints where those must stay fixed.

``` jinja2
{{ python.run_uv_install_packages(Dependencies.python, packages=["pip", "setuptools", "virtualenv"]) }}
{{ python.run_uv_install_jupyterlab_workbench(Dependencies.python.0, jupyterlab_version_pin="<5") }}
```

> **NOTE:**
>
> **Cache invalidation.** `run_install_uv()` fetches the installer with `ADD`, which BuildKit re-checks on every build. The latest installer embeds the uv version, so a new uv release rebuilds that layer and every layer after it. Pin a version, e.g. `python.run_install_uv("0.10.0")`, to keep the cache until the pin changes. Each `run_install_python()` `RUN` contains the full Python version (or the build argument’s value), so a newly resolved Python release changes the cache key without a separate cache-busting argument. Python downloads use the same release catalog Bakery resolves versions from, so a newly resolved version can be installed even by an older cached `uv`.

#### Declare Build Argument

Declares a Docker `ARG` for a Python version. Useful as a `prerun` parameter to `build_stage()` or in Containerfiles that need a Python version as a build argument.

The `name` parameter defaults to `PYTHON_VERSION`. The `default` parameter sets a default value for the argument.

``` jinja2
{{ python.declare_build_arg() }}
```

To declare with a custom name and default:

``` jinja2
{{ python.declare_build_arg(name="PY_VER", default="3.12") }}
```

To reference the build argument in a Containerfile:

``` jinja2
{{ python.build_arg() }}
```

#### Get Version Directory

Returns the expected directory for a Python version built with uv.

``` jinja2
{{ python.get_version_directory("3.12.11") }}
```

#### Install Packages

Installs packages to a Python version from a list of packages or requirements files.

If `clean` is `True`, requirements files will be removed after they are installed. Clean is `True` by default.

If `break_system_packages` is `True`, the `--break-system-packages` flag will be passed to pip, allowing installation of packages that may conflict with system-managed packages. This is `True` by default for compatibility with externally managed Python environments.

One of `packages` or `requirements_files` must be provided. `packages` can be a list, a comma-separated string, or a single string. `requirements_files` can be a list, a comma-separated string, or single string. Positional arguments are accepted for `packages` and `requirements_files`, but keyword arguments are recommended for clarity.

``` jinja2
COPY {{ Path.Version }}/deps/requirements.txt /tmp/requirements.txt  # Example copy command
{{ python.install_packages("3.12.11", packages="numpy,pandas", requirements_files="/tmp/requirements.txt", clean=True) }}
```

To install the same packages to multiple versions and wrap the commands with a `RUN` statement, use:

``` jinja2
{{ python.run_install_packages(["3.13.7", "3.12.11"], packages=["numpy", "pandas"], requirements_file="/tmp/requirements.txt") }}
```

Or, to install to all Python versions defined in `Dependencies.python`:

``` jinja2
{{ python.run_install_packages(Dependencies.python, packages=["numpy", "pandas"], requirements_file="/tmp/requirements.txt") }}
```

To disable the `--break-system-packages` flag:

``` jinja2
{{ python.run_install_packages(Dependencies.python, packages=["numpy"], break_system_packages=False) }}
```

> **NOTE:**
>
> The `install_packages` macro uses `requirements_files` (plural), while `run_install_packages` uses `requirements_file` (singular). Both accept a list, a comma-separated string, or a single string.

#### Create Symlinks

Render a command to symlink to a Python version directory.

``` jinja2
{{ python.symlink_version(version="3.12.11", target="/opt/python/default") }}
```

Render a command to symlink to a Python binary by name.

``` jinja2
{{ python.symlink_binary(version="3.12.11", bin_name="python", target="/usr/local/bin/python3.12") }}
```

### R Installation and Package Management

#### Importing

To use the R macros, import the `r` module in your Jinja2 template:

``` jinja2
{%- import "r.j2" as r -%}
```

#### Install R

Renders a command to download and runs the Posit `r-install` script for a given version of R. Requires `curl` to be installed prior to execution.

``` jinja2
{{ r.install("4.4.3") }}
```

To install multiple R versions and wrap them in `RUN` statements, use:

``` jinja2
{{ r.run_install(["4.4.3", "4.5.0"]) }}
```

Usually, this should be called with `Dependencies.R` to dynamically specify versions based on the image’s `dependencyConstraints` field:

``` jinja2
{{ r.run_install(Dependencies.R) }}
```

To also put a default R on `PATH`, set `link_to_path=True`. This appends one `RUN` that points `/opt/R/default` at the newest stable installed version (chosen with the `maxVersion` filter) and links `R` and `Rscript` from `/opt/R/default/bin` into `/usr/local/bin` (see [Default Interpreter Links](#default-interpreter-links)). A binary elsewhere on `PATH` such as `/usr/bin/R` is shadowed. To choose the default explicitly, call `r.run_link_to_path()` with a single version instead.

``` jinja2
{{ r.run_install(Dependencies.R, link_to_path=True) }}

{# Or: install several versions, then make a specific one the default #}
{{ r.run_install(Dependencies.R) }}
{{ r.run_link_to_path("4.4.3") }}
```

#### Default Interpreter Links

Both `link_to_path` options use the same step, `link.run_link_default(root, version, bins)`:

- `<root>/default` (`/opt/R/default` or `/opt/python/default`) is pointed at `<root>/<version>`.
- Each `/usr/local/bin/<bin>` is linked to `<root>/default/bin/<bin>`. A link that already points into `<root>` is refreshed, and a dangling link is replaced. Any other existing file or symlink is kept, and the build prints `Keeping existing /usr/local/bin/<bin>`.

The step can be re-run. A child image that installs a newer version and repeats the step moves `default` to it, and the `/usr/local/bin` links follow.

These links are a fallback for terminals, scripts and tools that look up `R` or `python3` on `PATH`. They live in `/usr/local/bin` rather than an `ENV PATH` entry, because `su -`, `sudo` (`secure_path`) and some login shells reset `PATH`, while `/usr/local/bin` stays on the default `PATH`. Workbench and Connect still select interpreters by their versioned paths, so a session or content item running a non-default version that calls a bare `Rscript` or `python3` gets the default instead. Create virtual environments from a versioned interpreter such as `/opt/python/3.13.7/bin/python`, not from `python3` on `PATH`. A virtual environment created through a link follows the link if the default changes later.

#### Get Version Directory

Returns the expected installation directory for an R version.

``` jinja2
{{ r.get_version_directory("4.4.3") }}
```

#### Install Packages

Render commands to install R packages from lists and files to the given R version.

One of `packages` or `package_list_files` must be provided. `packages` can be a list, a comma-separated string, or a single string. `package_list_files` can be a list, a comma-separated string, or single string. Positional arguments are accepted for `packages` and `package_list_files`, but keyword arguments are recommended for clarity.

The macro takes a `_os` argument to specify the target OS. The OS information is used to find a suitable p3m.dev repository URL for binary packages. If no OS is provided or does not appear supported, source packages will be used by default. It is suggested to always pass `_os=Image.OS` to reduce build times and image size.

If `clean=True` and `package_list_files` is provided, the files will be removed after installation. Clean is `True` by default.

`install.packages()` alone only warns on failure, so the expression sets `options(warn = 2)` before calling it, turning those warnings into errors that fail the build. A second `R` call in the same `RUN` then checks that every requested package is installed, which catches failures that raise no warning. Package list files are read with `scan()`, which splits on whitespace and ignores blank lines.

``` jinja2
COPY {{ Path.Version }}/deps/packages.txt /tmp/packages.txt  # Example copy command
{{ r.install_packages("4.4.3", packages="ggplot2,dplyr", package_list_files="/tmp/packages.txt", _os=Image.OS, clean=True) }}
```

To install the same packages to multiple R versions and wrap the commands with a `RUN` statement, use:

``` jinja2
{{ r.run_install_packages(["4.4.3", "4.5.0"], packages="ggplot2,dplyr", _os=Image.OS) }}
```

Or, to install to all R versions defined in `Dependencies.R`:

``` jinja2
{{ r.run_install_packages(Dependencies.R, packages="ggplot2,dplyr", _os=Image.OS) }}
```

#### Create Symlinks

Render a command to symlink to an R version directory.

``` jinja2
{{ r.symlink_version(version="4.4.3", target="/opt/R/default") }}
```

Render a command to symlink to an R binary by name.

``` jinja2
{{ r.symlink_binary(version="4.4.3", bin_name="R", target="/usr/local/bin/R") }}
```

### Quarto Installation and Management

#### Importing

To use the Quarto macros, import the `quarto` module in your Jinja2 template:

``` jinja2
{%- import "quarto.j2" as quarto -%}
```

#### Install Quarto

Returns the command to install a Quarto version from the [Posit Open repository](https://dl.posit.co/public/open/). Requires `curl` to be installed prior to execution so the repository can be added via the appropriate setup script.

The `quarto` deb installs the binary to `/opt/quarto/bin/quarto` and symlinks it into `/usr/local/bin/quarto` via its postinst script, so no explicit symlink step is required. After installing, the macro runs `apt-mark hold quarto` to pin the package at the installed version so `apt upgrade` inside the container cannot drift off the pinned version.

The macro takes an optional `with_tinytex` argument to include the command to install TinyTeX using the installed Quarto binary. Default is `False`. When `True`, `xz-utils` is also installed because the TinyTeX release tarball is `.tar.xz` and is not in the Ubuntu base image.

If `with_tinytex` is `True`, `tinytex_update_path` can be set to `True` to append the `--update-path` option to the install command. This will add TinyTeX binaries to the system `PATH`.

``` jinja2
{{ quarto.install("1.8.24", with_tinytex=True, tinytex_update_path=True) }}
```

To wrap the install in a `RUN` statement, use `run_install`. Only a single version is supported — Quarto installs to a flat `/opt/quarto/` directory and is pinned via `apt-mark hold` (Debian) or `dnf versionlock` (RHEL).

``` jinja2
{{ quarto.run_install(Dependencies.quarto, with_tinytex=True) }}
```

For RHEL-based images, pass `os_family="rhel"`:

``` jinja2
{{ quarto.run_install(Dependencies.quarto, with_tinytex=True, os_family="rhel") }}
```

#### Get Directory

Returns the Quarto install directory (`/opt/quarto`). The `version` parameter is accepted for backward compatibility but is ignored.

``` jinja2
{{ quarto.get_directory("1.9.37") }}
```

#### Install TinyTeX

Returns the command to install TinyTeX using a given Quarto binary.

This command takes a full path to the Quarto binary. For Quarto installed via `quarto.install()`, the binary is at `/opt/quarto/bin/quarto`. Workbench manages its own installation of Quarto and thus must specify its own full path to the Quarto binary.

If `update_path` is `True`, the command will have `--update-path` appended to add TinyTeX binaries to the system `PATH`. Default is `False`.

``` jinja2
{{ quarto.install_tinytex_command("/opt/quarto/bin/quarto", update_path=True) }}
```

#### Create Symlinks

Creates a symlink to the Quarto install directory. The `version` parameter is ignored and retained for backward compatibility.

``` jinja2
{{ quarto.symlink_version(version="1.8.24", target="/opt/quarto/default") }}
```

Creates a symlink to a Quarto binary by name. **NOTE:** The `quarto` deb already symlinks the `quarto` binary into `/usr/local/bin` via its postinst script, so this macro is typically unnecessary.

``` jinja2
{{ quarto.symlink_binary(version="1.8.24", bin_name="quarto", target="/usr/local/bin/quarto") }}
```

### Goss Testing

#### Importing

To use the Goss macros, import the `goss` module in your Jinja2 template:

``` jinja2
{%- import "goss.j2" as goss -%}
```

#### Build Argument Environment Variable

Returns a reference to a build argument passed as an environment variable to Goss tests. This is useful for accessing build-time values in Goss test templates.

``` jinja2
{{ goss.build_arg_env_var("PYTHON_VERSION") }}
```

This outputs `{ .Env.BUILD_ARG_PYTHON_VERSION }` which Goss will substitute with the value of the `BUILD_ARG_PYTHON_VERSION` environment variable at test runtime.

#### PATH Link Checks

Generates Goss `command` entries that check each binary on `PATH` resolves to the same file as the one in the newest version directory. Use it to verify `link_to_path=True`. Place the output under an existing `command:` key.

``` jinja2
command:{{ goss.path_link_checks(["python", "python3", "pip", "pip3"], python.get_version_directory(Dependencies.python | maxVersion)) }}
```

#### PATH Link Targets

Generates Goss `command` entries asserting that `/usr/local/bin/<bin>` is a symlink whose `readlink` target is exactly `<version_directory>/bin/<bin>`. It fails for a dangling link, a real file or a link to another version. With `link_to_path=True`, pass the `default` directory (e.g. `python.get_version_directory("default")`); `path_link_checks` then confirms that it resolves to the expected version. Pass the same binary list as `path_link_checks` (for example from one `{% set %}` variable) so the two cannot drift.

``` jinja2
{% set bins = ["python", "python3", "pip", "pip3"] %}
command:{{ goss.path_link_checks(bins, dir) }}{{ goss.path_link_targets(bins, python.get_version_directory("default")) }}
```

### wait-for-it

#### Importing

To use the wait-for-it macros, import the `wait-for-it` module in your Jinja2 template:

``` jinja2
{%- import "wait-for-it.j2" as waitforit -%}
```

#### Install wait-for-it

Returns the command to download and install the `wait-for-it` script. Requires `curl` to be installed prior to execution.

``` jinja2
{{ waitforit.install() }}
```

To wrap `install()` in a Docker RUN statement, use:

``` jinja2
{{ waitforit.run_install() }}
```

## See Also

- [Configuration Documentation](configuration.llms.md) — `bakery.yaml` schema reference
- [Architecture Diagrams](architecture.llms.md) — Detailed tool behavior and flow diagrams
- [Bakery Examples](https://github.com/posit-dev/images-examples/tree/main/bakery) — Step-by-step tutorials, including the managed dependencies and matrix images examples

Back to top
