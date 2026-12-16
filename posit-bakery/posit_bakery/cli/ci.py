import json
import logging
import subprocess
import sys
from enum import Enum
from pathlib import Path
from typing import Annotated, Optional

import typer
from pydantic import ValidationError

from posit_bakery.cli.common import normalize_platform, with_verbosity_flags, parse_dev_spec
from posit_bakery.config import BakeryConfig
from posit_bakery.config.changeset import classify_changes, classify_bakery_yaml_diff, ImageChangeSet, MatrixSelection
from posit_bakery.config.image.posit_product.const import ReleaseChannelEnum
from posit_bakery.config.settings import BakerySettings, BakeryConfigFilter
from posit_bakery.targets.selection import apply_recent_versions, describe_active_filters, select_targets
from posit_bakery.targets.ci_matrix import matrix_rows, BakeryCIMatrixFieldEnum
from posit_bakery.config.image.version import ImageVersion
from posit_bakery.const import DevVersionInclusionEnum, MatrixVersionInclusionEnum, SummaryOutputFormat
from posit_bakery.error import BakeryFilterError
from posit_bakery.image import BuildSummary
from posit_bakery.log import stderr_console, stdout_console
from posit_bakery.registry_management.dockerhub.readme import find_oversized_readmes, push_readmes
from posit_bakery.util import auto_path
from posit_bakery.vulnerability_report import (
    OUTCOME_VALUES,
    TOOLS,
    VulnerabilityReportError,
    write_vulnerability_artifacts,
)

app = typer.Typer(no_args_is_help=True)
log = logging.getLogger(__name__)


class RichHelpPanelEnum(str, Enum):
    """Enum for categorizing options into rich help panels."""

    FILTERS = "Filters"


def _resolve_changed_files(base_ref: str | None, changed_files_from: str | None, rebase_root: Path) -> list[str] | None:
    """Return the changed-file list for change-aware filtering, or None to disable it.

    ``--changed-files-from`` takes precedence over ``--base-ref``, and the two use
    different path conventions.

    - ``--base-ref`` runs ``git diff`` (paths relative to the repo root), then
      rebases them onto ``rebase_root`` (the bakery context) and drops paths outside
      it. If the diff against ``base_ref`` fails for any reason (unreachable ref,
      all-zero SHA, unrelated histories), logs a warning and returns ``None``
      (disabling filtering) rather than raising.
    - ``--changed-files-from`` paths are used verbatim and must already be relative
      to the bakery context root. They are not rebased, so do not pipe raw
      ``git diff --name-only`` output here unless the context is the repo root. Use
      ``--base-ref`` when you have a git checkout.
    """
    if changed_files_from is not None:
        if base_ref is not None:
            log.warning("--base-ref is ignored because --changed-files-from is set.")
        if changed_files_from == "-":
            raw = sys.stdin.read()
        else:
            raw = Path(changed_files_from).read_text()
        return [line.strip() for line in raw.splitlines() if line.strip()]

    if base_ref is None:
        return None

    # Local import: git diff is only needed on this rarely-used code path.
    from posit_bakery.config.changeset import git_changed_files

    # Not wrapped in the fail-safe below: failing here means rebase_root itself
    # isn't a git checkout at all, a more fundamental misconfiguration than a
    # base_ref that doesn't diff cleanly, and should surface loudly rather than
    # silently fall back to a full build.
    repo_root = _git_repo_root(rebase_root)

    try:
        changed = git_changed_files(repo_root, base_ref)
    except subprocess.CalledProcessError as e:
        # base_ref may not diff cleanly (e.g. github.event.before is the all-zero SHA
        # on a branch's first push, or an unreachable ref after a force-push). Fail
        # safe to a full build rather than crashing the CI run.
        log.warning(
            "Could not diff against base-ref %r (%s); falling back to a full build.",
            base_ref,
            e.stderr.strip() if e.stderr else e,
        )
        return None

    rebased: list[str] = []
    for rel in changed:
        abs_path = repo_root / rel
        try:
            rebased.append((abs_path.relative_to(rebase_root)).as_posix())
        except ValueError:
            # Changed file lives outside this bakery context (monorepo) -> not our concern.
            continue
    return rebased


def _git_repo_root(rebase_root: Path) -> Path:
    """Return the git repository root containing ``rebase_root``.

    Failing here means ``rebase_root`` isn't a git checkout at all — a more
    fundamental misconfiguration than anything downstream should silently
    paper over, so this is not wrapped in a fail-safe.
    """
    toplevel = subprocess.run(
        ["git", "-C", str(rebase_root), "rev-parse", "--show-toplevel"],
        check=True,
        capture_output=True,
        text=True,
    ).stdout.strip()
    return Path(toplevel)


def _resolve_base_bakery_yaml(base_ref: str | None, changed_files: list[str] | None, config_file: Path) -> str | None:
    """Return bakery.yaml's text content at ``base_ref``, or None to skip semantic diffing.

    Returns None (no git call made) when there's no base_ref, no changed-files
    list, or bakery.yaml isn't actually one of the changed files. Otherwise
    attempts to read it at base_ref; any failure (unreachable ref, path didn't
    exist at that ref, etc.) logs a warning and returns None rather than
    raising — the caller treats None as "compare unavailable, fail safe to a
    full build," the same shape as _resolve_changed_files' own fail-safe.
    """
    if base_ref is None or changed_files is None or config_file.name not in changed_files:
        return None

    # Local import: git I/O is only needed on this rarely-used code path.
    from posit_bakery.config.changeset import git_show_file

    try:
        repo_root = _git_repo_root(config_file.parent)
        rel_path = config_file.relative_to(repo_root).as_posix()
        return git_show_file(repo_root, base_ref, rel_path)
    except (subprocess.CalledProcessError, ValueError) as e:
        # CalledProcessError: config_file.parent isn't a git checkout, or
        # git_show_file couldn't read it at base_ref. ValueError: config_file
        # isn't actually under repo_root (relative_to failure). Either way,
        # this is the same "compare unavailable" fail-safe as the rest of the
        # module -- --changed-files-from callers in particular may point
        # config_file at a directory with no git available at all.
        log.warning(
            "Could not read bakery.yaml at base-ref %r (%s); disabling semantic bakery.yaml diffing for this run.",
            base_ref,
            e.stderr.strip() if isinstance(e, subprocess.CalledProcessError) and e.stderr else e,
        )
        return None


def _version_selected(ver: ImageVersion, cs: ImageChangeSet) -> bool:
    """Whether a candidate version was touched by the change set.

    Pure narrowing predicate. Type/channel eligibility (--dev-versions,
    --matrix-versions, --dev-channel) is enforced separately by the caller via
    matches_dev_filter, so this only answers "did the PR touch this version?".
    """
    if ver.isDevelopmentVersion:
        return cs.include_dev
    if ver.isMatrixVersion:
        return cs.include_matrix_latest and ver.latest
    # Plain release version.
    return cs.include_all_release or ver.name in cs.versions


@app.command()
@with_verbosity_flags
def matrix(
    image_name: Annotated[
        str | None, typer.Argument(help="Exact image name, or /regex/ for a regular expression, to isolate matrix to.")
    ] = None,
    dev_versions: Annotated[
        Optional[DevVersionInclusionEnum],
        typer.Option(
            help="Include or exclude development versions defined in config.", rich_help_panel=RichHelpPanelEnum.FILTERS
        ),
    ] = DevVersionInclusionEnum.EXCLUDE,
    dev_channel: Annotated[
        Optional[ReleaseChannelEnum],
        typer.Option(
            "--dev-channel",
            help="Filter development versions to a specific release channel.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    dev_stream: Annotated[
        Optional[ReleaseChannelEnum],
        typer.Option(
            "--dev-stream",
            help="Deprecated: use --dev-channel instead.",
            hidden=True,
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    matrix_versions: Annotated[
        Optional[MatrixVersionInclusionEnum],
        typer.Option(
            help="Include or exclude versions defined in image matrix.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = MatrixVersionInclusionEnum.EXCLUDE,
    image_version: Annotated[
        Optional[str],
        typer.Option(
            show_default=False,
            help="The image version to filter to.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    recent: Annotated[
        int | None,
        typer.Option(
            "--recent",
            min=1,
            help="Include only the N highest-sorted release versions of each non-matrix image.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    exclude: Annotated[
        Optional[list[BakeryCIMatrixFieldEnum]],
        typer.Option(help="Fields to exclude splitting the matrix by."),
    ] = None,
    context: Annotated[
        Path,
        typer.Option(
            exists=True,
            file_okay=False,
            dir_okay=True,
            readable=True,
            resolve_path=True,
            help="The root path to use. Defaults to the current working directory where invoked.",
        ),
    ] = auto_path(),
    dev_spec: Annotated[
        str | None,
        typer.Option(
            "--dev-spec",
            envvar="BAKERY_DEV_SPEC",
            help='JSON spec for a dispatched dev build. Ex: \'{"version": "2026.05.0-dev+185-gSHA", "channel": "daily"}\'',
            rich_help_panel=RichHelpPanelEnum.FILTERS,
            callback=parse_dev_spec,
        ),
    ] = None,
    base_ref: Annotated[
        Optional[str],
        typer.Option(
            "--base-ref",
            envvar="BAKERY_BASE_REF",
            show_default=False,
            help="Git ref to diff against (merge-base) to build only changed images/versions. "
            "When unset, the full matrix is emitted.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    changed_files_from: Annotated[
        Optional[str],
        typer.Option(
            "--changed-files-from",
            show_default=False,
            help="Read changed file paths (one per line, '-' for stdin), relative to the "
            "bakery context root, instead of running git diff. Overrides --base-ref.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
) -> None:
    """Generates a JSON matrix of image versions for CI workflows to consume

    The output is a JSON array of objects with the following structure:

    \b
    ```json
    [
      {
        "image": "image-name",
        "version": "version-name",
        "dev": false,
        "latest": true,
        "platform": "linux/amd64"
      }
    ]
    ```
    """
    if exclude is None:
        exclude = []

    if dev_stream is not None:
        log.warning("--dev-stream is deprecated, use --dev-channel instead.")
        if dev_channel is None:
            dev_channel = dev_stream
    try:
        settings = BakerySettings(
            filter=BakeryConfigFilter(
                image_name=image_name,
                image_version=image_version,
            ),
            dev_versions=dev_versions,
            dev_channel=dev_channel,
            matrix_versions=matrix_versions,
            recent=recent,
            dev_spec=dev_spec,  # type: ignore[arg-type]  # typer requires str annotation; parse_dev_spec callback delivers DevBuildSpec at runtime
        )
        c = BakeryConfig.from_context(context=context, settings=settings)

        # Check for change-aware filtering
        selection: MatrixSelection | None = None
        changed = _resolve_changed_files(base_ref, changed_files_from, c.base_path)
        if changed is not None:
            # --changed-files-from overrides --base-ref entirely (see _resolve_changed_files),
            # so the historical bakery.yaml lookup must not fall back to running git against
            # base_ref either -- otherwise a caller with no reliable history for base_ref (the
            # exact case --changed-files-from exists for) still gets a git call here.
            yaml_base_ref = base_ref if changed_files_from is None else None
            old_bakery_yaml = _resolve_base_bakery_yaml(yaml_base_ref, changed, c.config_file)
            bakery_yaml_selection = (
                classify_bakery_yaml_diff(old_bakery_yaml, c.config_file.read_text())
                if old_bakery_yaml is not None
                else None
            )
            selection = classify_changes(c, changed, bakery_yaml_selection=bakery_yaml_selection)
            if selection.full:
                # Fail-safe / repo-wide change: behave exactly as a full matrix.
                selection = None
            else:
                log.info(
                    "Change-aware matrix: %s",
                    {name: vars(cs) for name, cs in selection.images.items()} or "no affected images",
                )

        # Keep bakery.yaml order: matrix rows (and so CI job order) follow the
        # config, newest version first by convention, not the string sort.
        targets = select_targets(c, settings, sort=False)
        # Fail on filters that match nothing, like `build --plan`. Checked before change-aware filtering:
        # an empty changeset is a legitimate empty matrix, and push CI passes the image name with --base-ref.
        if (image_name is not None or image_version is not None) and not targets:
            log.error(f"No matrix entries matched {describe_active_filters(settings)}")
            raise typer.Exit(code=1)

        # Apply change-aware filtering if active
        if selection is not None:
            filtered_targets = []
            for target in targets:
                if target.image_name not in selection.images:
                    continue
                cs = selection.images[target.image_name]
                if not _version_selected(target.image_version, cs):
                    continue
                filtered_targets.append(target)
            targets = filtered_targets

            # Warn about versions excluded by --recent that were changed
            if recent is not None:
                for img in c.model.images:
                    if img.name not in selection.images:
                        continue
                    cs = selection.images[img.name]
                    if img.matrix is not None:
                        continue  # --recent doesn't apply to matrix images
                    release_versions = [v for v in img.versions if not v.isDevelopmentVersion]
                    recent_release_names = {
                        v.name
                        for v in apply_recent_versions(list(img.versions), recent, img.name)
                        if not v.isDevelopmentVersion
                    }
                    for version in release_versions:
                        if version.name in cs.versions and version.name not in recent_release_names:
                            log.warning(
                                f"Version '{version.name}' in image '{img.name}' was modified in this changeset "
                                f"but is excluded by --recent {recent}. It will not be built."
                            )

        # Convert targets to matrix rows
        data = matrix_rows(targets, exclude=exclude)

        stdout_console.print(json.dumps(data))

    except (typer.Exit, BakeryFilterError):
        raise
    except Exception:
        log.exception("Failed to load bakery config")
        raise typer.Exit(code=1)


@app.command()
@with_verbosity_flags
def merge(
    metadata_file: Annotated[list[Path], typer.Argument(help="Path to input build metadata JSON file(s) to merge.")],
    context: Annotated[
        Path, typer.Option(help="The root path to use. Defaults to the current working directory where invoked.")
    ] = auto_path(),
    image_name: Annotated[
        Optional[str],
        typer.Option(
            help="Filter merge to a specific image name (exact name, or /regex/ for a regular expression).",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    temp_registry: Annotated[
        Optional[str],
        typer.Option(
            help="Temporary registry to use for multiplatform split/merge builds.",
            rich_help_panel="Build Configuration & Outputs",
        ),
    ] = None,
    dry_run: Annotated[
        bool, typer.Option(help="If set, the merged images will not be pushed to the registry.")
    ] = False,
    dev_channel: Annotated[
        Optional[ReleaseChannelEnum],
        typer.Option(
            "--dev-channel",
            help="Filter development versions to a specific release channel.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    dev_stream: Annotated[
        Optional[ReleaseChannelEnum],
        typer.Option(
            "--dev-stream",
            help="Deprecated: use --dev-channel instead.",
            hidden=True,
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    dev_spec: Annotated[
        str | None,
        typer.Option(
            "--dev-spec",
            envvar="BAKERY_DEV_SPEC",
            help='JSON spec for a dispatched dev build. Ex: \'{"version": "2026.05.0-dev+185-gSHA", "channel": "daily"}\'',
            rich_help_panel=RichHelpPanelEnum.FILTERS,
            callback=parse_dev_spec,
        ),
    ] = None,
):
    """Alias for `bakery ci publish`.

    Preserved for back-compat. New callers should prefer `bakery ci publish`.
    SOCI conversion is driven by per-image/variant `soci` options.
    """
    if dev_stream is not None:
        log.warning("--dev-stream is deprecated, use --dev-channel instead.")
        if dev_channel is None:
            dev_channel = dev_stream
    publish(
        metadata_file=metadata_file,
        context=context,
        image_name=image_name,
        temp_registry=temp_registry,
        dry_run=dry_run,
        dev_channel=dev_channel,
        dev_spec=dev_spec,  # type: ignore[arg-type]  # typer requires str annotation; parse_dev_spec callback delivers DevBuildSpec at runtime
    )


@app.command()
@with_verbosity_flags
def publish(
    metadata_file: Annotated[list[Path], typer.Argument(help="Path to input build metadata JSON file(s).")],
    context: Annotated[
        Path, typer.Option(help="The root path to use. Defaults to the current working directory.")
    ] = auto_path(),
    image_name: Annotated[
        Optional[str],
        typer.Option(
            help="Filter publish to a specific image name (exact name, or /regex/ for a regular expression).",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    temp_registry: Annotated[
        Optional[str],
        typer.Option(
            help="Temporary registry to use for split/merge builds.", rich_help_panel="Build Configuration & Outputs"
        ),
    ] = None,
    jobs: Annotated[
        Optional[int],
        typer.Option(
            "--jobs",
            "-j",
            min=1,
            show_default=False,
            help="Maximum number of targets to publish concurrently. "
            "Defaults to the BAKERY_MAX_CONCURRENCY env var or a built-in default.",
        ),
    ] = None,
    dry_run: Annotated[bool, typer.Option(help="If set, no images will be pushed.")] = False,
    dev_channel: Annotated[
        Optional[ReleaseChannelEnum],
        typer.Option(
            "--dev-channel",
            help="Filter development versions to a specific release channel.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    dev_stream: Annotated[
        Optional[ReleaseChannelEnum],
        typer.Option(
            "--dev-stream",
            help="Deprecated: use --dev-channel instead.",
            hidden=True,
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    dev_spec: Annotated[
        str | None,
        typer.Option(
            "--dev-spec",
            envvar="BAKERY_DEV_SPEC",
            help='JSON spec for a dispatched dev build. Ex: \'{"version": "2026.05.0-dev+185-gSHA", "channel": "daily"}\'',
            rich_help_panel=RichHelpPanelEnum.FILTERS,
            callback=parse_dev_spec,
        ),
    ] = None,
    summary: Annotated[
        Optional[bool],
        typer.Option(
            "--summary",
            help="After publishing, report per-target sizes and layer counts alongside build/tag counts.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = False,
    summary_format: Annotated[
        Optional[SummaryOutputFormat],
        typer.Option(
            "--summary-format",
            help="Output format for --summary. 'table' prints to stderr; 'json' prints to stdout.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = SummaryOutputFormat.TABLE,
) -> None:
    """Publish multi-platform images by composing oras index-create →
    soci-convert → oras index-copy.

    Which targets are converted is driven by configuration: each target is
    converted only when its resolved SOCI options have ``enabled: true``
    (set via the ``soci`` tool options on an image or variant). Targets
    without SOCI enabled pass through the convert phase untouched. Conversion
    runs in standalone (no containerd) mode via oras.

    Temporary indexes are left in place and cleaned up out-of-band by the
    clean.yml workflow (bakery clean temp-registry) rather than deleted here.

    The orchestration itself lives in the ``imagetools`` plugin
    (:meth:`ImageToolsPlugin.publish`); this command is a thin wrapper.

    Replaces `bakery ci merge`; the latter is preserved as a thin alias.
    """
    # Imported locally to avoid bloating module load time when this command
    # isn't invoked.
    from posit_bakery.plugins.registry import get_plugin

    if dev_stream is not None:
        log.warning("--dev-stream is deprecated, use --dev-channel instead.")
        if dev_channel is None:
            dev_channel = dev_stream
    get_plugin("imagetools").publish(
        metadata_file=metadata_file,
        context=context,
        image_name=image_name,
        temp_registry=temp_registry,
        dry_run=dry_run,
        dev_channel=dev_channel,
        dev_spec=dev_spec,
        jobs=jobs,
        summary=summary,
        summary_format=summary_format,
    )


@app.command()
@with_verbosity_flags
def readme(
    context: Annotated[
        Path,
        typer.Option(
            exists=True,
            file_okay=False,
            dir_okay=True,
            readable=True,
            resolve_path=True,
            help="The root path to use. Defaults to the current working directory where invoked.",
        ),
    ] = auto_path(),
    dev_versions: Annotated[
        Optional[DevVersionInclusionEnum],
        typer.Option(
            help="Include or exclude development versions defined in config.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = DevVersionInclusionEnum.INCLUDE,
    dev_channel: Annotated[
        Optional[ReleaseChannelEnum],
        typer.Option(
            "--dev-channel",
            help="Filter development versions to a specific release channel.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    dev_stream: Annotated[
        Optional[ReleaseChannelEnum],
        typer.Option(
            "--dev-stream",
            help="Deprecated: use --dev-channel instead.",
            hidden=True,
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    matrix_versions: Annotated[
        Optional[MatrixVersionInclusionEnum],
        typer.Option(
            help="Include or exclude versions defined in image matrix.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = MatrixVersionInclusionEnum.INCLUDE,
    check: Annotated[
        bool,
        typer.Option(
            "--check",
            help="Validate README length against Docker Hub's limit, without authenticating or pushing.",
        ),
    ] = False,
) -> None:
    """Push image READMEs to Docker Hub.

    Pushes the README.md from each image directory to the corresponding Docker Hub
    repository description. Only pushes for eligible images: latest versions,
    matrix versions, and non-development versions with Docker Hub registries configured.

    Requires DOCKER_HUB_README_USERNAME and DOCKER_HUB_README_PASSWORD environment
    variables to be set with a Personal Access Token (PAT). Organization Access Tokens
    cannot update repository descriptions.

    With --check, only validates that eligible READMEs are within Docker Hub's
    25,000-byte full_description limit. Requires no credentials and makes no network
    calls, so it is safe to run in fork PR CI.
    """
    if dev_stream is not None:
        log.warning("--dev-stream is deprecated, use --dev-channel instead.")
        if dev_channel is None:
            dev_channel = dev_stream
    settings = BakerySettings(
        dev_versions=dev_versions,
        dev_channel=dev_channel,
        matrix_versions=matrix_versions,
    )
    config: BakeryConfig = BakeryConfig.from_context(context, settings)
    targets = select_targets(config, settings)

    if check:
        violations = find_oversized_readmes(targets)
        if violations:
            for violation in violations:
                stderr_console.print(f"❌ {violation}", style="error")
            raise typer.Exit(code=1)
        stderr_console.print("✅ All READMEs are within Docker Hub's length limit", style="success")
        return

    try:
        count = push_readmes(targets)
    except (ValueError, RuntimeError) as e:
        stderr_console.print(f"❌ {e}", style="error")
        raise typer.Exit(code=1)

    if count > 0:
        stderr_console.print(f"✅ Pushed {count} README(s) to Docker Hub", style="success")
    else:
        stderr_console.print("No READMEs pushed", style="dim")


@app.command()
@with_verbosity_flags
def summary(
    summary_file: Annotated[
        list[Path],
        typer.Argument(
            help="Path to one or more `--summary-format json` files from `bakery build --summary` or `bakery ci publish --summary`."
        ),
    ],
    output: Annotated[Path, typer.Option("--output", help="Path to write the combined Markdown report to.")],
    disclaimer: Annotated[
        Optional[str],
        typer.Option(
            "--disclaimer",
            help="If set, prepended to the report as a warning banner (e.g. when an upstream job failed).",
        ),
    ] = None,
) -> None:
    """Merge one or more `--summary-format json` files into a single GitHub-Flavored
    Markdown report, suitable for `$GITHUB_STEP_SUMMARY`.

    Multiple files describing the same target (e.g. one file per platform for a
    multi-platform target) are combined, not concatenated -- see `BuildSummary.merge()`.

    A file that can't be read or parsed is skipped with a warning rather than raising --
    this command is a best-effort report on top of an otherwise-passing build, run under
    GitHub Actions' default `bash -eo pipefail` shell with no `continue-on-error`, so an
    uncaught exception here would fail the whole job over a report, not a build.
    """
    summaries = []
    for f in summary_file:
        try:
            summaries.append(BuildSummary.from_json_file(f))
        except (OSError, json.JSONDecodeError, ValidationError) as e:
            stderr_console.print(f"⚠️  Skipping unreadable summary file '{f}': {e}")
    combined = BuildSummary.merge(summaries)
    output.write_text(combined.to_markdown(disclaimer=disclaimer))


def _parse_scan_outcomes(values: list[str]) -> dict[str, str]:
    outcomes = {}
    for value in values:
        tool, _, outcome = value.partition("=")
        if tool not in TOOLS or outcome not in OUTCOME_VALUES:
            raise typer.BadParameter(
                f"expected TOOL=OUTCOME with TOOL in {sorted(TOOLS)} and OUTCOME in {sorted(OUTCOME_VALUES)}"
            )
        outcomes[tool] = outcome
    return outcomes


@app.command(name="vulnerability-report")
@with_verbosity_flags
def vulnerability_report(
    output_dir: Annotated[
        Path, typer.Option("--output-dir", help="Directory to write `<uid>.sarif` and the CycloneDX files to.")
    ],
    metadata_file: Annotated[
        Optional[Path],
        typer.Argument(
            help="Path to the build metadata JSON file for one platform build. Omit it for scans of pulled "
            "images: targets then come from the scan results and no image digest is recorded."
        ),
    ] = None,
    context: Annotated[
        Path, typer.Option(help="The root path to use. Scan results are read from `<context>/results`.")
    ] = auto_path(),
    scan_outcome: Annotated[
        Optional[list[str]],
        typer.Option(
            "--scan-outcome",
            help="Outcome of a scanner step as TOOL=OUTCOME (repeatable). Tools: trivy, wizcli. "
            "Outcomes: success, failure, skipped, cancelled. Omitted tools are reported as skipped.",
        ),
    ] = None,
    image_platform: Annotated[
        str | None,
        typer.Option(help="Build platform to use when metadata is omitted or does not specify one (e.g. linux/amd64)."),
    ] = None,
    wiz_version: Annotated[
        str | None, typer.Option(help="Wiz CLI version to record in the SARIF; wizcli omits it from its own output.")
    ] = None,
) -> None:
    """Write SARIF and CycloneDX vulnerability files from Trivy and Wiz scan results."""
    outcomes = _parse_scan_outcomes(scan_outcome or [])
    try:
        warnings = write_vulnerability_artifacts(
            metadata_file,
            context / "results",
            outcomes,
            output_dir,
            fallback_platform=normalize_platform(image_platform) if image_platform else None,
            wiz_version=wiz_version,
        )
    except VulnerabilityReportError as e:
        stderr_console.print(f"❌ {e}")
        raise typer.Exit(1)
    for w in warnings:
        stderr_console.print(f"⚠️  {w}")
