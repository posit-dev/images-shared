import logging
from enum import Enum
from pathlib import Path
from typing import Annotated, Optional

import python_on_whales
import typer

from posit_bakery.build import build_targets as run_build_targets, bake_plan_json
from posit_bakery.cli.common import normalize_platform, with_verbosity_flags, with_temporary_storage, parse_dev_spec
from posit_bakery.config import BakeryConfig
from posit_bakery.config.settings import BakeryConfigFilter, BakerySettings
from posit_bakery.targets.selection import select_targets, exit_if_no_targets
from posit_bakery.config.image.posit_product.const import ReleaseChannelEnum
from posit_bakery.config.image.posit_product.errors import (
    ArtifactNotAvailableError,
    VersionSubstitutionError,
)
from posit_bakery.const import DevVersionInclusionEnum, MatrixVersionInclusionEnum, SummaryOutputFormat
from posit_bakery.error import BakeryBuildErrorGroup, BakeryToolRuntimeError
from posit_bakery.config.image.build_os import DEFAULT_PLATFORMS
from posit_bakery.image import BuildSummary, ImageBuildStrategy
from posit_bakery.log import stderr_console, stdout_console
from posit_bakery.util import auto_path

log = logging.getLogger(__name__)


class RichHelpPanelEnum(str, Enum):
    """Enum for categorizing options into rich help panels."""

    BUILD_CONFIGURATION_AND_OUTPUTS = "Build Configuration & Outputs"
    FILTERS = "Filters"


@with_verbosity_flags
@with_temporary_storage
def build(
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
    strategy: Annotated[
        Optional[ImageBuildStrategy],
        typer.Option(
            case_sensitive=False,
            help="The strategy to use when building the image. 'bake' requires Docker Buildkit and builds "
            "images in parallel. 'build' can use generic container builders, such as Podman, and builds "
            "images concurrently, bounded by --jobs.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = ImageBuildStrategy.BAKE,
    fail_fast: Annotated[
        Optional[bool],
        typer.Option(
            "--fail-fast",
            help="Terminate builds on the first failure.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = False,
    retry: Annotated[
        int,
        typer.Option(
            min=0,
            help="Number of times to retry a failed build.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = 0,
    jobs: Annotated[
        Optional[int],
        typer.Option(
            "--jobs",
            "-j",
            min=1,
            show_default=False,
            help="Maximum number of targets to build concurrently for '--strategy build' "
            "(ignored for '--strategy bake'). Defaults to the BAKERY_MAX_CONCURRENCY env var "
            "or a built-in default.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = None,
    plan: Annotated[
        Optional[bool],
        typer.Option(
            "--plan",
            help="Print the bake plan and exit. Only supported with '--strategy bake'; "
            "errors out under '--strategy build'.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = False,
    summary: Annotated[
        Optional[bool],
        typer.Option(
            "--summary",
            help="After building, report per-target sizes and layer counts alongside "
            "build/tag counts. With --plan, prints counts only and builds nothing.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = False,
    summary_format: Annotated[
        Optional[SummaryOutputFormat],
        typer.Option(
            "--summary-format",
            help="Output format for --summary. 'table' prints to stderr; 'json' prints to stdout.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = SummaryOutputFormat.TABLE,
    load: Annotated[
        Optional[bool],
        typer.Option(
            help="Load the image to Docker after building.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = True,
    push: Annotated[
        Optional[bool],
        typer.Option(
            help="Push the image to its registry tags after building.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = False,
    clean: Annotated[
        Optional[bool],
        typer.Option(
            help="Clean up intermediary and temporary files after building. Disable for debugging.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = True,
    metadata_file: Annotated[
        Optional[Path],
        typer.Option(
            writable=True,
            resolve_path=True,
            help="The path to write JSON build metadata to once builds are finished. Each entry is "
            "keyed by image-target UID. With '--strategy build' the file is written only after all "
            "targets succeed; with '--strategy bake' buildx owns the file. A target built for more "
            "than one platform in a single invocation yields an index descriptor with no platform, "
            "which downstream 'dgoss run' and 'ci publish' cannot resolve, so this requires "
            "--image-platform to select a single platform when any target supports more than one.",
            rich_help_panel="Build Configuration & Outputs",
        ),
    ] = None,
    pull: Annotated[
        Optional[bool],
        typer.Option(
            help="Always pull the latest version of base images.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = False,
    cache: Annotated[
        Optional[bool],
        typer.Option(
            help="Enable layer caching for image builds.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = True,
    cache_registry: Annotated[
        Optional[str],
        typer.Option(
            show_default=False,
            help="External registry to use for layer caching.",
            rich_help_panel=RichHelpPanelEnum.BUILD_CONFIGURATION_AND_OUTPUTS,
        ),
    ] = None,
    temp_registry: Annotated[
        Optional[str],
        typer.Option(
            help="Temporary registry to use for multiplatform split/merge builds.",
            rich_help_panel="Build Configuration & Outputs",
        ),
    ] = None,
    image_name: Annotated[
        Optional[str],
        typer.Option(
            show_default=False,
            help="The exact image name, or /regex/ for a regular expression, to isolate builds to.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    image_version: Annotated[
        Optional[str],
        typer.Option(
            show_default=False,
            help="The image version or version prefix to isolate builds to.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    image_variant: Annotated[
        Optional[str],
        typer.Option(
            show_default=False,
            help="Exact image variant name, or /regex/, to isolate builds to.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    image_os: Annotated[
        Optional[str],
        typer.Option(
            show_default=False,
            help="The exact image OS name, or /regex/ for a regular expression, to isolate builds to.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    image_platform: Annotated[
        Optional[list[str]],
        typer.Option(
            show_default=False,
            help="The exact image platform(s) to isolate builds to, e.g. 'linux/amd64' or 'amd64' (regex not supported). "
            "Image build targets incompatible with the given platform(s) will be skipped.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = None,
    dev_versions: Annotated[
        Optional[DevVersionInclusionEnum],
        typer.Option(
            help="Include or exclude development version builds defined in config.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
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
    latest: Annotated[
        Optional[bool],
        typer.Option(
            "--latest",
            help="Build only the latest version of each image. Development versions are ignored by this filter.",
            rich_help_panel=RichHelpPanelEnum.FILTERS,
        ),
    ] = False,
    recent: Annotated[
        int | None,
        typer.Option(
            "--recent",
            min=1,
            help="Build only the N highest-sorted release versions of each non-matrix image.",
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
) -> None:
    """Builds images in the context path

    If no options are provided, the command will auto-discover all images in the current
    directory and generate a temporary bake plan to execute for all targets.

    Requires the Docker Engine and CLI to be installed and running for `--strategy bake`.

    Requires Docker, Podman, or nerdctl to be installed and running for `--strategy build`.
    """
    if dev_stream is not None:
        log.warning("--dev-stream is deprecated, use --dev-channel instead.")
        if dev_channel is None:
            dev_channel = dev_stream
    # Accept bare architectures like `amd64` and reject `/regex/`, matching `dgoss run` and the scan commands.
    image_platform = [normalize_platform(p) for p in image_platform] if image_platform else image_platform
    settings = BakerySettings(
        filter=BakeryConfigFilter(
            image_name=image_name,
            image_version=image_version,
            image_variant=image_variant,
            image_os=image_os,
            image_platform=image_platform or [],
        ),
        dev_versions=dev_versions,
        dev_channel=dev_channel,
        matrix_versions=matrix_versions,
        latest=latest,
        recent=recent,
        clean_temporary=clean,
        cache_registry=cache_registry,
        temp_registry=temp_registry,
        dev_spec=dev_spec,  # type: ignore[arg-type]  # typer requires str annotation; parse_dev_spec callback delivers DevBuildSpec at runtime
    )

    try:
        config: BakeryConfig = BakeryConfig.from_context(context, settings)
    except (ArtifactNotAvailableError, VersionSubstitutionError) as e:
        stderr_console.print(f"❌ {e}", style="error")
        raise typer.Exit(code=1)

    targets = select_targets(config, settings)
    exit_if_no_targets(targets, settings, context="build")

    # Initialize build_result so nested functions can reference it
    build_result = None

    def _emit_summary(*, sizes: bool) -> None:
        """Render `--summary` for the current target set.

        :param sizes: `False` is the pre-build view -- counts only, used under `--plan`,
            which builds nothing, so every size column would be a dash. `True` measures the
            artifacts the build just produced (or failed to) and renders the per-target
            breakdown.
        """
        build_summary = BuildSummary.from_image_targets(targets, platforms=image_platform)
        if sizes:
            build_summary.measure_sizes(
                targets,
                push=push,
                load=load,
                jobs=jobs,
                succeeded_uids=build_result.succeeded_uids if build_result else None,
            )
        if summary_format == SummaryOutputFormat.JSON:
            stdout_console.print_json(data=build_summary.as_dict())
        else:
            stderr_console.print(build_summary.table(sizes=sizes))

    def _try_emit_summary() -> None:
        """`_emit_summary()`, but on the failure paths: it must never itself prevent the
        original build failure from being reported and exited on."""
        try:
            _emit_summary(sizes=True)
        except Exception:
            log.debug("Failed to emit --summary on the build-failure path", exc_info=True)

    if plan:
        if strategy == ImageBuildStrategy.BUILD:
            # TODO: This should turn into dry-run behavior eventually.
            stderr_console.print(
                "❌ The --plan option is not supported with the 'build' strategy. "
                "Please use the 'bake' strategy to print the bake plan.",
                style="error",
            )
            raise typer.Exit(code=1)
        if summary and summary_format == SummaryOutputFormat.JSON:
            stderr_console.print(
                "❌ --summary-format json is not supported with --plan, which already writes "
                "the bake plan as JSON to stdout. Use --summary-format table, or drop --plan.",
                style="error",
            )
            raise typer.Exit(code=1)
        stdout_console.print_json(bake_plan_json(config.base_path, targets, push=push))
        if summary:
            _emit_summary(sizes=False)
        # --plan is the dry-run flag, with or without --summary: never fall through to a build.
        raise typer.Exit(code=0)

    if metadata_file is not None:
        multi = [
            t for t in targets if len(image_platform or (t.image_os.platforms if t.image_os else DEFAULT_PLATFORMS)) > 1
        ]
        if multi:
            stderr_console.print(
                "❌ --metadata-file requires a single platform: the following target(s) build for "
                "multiple platforms, which produces an index descriptor with no platform that "
                "'dgoss run' / 'ci publish' cannot resolve. Pass a single --image-platform (e.g. "
                "'linux/amd64'):\n  - " + "\n  - ".join(sorted(t.uid for t in multi)),
                style="error",
            )
            raise typer.Exit(code=1)

    try:
        build_result = run_build_targets(
            base_path=config.base_path,
            targets=targets,
            temp_registry=config.settings.temp_registry,
            clean_temporary=config.settings.clean_temporary,
            load=load,
            push=push,
            pull=pull,
            cache=cache,
            platforms=image_platform,
            strategy=strategy,
            fail_fast=fail_fast,
            retry=retry,
            metadata_file=metadata_file,
            jobs=jobs,
        )
    except BakeryBuildErrorGroup as e:
        build_result = getattr(e, "build_result", None)
        stderr_console.print(str(e))
        stderr_console.print("❌ Build failed", style="error")
        if summary:
            _try_emit_summary()
        raise typer.Exit(code=1)
    except (python_on_whales.DockerException, BakeryToolRuntimeError) as e:
        build_result = getattr(e, "build_result", None)
        stderr_console.print("❌ Build failed", style="error")
        if summary:
            _try_emit_summary()
        raise typer.Exit(code=1)

    stderr_console.print("✅ Build completed", style="success")
    if summary:
        _emit_summary(sizes=True)
