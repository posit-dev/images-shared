import json
import logging
import re
from copy import deepcopy
from pathlib import Path
from shutil import copy2
from typing import Annotated, Union, Self, Any

import jinja2
from pydantic import Field, field_validator, model_validator
from pydantic_core.core_schema import ValidationInfo

from posit_bakery.config.dependencies import DependencyVersionsField
from posit_bakery.config.image.posit_product.const import ReleaseChannelEnum
from posit_bakery.config.registry import BaseRegistry
from posit_bakery.config.registry import Registry
from posit_bakery.config.shared import BakeryPathMixin, BakeryYAMLModel
from posit_bakery.const import DevVersionInclusionEnum, JINJA2_TEMPLATE_EXTENSIONS
from .build_os import DEFAULT_PLATFORMS, TargetPlatform
from .parsed_version import ParsedVersion
from .variant import ImageVariant
from .version_os import ImageVersionOS
from ..templating import jinja2_env
from ..templating.render import normalize_rendered_output
from ...error import BakeryFileError, BakeryRenderError, BakeryTemplateError, BakeryRenderErrorGroup

log = logging.getLogger(__name__)


class ImageVersion(BakeryPathMixin, BakeryYAMLModel):
    """Model representing a version of an image."""

    parent: Annotated[
        Union[BakeryYAMLModel, None], Field(exclude=True, default=None, description="Parent Image object.")
    ]
    name: Annotated[str, Field(description="The full image version.")]
    subpath: Annotated[
        str,
        Field(
            default_factory=lambda data: data.get("name", "").replace(" ", "-").lower(),
            min_length=1,
            description="Subpath under the image to use for the image version.",
        ),
    ]
    extraRegistries: Annotated[
        list[Registry | BaseRegistry],
        Field(
            default_factory=list,
            description="List of additional registries to use for this image version with registries defined "
            "globally or for the image.",
        ),
    ]
    overrideRegistries: Annotated[
        list[Registry | BaseRegistry],
        Field(
            default_factory=list,
            description="List of registries to use in place of registries defined globally or for the image.",
        ),
    ]
    latest: Annotated[
        bool, Field(default=False, description="Flag to indicate if this is the latest version of the image.")
    ]
    ephemeral: Annotated[
        bool,
        Field(
            exclude=True,
            default=False,
            description="Flag to indicate if this is an ephemeral image version rendering. If enabled, the version "
            "will be rendered and deleted after each operation.",
        ),
    ]
    isDevelopmentVersion: Annotated[
        bool,
        Field(
            exclude=True,
            default=False,
            description="Flag to indicate if this is a development version.",
        ),
    ]
    isMatrixVersion: Annotated[
        bool,
        Field(
            exclude=True,
            default=False,
            description="Flag to indicate if this is a matrix version.",
        ),
    ]
    isLatestPatchCombination: Annotated[
        bool,
        Field(
            exclude=True,
            default=False,
            description="Flag set on matrix versions whose dependency versions are the latest patch for their "
            "(major.minor, ...) group. Used to gate ``LATEST_PATCH``-filtered tag patterns.",
        ),
    ]
    os: Annotated[
        list[ImageVersionOS],
        Field(
            default_factory=list,
            validate_default=True,
            description="List of supported ImageVersionOS objects for this image version.",
        ),
    ]
    dependencies: Annotated[
        list[DependencyVersionsField],
        Field(
            default_factory=list,
            validate_default=True,
            description="Dependency to install, pinned to a list of versions.",
        ),
    ]
    values: Annotated[
        dict[str, str],
        Field(
            default_factory=dict,
            validate_default=True,
            description="Arbitrary key-value pairs used in template rendering.",
        ),
    ]
    buildTarget: Annotated[
        str | None,
        Field(default=None, description="Target build stage for the Docker --target flag."),
    ]
    metadata: Annotated[
        dict[str, Any],
        Field(
            exclude=True,
            default_factory=dict,
            description="Private metadata store for internal use. Not settable via bakery.yaml.",
        ),
    ]

    def matches_dev_filter(
        self,
        dev_versions: DevVersionInclusionEnum,
        dev_channel: ReleaseChannelEnum | None = None,
    ) -> tuple[bool, str | None]:
        """Check whether this version should be included given dev version filters.

        :param dev_versions: Whether dev versions are included, excluded, or the only versions.
        :param dev_channel: If set, only include dev versions from this release channel.
        :return: A tuple of (included, reason). If excluded, reason explains why.
        """
        if self.isDevelopmentVersion and dev_versions == DevVersionInclusionEnum.EXCLUDE:
            return False, "excluded by --dev-versions exclude"
        if not self.isDevelopmentVersion and dev_versions == DevVersionInclusionEnum.ONLY:
            return False, "not a development version (excluded by --dev-versions only)"
        if dev_channel is not None and self.isDevelopmentVersion:
            # For collapsed builds (two channels at the same version), release_channels
            # holds every channel; fall back to the single release_channel otherwise.
            all_channels_raw = self.metadata.get("release_channels")
            if all_channels_raw:
                # Normalize to ReleaseChannelEnum — collapsed metadata may store plain strings.
                channel_set: set[ReleaseChannelEnum] = set()
                for c in all_channels_raw:
                    try:
                        channel_set.add(ReleaseChannelEnum(c))
                    except ValueError:
                        log.warning(f"Unknown release channel in metadata: {c!r}, skipping")
            else:
                version_channel = self.metadata.get("release_channel")
                # Normalize to ReleaseChannelEnum — defensive against plain strings.
                if version_channel is not None and not isinstance(version_channel, ReleaseChannelEnum):
                    try:
                        version_channel = ReleaseChannelEnum(version_channel)
                    except ValueError:
                        log.warning(f"Unknown release channel in metadata: {version_channel!r}")
                        version_channel = None
                channel_set = {version_channel} if version_channel is not None else set()
            if dev_channel not in channel_set:
                if len(channel_set) > 1:
                    vc_str = ", ".join(sorted(c.value for c in channel_set))
                    vc_str = f"[{vc_str}]"
                else:
                    canonical = self.metadata.get("release_channel")
                    vc_str = getattr(canonical, "value", str(canonical))
                return False, f"dev channel '{vc_str}' does not match --dev-channel '{dev_channel.value}'"
        return True, None

    @property
    def is_latest_release(self) -> bool:
        """Whether ``--latest`` selects this version.

        A development version is never the latest release, even if it carries the
        flag: ``--latest`` selects the newest *release*. Every dev-version
        constructor currently hardcodes ``latest=False``, so the second clause is
        belt-and-braces -- but this predicate is what CI gates key on to decide
        what gets security-scanned, and a wrong boolean there fails silently.

        Deliberately a plain ``property`` and not a ``computed_field``:
        ImageVersion is round-tripped back into bakery.yaml via ``model_dump``
        (see ``BakeryConfig.patch_version``), and a computed field would write a
        derived key into the user's config file.
        """
        return self.latest and not self.isDevelopmentVersion

    def matches_latest_filter(self, latest: bool) -> tuple[bool, str | None]:
        """Check whether this version should be included given the ``--latest`` filter.

        Shares :pyattr:`is_latest_release` with the ``latest`` field emitted by
        ``bakery ci matrix``, so a workflow gating on that field and a caller
        passing ``--latest`` always select the same versions.

        :param latest: Whether the --latest filter is active. When False, every
            version is included and the filter is a no-op.
        :return: A tuple of (included, reason). If excluded, reason explains why.
        """
        if not latest or self.is_latest_release:
            return True, None
        if self.isDevelopmentVersion:
            return False, "development version ignored by --latest"
        return False, "not the latest version (excluded by --latest)"

    @field_validator("extraRegistries", "overrideRegistries", mode="after")
    @classmethod
    def deduplicate_registries(
        cls, registries: list[Registry | BaseRegistry], info: ValidationInfo
    ) -> list[Registry | BaseRegistry]:
        """Ensures that the registries list is unique and warns on duplicates.

        :param registries: List of registries to deduplicate.
        :param info: ValidationInfo containing the data being validated.

        :return: A list of unique registries.
        """
        unique_registries = set(registries)
        for unique_registry in unique_registries:
            if registries.count(unique_registry) > 1:
                log.warning(
                    f"Duplicate registry defined in config for version '{info.data.get('name')}': "
                    f"{unique_registry.base_url}"
                )
        return sorted(list(unique_registries), key=lambda r: r.base_url)

    @field_validator("os", mode="after")
    @classmethod
    def check_os_not_empty(cls, os: list[ImageVersionOS], info: ValidationInfo) -> list[ImageVersionOS]:
        """Ensures that the os list is not empty.

        :param os: List of ImageVersionOS objects to check.
        :param info: ValidationInfo containing the data being validated.

        :return: The unmodified list of ImageVersionOS objects.
        """
        # Check that name is defined since it will already propagate a validation error if not.
        if info.data.get("name") and not os:
            log.warning(
                f"No OSes defined for image version '{info.data['name']}'. At least one OS should be defined for "
                f"complete tagging and labeling of images."
            )
        return os

    @field_validator("os", mode="after")
    @classmethod
    def deduplicate_os(cls, os: list[ImageVersionOS], info: ValidationInfo) -> list[ImageVersionOS]:
        """Ensures that the os list is unique and warns on duplicates.

        :param os: List of ImageVersionOS objects to deduplicate.
        :param info: ValidationInfo containing the data being validated.

        :return: A list of unique ImageVersionOS objects.
        """
        unique_oses = set(os)
        for unique_os in unique_oses:
            if info.data.get("name") and os.count(unique_os) > 1:
                log.warning(f"Duplicate OS defined in config for image version '{info.data['name']}': {unique_os.name}")

        return sorted(list(unique_oses), key=lambda o: o.name)

    @field_validator("os", mode="after")
    @classmethod
    def make_single_os_primary(cls, os: list[ImageVersionOS], info: ValidationInfo) -> list[ImageVersionOS]:
        """Ensures that at most one OS is marked as primary.

        :param os: List of ImageVersionOS objects to check.
        :param info: ValidationInfo containing the data being validated.

        :return: The list of ImageVersionOS objects with at most one primary OS.
        """
        # If there's only one OS, mark it as primary by default.
        if len(os) == 1:
            # Skip warning if name already propagates an error.
            if info.data.get("name") and not os[0].primary:
                log.info(
                    f"Only one OS, {os[0].name}, defined for image version {info.data['name']}. Marking it as primary "
                    f"OS."
                )
            os[0].primary = True
        return os

    @field_validator("os", mode="after")
    @classmethod
    def max_one_primary_os(cls, os: list[ImageVersionOS], info: ValidationInfo) -> list[ImageVersionOS]:
        """Ensures that at most one OS is marked as primary.

        :param os: List of ImageVersionOS objects to check.
        :param info: ValidationInfo containing the data being validated.

        :return: The list of ImageVersionOS objects with at most one primary OS.

        :raises ValueError: If more than one OS is marked as primary.
        """
        primary_os_count = sum(1 for o in os if o.primary)
        if primary_os_count > 1:
            raise ValueError(
                f"Only one OS can be marked as primary for image version '{info.data['name']}'. "
                f"Found {primary_os_count} OSes marked primary."
            )
        elif info.data.get("name") and primary_os_count == 0:
            log.warning(
                f"No OS marked as primary for image version '{info.data['name']}'. "
                "At least one OS should be marked as primary for complete tagging and labeling of images."
            )
        return os

    @field_validator("dependencies", mode="after")
    @classmethod
    def check_duplicate_dependencies(
        cls, dependencies: list[DependencyVersionsField], info: ValidationInfo
    ) -> list[DependencyVersionsField]:
        """Ensures that the dependencies list is unique and errors on duplicates.

        :param dependencies: List of dependencies to deduplicate.
        :param info: ValidationInfo containing the data being validated.

        :return: A list of unique dependencies.

        :raises ValueError: If duplicate dependencies are found.
        """
        error_message = ""
        seen_dependencies = set()
        for d in dependencies:
            if d.dependency in seen_dependencies:
                if not error_message:
                    error_message = f"Duplicate dependencies found in image '{info.data['name']}':\n"
                error_message += f" - {d.dependency}\n"
            seen_dependencies.add(d.dependency)
        if error_message:
            raise ValueError(error_message.strip())
        return dependencies

    @model_validator(mode="after")
    def extra_registries_or_override_registries(self) -> Self:
        """Ensures that only one of extraRegistries or overrideRegistries is defined.

        :raises ValueError: If both extraRegistries and overrideRegistries are defined.
        """
        if self.extraRegistries and self.overrideRegistries:
            raise ValueError(
                f"Only one of 'extraRegistries' or 'overrideRegistries' can be defined for image version '{self.name}'."
            )
        return self

    @model_validator(mode="after")
    def resolve_parentage(self) -> Self:
        """Sets the parent for all OSes in this image version."""
        for version_os in self.os:
            version_os.parent = self
        return self

    @property
    def path(self) -> Path | None:
        """Returns the path to the image version directory.

        :raises ValueError: If the parent image does not have a valid path.
        """
        if self.parent is None or self.parent.path is None:
            raise ValueError("Parent image must resolve a valid path.")
        return Path(self.parent.path) / Path(self.subpath)

    @property
    def all_registries(self) -> list[Registry | BaseRegistry]:
        """Returns the merged registries for this image version.

        :return: A list of registries that includes the overrideRegistiries or the version's extraRegistries and any
            registries from the parent image.
        """
        # If overrideRegistries are set, return those directly.
        if self.overrideRegistries:
            return deepcopy(self.overrideRegistries)

        # Otherwise, merge the registries from the image version and its parent.
        all_registries = deepcopy(self.extraRegistries)
        if self.parent is not None:
            for registry in self.parent.all_registries:
                if registry not in all_registries:
                    all_registries.append(registry)

        return all_registries

    @property
    def supported_platforms(self) -> list[TargetPlatform]:
        """Returns a list of supported target platforms for this image version.
        :return: A list of TargetPlatform objects supported by this image version.
        """
        if not self.os:
            return DEFAULT_PLATFORMS

        platforms = []

        for version_os in self.os:
            for platform in version_os.platforms:
                if platform not in platforms:
                    platforms.append(platform)
        return platforms

    @property
    def parsed_version(self) -> ParsedVersion | None:
        """Return the parsed semver/calver representation of ``self.name``.

        Returns ``None`` for matrix versions (without warning) and for
        unparseable names (with a single ``log.warning`` from
        ``ParsedVersion.parse``).
        """
        if self.isMatrixVersion:
            return None
        return ParsedVersion.parse(self.name)

    def artifact_urls_file(self, version_os: "ImageVersionOS") -> Path:
        """Repo-root-relative path of the planned artifact lookup for an OS (unique per version group and OS)."""
        name = f"artifact-urls.{version_os.extension or 'default'}.tsv"
        return (self.path / name).relative_to(self.parent.parent.path)

    def _write_artifact_urls(self, version_os: "ImageVersionOS | None") -> None:
        """Write ``<Docker architecture>\t<URL>`` rows for the OS's planned artifacts, one per architecture."""
        if version_os is None or not version_os.artifactURLs:
            return
        rows = []
        for arch, url in version_os.artifactURLs.items():
            if any(c.isspace() for c in arch + url):
                raise ValueError(f"Artifact lookup entry for '{arch}' contains whitespace: {url!r}")
            rows.append(f"{arch}\t{url}\n")
        (self.parent.parent.path / self.artifact_urls_file(version_os)).write_text("".join(rows), encoding="utf-8")

    def _containerfile_os(self, tpl_rel_path: str) -> "ImageVersionOS | None":
        """Match a Containerfile template name's OS extension to this version's OSes."""
        ext = tpl_rel_path.removesuffix(".jinja2").split(".")[-1]
        return next((o for o in self.os if o.extension == ext), None)

    def generate_template_values(
        self,
        variant: Union["ImageVariant", None] = None,
        version_os: Union["ImageVersionOS", None] = None,
    ) -> dict[str, Any]:
        """Generates the template values for rendering.

        :param variant: The ImageVariant object.
        :param version_os: The ImageVersionOS object, if applicable.

        :return: A dictionary of values to use for rendering version templates.
        """
        values = {
            "Image": {
                "Name": self.parent.name,
                "DisplayName": self.parent.displayName,
                "Version": self.name,
                "IsDevelopmentVersion": self.isDevelopmentVersion,
            },
            "Path": {
                "Base": ".",
                "Image": str(self.parent.path.relative_to(self.parent.parent.path)),
                "Version": str(Path(self.parent.path / self.subpath).relative_to(self.parent.parent.path)),
            },
            "Dependencies": {d.dependency: d.versions for d in self.dependencies},
        }
        if variant is not None:
            values["Image"]["Variant"] = variant.name
        if version_os is not None:
            values["Image"]["OS"] = {
                "Name": version_os.buildOS.name,
                "Family": version_os.buildOS.family.value,
                "Version": version_os.buildOS.version,
                "Codename": version_os.buildOS.codename,
            }
            if version_os.artifactDownloadURL is not None:
                values["Image"]["DownloadURL"] = str(version_os.artifactDownloadURL)
            if version_os.artifactURLs:
                values["Image"]["ArtifactURLsFile"] = str(self.artifact_urls_file(version_os))
        if self.values:
            values.update(self.values)

        log.debug(f"Generated template values: {json.dumps(values, indent=2)}")

        return values

    def render_files(
        self,
        variants: list[ImageVariant] | None = None,
        regex_filters: list[str] | None = None,
    ):
        """Render a new image version from the template.

        :param variants: Optional list of ImageVariant objects to render Containerfiles for each variant.
        :param regex_filters: Optional list of regex patterns to filter which templates to render.

        :raises BakeryFileError: If the template path does not exist.
        :raises BakeryRenderError: If a template fails to render.
        :raises BakeryRenderErrorGroup: If multiple templates fail to render.
        """
        # Check that template path exists
        if not self.parent.template_path.is_dir():
            raise BakeryFileError(f"Image '{self.parent.name}' template path does not exist", self.parent.template_path)

        # Create new version directory
        if not self.path.is_dir():
            log.debug(f"Creating new image version directory [bold]{self.path}")
            self.path.mkdir(parents=True)

        env = jinja2_env(
            loader=jinja2.ChoiceLoader(
                [
                    jinja2.FileSystemLoader(self.parent.template_path),
                    jinja2.PackageLoader("posit_bakery.config.templating", "macros"),
                ]
            ),
            autoescape=jinja2.select_autoescape(
                default_for_string=False,
                default=False,
            ),
            undefined=jinja2.StrictUndefined,
            keep_trailing_newline=True,
        )

        exceptions = []

        # Render templates to version directory
        # This is using walk instead of list_templates to ensure that the macro files are not rendered into the version.
        for root, dirs, files in self.parent.template_path.walk():
            for file in files:
                tpl_full_path = (Path(root) / file).resolve()
                tpl_rel_path = str(tpl_full_path.relative_to(self.parent.template_path))

                if regex_filters and not any(re.match(regex, tpl_rel_path) for regex in regex_filters):
                    log.debug(f"Skipping template [bright_black]{tpl_rel_path}[/] due to filter patterns")
                    continue

                # Check if this is a Jinja2 template file
                is_jinja2_template = any(tpl_rel_path.endswith(ext) for ext in JINJA2_TEMPLATE_EXTENSIONS)

                if not is_jinja2_template:
                    # Copy non-template files verbatim
                    output_file = self.path / tpl_rel_path
                    output_file.parent.mkdir(parents=True, exist_ok=True)
                    copy2(tpl_full_path, output_file)
                    log.debug(f"[bright_black]Copying [bold]{output_file}")
                    continue

                try:
                    tpl = env.get_template(tpl_rel_path)
                except jinja2.TemplateError as e:
                    log.error(f"Failed to load template [bold]{tpl_rel_path}[/] for image '{self.parent.name}'")
                    exceptions.append(
                        BakeryRenderError(
                            cause=e,
                            context=self.parent.parent.path,
                            image=self.parent.name,
                            version=self.name,
                            template=Path(tpl_full_path),
                        )
                    )
                    continue

                # If variants are specified, render Containerfile for each variant
                if tpl_rel_path.startswith("Containerfile") and variants:
                    containerfile_base_name = tpl_rel_path.removesuffix(".jinja2")

                    # Attempt to match the OS from the Containerfile name
                    os_ext = containerfile_base_name.split(".")[-1]
                    containerfile_os = None
                    for _os in self.os:
                        if _os.extension == os_ext:
                            log.debug(f"Matched OS extension [bold]{os_ext}[/] to version OS [bold]{_os.name}[/]")
                            containerfile_os = _os
                            break
                    if self.os and os_ext != "Containerfile" and containerfile_os is None:
                        log.info(
                            f"Skipping rendering '{tpl_rel_path}' for image version '{self.parent.name}/{self.name}' "
                            "since no matching os extension found in defined OS extensions "
                            f"{[_os.extension for _os in self.os]}"
                        )
                        continue

                    self._write_artifact_urls(containerfile_os)
                    for variant in variants:
                        template_values = self.generate_template_values(variant, containerfile_os)
                        containerfile: Path = self.path / f"{containerfile_base_name}.{variant.extension}"
                        try:
                            rendered = tpl.render(**template_values)
                        except (jinja2.TemplateError, BakeryTemplateError) as e:
                            log.error(
                                f"Failed to render template [bold]{tpl_rel_path}[/] for image '{self.parent.name}' "
                                f"version '{self.name}' variant '{variant.name}'"
                            )
                            exceptions.append(
                                BakeryRenderError(
                                    cause=e,
                                    context=self.parent.parent.path,
                                    image=self.parent.name,
                                    version=self.name,
                                    variant=variant.name,
                                    template=Path(tpl_full_path),
                                    destination=Path(containerfile),
                                )
                            )
                            continue
                        log.debug(f"[bright_black]Rendering [bold]{containerfile}")
                        copy2(tpl_full_path, containerfile)
                        containerfile.write_text(normalize_rendered_output(rendered))

                # Render other templates once
                else:
                    rel_path = tpl_rel_path.removesuffix(".jinja2")
                    output_file = self.path / rel_path
                    output_file.parent.mkdir(parents=True, exist_ok=True)
                    # Variant-less Containerfiles still need their OS values and artifact lookup.
                    plain_os = (
                        self._containerfile_os(tpl_rel_path) if tpl_rel_path.startswith("Containerfile") else None
                    )
                    self._write_artifact_urls(plain_os)
                    template_values = self.generate_template_values(None, plain_os)
                    try:
                        rendered = tpl.render(**template_values)
                    except (jinja2.TemplateError, BakeryTemplateError) as e:
                        log.error(
                            f"Failed to render template [bold]{tpl_rel_path}[/] for image '{self.parent.name}' "
                            f"version '{self.name}'"
                        )
                        exceptions.append(
                            BakeryRenderError(
                                cause=e,
                                context=self.parent.parent.path,
                                image=self.parent.name,
                                version=self.name,
                                template=Path(tpl_rel_path),
                                destination=output_file,
                            )
                        )
                        continue
                    log.debug(f"[bright_black]Rendering [bold]{output_file}")
                    copy2(tpl_full_path, output_file)
                    output_file.write_text(normalize_rendered_output(rendered))

        if exceptions:
            if len(exceptions) == 1:
                raise exceptions[0]
            raise BakeryRenderErrorGroup("One or more template rendering errors occurred", exceptions)
