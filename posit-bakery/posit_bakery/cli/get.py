import json
import logging
from pathlib import Path
from typing import Annotated, Optional

import typer

from posit_bakery.cli.common import with_verbosity_flags
from posit_bakery.config.config import BakeryConfig
from posit_bakery.config.settings import BakerySettings, BakeryConfigFilter
from posit_bakery.targets.selection import select_targets
from posit_bakery.config.image.posit_product.const import ReleaseChannelEnum
from posit_bakery.const import DevVersionInclusionEnum, GetTagsOutputFormat, MatrixVersionInclusionEnum
from posit_bakery.error import BakeryFilterError
from posit_bakery.log import stderr_console, stdout_console
from posit_bakery.util import auto_path

app = typer.Typer(no_args_is_help=True)
log = logging.getLogger(__name__)


def _format_component_output(targets: list) -> dict:
    """Format tags output grouped by image components (name/version/variant/os)."""
    data = {}
    for target in targets:
        image = target.image_name
        version = target.image_version.name
        tag_list = target.tags.as_strings()

        image_node = data.setdefault(image, {})

        if target.image_variant is None and target.image_os is None:
            # No variant, no OS: tags directly under version
            image_node.setdefault(version, []).extend(tag_list)
        elif target.image_variant is None:
            # No variant, has OS: tags under version -> os_name
            version_node = image_node.setdefault(version, {})
            version_node.setdefault(target.image_os.name, []).extend(tag_list)
        elif target.image_os is None:
            # Has variant, no OS: tags under version -> variant_name
            version_node = image_node.setdefault(version, {})
            version_node.setdefault(target.image_variant.name, []).extend(tag_list)
        else:
            # Has both variant and OS: full nesting
            version_node = image_node.setdefault(version, {})
            variant_node = version_node.setdefault(target.image_variant.name, {})
            variant_node.setdefault(target.image_os.name, []).extend(tag_list)

    return data


def _format_uid_output(targets: list) -> dict:
    """Format tags output keyed by target uid."""
    return {target.uid: target.tags.as_strings() for target in targets}


@app.command()
@with_verbosity_flags
def tags(
    image_name: Annotated[
        str | None, typer.Option(help="Exact image name, or /regex/ for a regular expression, to isolate tags to.")
    ] = None,
    image_version: Annotated[str | None, typer.Option(help="The image version to isolate tags to.")] = None,
    image_variant: Annotated[
        str | None, typer.Option(help="Exact image variant name, or /regex/, to isolate tags to.")
    ] = None,
    image_os: Annotated[str | None, typer.Option(help="Exact image OS name, or /regex/, to isolate tags to.")] = None,
    dev_versions: Annotated[
        Optional[DevVersionInclusionEnum],
        typer.Option(
            help="Include development versions defined in config.",
            rich_help_panel="Filters",
        ),
    ] = DevVersionInclusionEnum.EXCLUDE,
    dev_channel: Annotated[
        Optional[ReleaseChannelEnum],
        typer.Option(
            "--dev-channel",
            help="Filter development versions to a specific release channel.",
            rich_help_panel="Filters",
        ),
    ] = None,
    dev_stream: Annotated[
        Optional[ReleaseChannelEnum],
        typer.Option(
            "--dev-stream",
            help="Deprecated: use --dev-channel instead.",
            hidden=True,
            rich_help_panel="Filters",
        ),
    ] = None,
    matrix_versions: Annotated[
        Optional[MatrixVersionInclusionEnum],
        typer.Option(
            help="Include versions defined in image matrix.",
            rich_help_panel="Filters",
        ),
    ] = MatrixVersionInclusionEnum.EXCLUDE,
    latest: Annotated[
        Optional[bool],
        typer.Option(
            "--latest",
            help="Show tags only for the latest version of each image. "
            "Development versions are ignored by this filter.",
            rich_help_panel="Filters",
        ),
    ] = False,
    output: Annotated[
        Optional[GetTagsOutputFormat],
        typer.Option(
            help="Output format for tags.",
            rich_help_panel="Output",
        ),
    ] = GetTagsOutputFormat.COMPONENT,
    context: Annotated[
        Path,
        typer.Option(
            exists=True,
            file_okay=False,
            dir_okay=True,
            readable=True,
            writable=True,
            resolve_path=True,
            help="The root path to use. Defaults to the current working directory where invoked.",
        ),
    ] = auto_path(),
):
    """Get the list of tags that would be built for the given context and filters."""
    if dev_stream is not None:
        log.warning("--dev-stream is deprecated, use --dev-channel instead.")
        if dev_channel is None:
            dev_channel = dev_stream
    try:
        settings = BakerySettings(
            filter=BakeryConfigFilter(
                image_name=image_name,
                image_version=image_version,
                image_variant=image_variant,
                image_os=image_os,
            ),
            dev_versions=dev_versions,
            dev_channel=dev_channel,
            matrix_versions=matrix_versions,
            latest=latest,
        )
        config: BakeryConfig = BakeryConfig.from_context(context, settings)
        targets = select_targets(config, settings)

        if output == GetTagsOutputFormat.UID:
            data = _format_uid_output(targets)
        else:
            data = _format_component_output(targets)

        stdout_console.print(json.dumps(data, indent=2))

    except BakeryFilterError:
        raise
    except Exception:
        log.exception("Failed to load bakery config")
        raise typer.Exit(code=1)


@app.command()
@with_verbosity_flags
def version(
    image_name: Annotated[
        str,
        typer.Argument(
            show_default=False,
            help="The image name to query.",
        ),
    ],
    subpath: Annotated[
        Optional[str],
        typer.Option(
            "--subpath",
            show_default=False,
            help="Find the version with this subpath.",
        ),
    ] = None,
    context: Annotated[
        Path,
        typer.Option(
            exists=True,
            file_okay=False,
            dir_okay=True,
            readable=True,
            writable=True,
            resolve_path=True,
            help="The root path to use. Defaults to the current working directory where invoked.",
        ),
    ] = auto_path(),
) -> None:
    """Get a version name from bakery.yaml.

    \b
    Returns the latest version by default. Use --subpath to find a version by its
    configured subpath instead.

    \b
    Examples:
      bakery get version connect                    Find the latest version
      bakery get version connect --subpath 2026.03  Find version with subpath '2026.03'
    """
    try:
        config = BakeryConfig.from_context(context)
        image = config.model.get_image(image_name)
        if image is None:
            stderr_console.print(f"Image '{image_name}' does not exist in the config.", style="error")
            raise typer.Exit(code=1)

        if not subpath:
            for v in image.versions:
                if v.latest:
                    stdout_console.print(v.name, highlight=False)
                    return
            stderr_console.print(f"No latest version found for image '{image_name}'.", style="error")
            raise typer.Exit(code=1)

        found = image.get_version_by_subpath(subpath)
        if found is None:
            stderr_console.print(
                f"No version found with subpath '{subpath}' for image '{image_name}'.",
                style="error",
            )
            raise typer.Exit(code=1)

        stdout_console.print(found.name, highlight=False)

    except typer.Exit:
        raise
    except Exception as e:
        stderr_console.print(str(e), style="error")
        raise typer.Exit(code=1)
