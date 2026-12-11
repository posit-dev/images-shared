import abc
import logging
from copy import deepcopy
from typing import Annotated, Self

from pydantic import Field, field_validator, model_validator

from posit_bakery.config.image.build_os import DEFAULT_PLATFORMS
from posit_bakery.config.image.posit_product.const import ReleaseChannelEnum
from posit_bakery.config.image.version import ImageVersion
from posit_bakery.config.image.version_os import ImageVersionOS
from posit_bakery.config.registry import BaseRegistry, Registry
from posit_bakery.config.shared import BakeryYAMLModel
from posit_bakery.config.tag import TagPattern

log = logging.getLogger(__name__)


class BaseImageDevelopmentVersion(BakeryYAMLModel, abc.ABC):
    """Base class for tool options in the bakery configuration."""

    parent: Annotated[BakeryYAMLModel | None, Field(exclude=True, default=None, description="Parent Image object.")]
    sourceType: Annotated[
        str,
        Field(
            description="Type of source used to retrieve the primary artifact version and download URL. "
            "Overridden in subclasses as a unique discriminator field."
        ),
    ]
    extraRegistries: Annotated[
        list[Registry | BaseRegistry],
        Field(
            default_factory=list,
            description="List of additional registries to use for this image development version with registries "
            "defined globally or for the image.",
        ),
    ]
    overrideRegistries: Annotated[
        list[Registry | BaseRegistry],
        Field(
            default_factory=list,
            description="List of registries to use in place of registries defined globally or for the image.",
        ),
    ]
    extraTagPatterns: Annotated[
        list[TagPattern],
        Field(
            default_factory=list, description="Tag patterns appended to the image's tag patterns for this dev version."
        ),
    ]
    overrideTagPatterns: Annotated[
        list[TagPattern],
        Field(
            default_factory=list,
            description="Tag patterns to use in place of the image's tagPatterns and extraTagPatterns for this dev "
            "version.",
        ),
    ]
    os: Annotated[
        list[ImageVersionOS],
        Field(
            default_factory=list,
            validate_default=True,
            description="List of supported ImageVersionOS objects for this image development version.",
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
    version_override: Annotated[
        str | None,
        Field(
            exclude=True,
            default=None,
            description="Version pinned by a workflow dispatch spec (--dev-spec). When set, "
            "bypasses CDN/dependency discovery so the build targets exactly this version. "
            "The stream model also forwards it to the channel resolver for URL construction; "
            "the dependency model returns it directly from get_version().",
        ),
    ]

    @field_validator("extraRegistries", "overrideRegistries", mode="after")
    @classmethod
    def deduplicate_registries(cls, registries: list[Registry | BaseRegistry]) -> list[Registry | BaseRegistry]:
        """Ensures that the registries list is unique and warns on duplicates.

        :param registries: List of registries to deduplicate.
        :param info: ValidationInfo containing the data being validated.

        :return: A list of unique registries.
        """
        unique_registries = set(registries)
        for unique_registry in unique_registries:
            if registries.count(unique_registry) > 1:
                log.warning(
                    f"Duplicate registry defined in config for image development version: {unique_registry.base_url}"
                )
        return sorted(list(unique_registries), key=lambda r: r.base_url)

    @field_validator("os", mode="after")
    @classmethod
    def check_os_not_empty(cls, os: list[ImageVersionOS]) -> list[ImageVersionOS]:
        """Ensures that the os list is not empty.

        :param os: List of ImageVersionOS objects to check.
        :param info: ValidationInfo containing the data being validated.

        :return: The unmodified list of ImageVersionOS objects.
        """
        # Check that name is defined since it will already propagate a validation error if not.
        if not os:
            log.warning(
                "No OSes defined for image development version. At least one OS should be "
                "defined for complete tagging and labeling of images."
            )
        return os

    @field_validator("os", mode="after")
    @classmethod
    def deduplicate_os(cls, os: list[ImageVersionOS]) -> list[ImageVersionOS]:
        """Ensures that the os list is unique and warns on duplicates.

        :param os: List of ImageVersionOS objects to deduplicate.
        :param info: ValidationInfo containing the data being validated.

        :return: A list of unique ImageVersionOS objects.
        """
        unique_oses = set(os)
        for unique_os in unique_oses:
            if os.count(unique_os) > 1:
                log.warning(f"Duplicate OS defined in config for image development version: {unique_os.name}")

        return sorted(list(unique_oses), key=lambda o: o.name)

    @field_validator("os", mode="after")
    @classmethod
    def make_single_os_primary(cls, os: list[ImageVersionOS]) -> list[ImageVersionOS]:
        """Ensures that at most one OS is marked as primary.

        :param os: List of ImageVersionOS objects to check.
        :param info: ValidationInfo containing the data being validated.

        :return: The list of ImageVersionOS objects with at most one primary OS.
        """
        # If there's only one OS, mark it as primary by default.
        if len(os) == 1:
            # Skip warning if name already propagates an error.
            if not os[0].primary:
                os[0].primary = True

        return os

    @field_validator("os", mode="after")
    @classmethod
    def max_one_primary_os(cls, os: list[ImageVersionOS]) -> list[ImageVersionOS]:
        """Ensures that at most one OS is marked as primary.

        :param os: List of ImageVersionOS objects to check.
        :param info: ValidationInfo containing the data being validated.

        :return: The list of ImageVersionOS objects with at most one primary OS.

        :raises ValueError: If more than one OS is marked as primary.
        """
        primary_os_count = sum(1 for o in os if o.primary)
        if primary_os_count > 1:
            raise ValueError(
                f"Only one OS can be marked as primary for image development version. "
                f"Found {primary_os_count} OSes marked primary."
            )
        elif primary_os_count == 0:
            log.warning(
                "No OS marked as primary for image development version. "
                "At least one OS should be marked as primary for complete tagging and labeling of images."
            )

        return os

    @model_validator(mode="after")
    def extra_registries_or_override_registries(self) -> Self:
        """Ensures that only one of extraRegistries or overrideRegistries is defined.

        :raises ValueError: If both extraRegistries and overrideRegistries are defined.
        """
        if self.extraRegistries and self.overrideRegistries:
            raise ValueError(
                "Only one of 'extraRegistries' or 'overrideRegistries' can be defined for image development version."
            )
        return self

    @model_validator(mode="after")
    def extra_tag_patterns_or_override_tag_patterns(self) -> Self:
        """Ensures that extraTagPatterns and overrideTagPatterns are not both non-empty.

        :raises ValueError: If both extraTagPatterns and overrideTagPatterns are non-empty.
        """
        if self.extraTagPatterns and self.overrideTagPatterns:
            raise ValueError(
                "Only one of 'extraTagPatterns' or 'overrideTagPatterns' can be defined for image development version."
            )
        return self

    @model_validator(mode="after")
    def resolve_parentage(self) -> Self:
        """Sets the parent for all OSes in this image version."""
        for version_os in self.os:
            version_os.parent = self
        return self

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

    @abc.abstractmethod
    def get_version(self) -> str:
        """Retrieve the version string for this image development version.

        :return: The version string.
        """
        raise NotImplementedError("Subclasses must implement get_version method.")

    @abc.abstractmethod
    def get_url_by_os(self, generalize_architecture: bool = False) -> dict[str, str]:
        """Retrieve the URLs for each OS for this image development version.

        :return: A map of OS names to their corresponding URL strings.
        """
        raise NotImplementedError("Subclasses must implement get_url method.")

    def get_release_channel(self) -> ReleaseChannelEnum | None:
        """Return the release channel for this development version, if known.

        :return: The ReleaseChannelEnum value, or None if not applicable.
        """
        return None

    def _resolve_os_urls(self) -> list[ImageVersionOS]:
        """Resolve artifact download URLs for each OS.

        Returns a list of OSes whose URLs could be resolved. The default
        implementation resolves all OSes at once via get_url_by_os().
        Subclasses may override for per-OS error handling.
        """
        default_urls = self.get_url_by_os(generalize_architecture=False)
        generalized_urls = None
        for os_version in self.os:
            if os_version.platforms != DEFAULT_PLATFORMS:
                if generalized_urls is None:
                    generalized_urls = self.get_url_by_os(generalize_architecture=True)
                os_version.artifactDownloadURL = generalized_urls.get(os_version.name, "")
            else:
                os_version.artifactDownloadURL = default_urls.get(os_version.name, "")
        return list(self.os)

    def _get_dependencies_for_matrix(self, version: str) -> list:
        """Return the dependency list to attach when the parent image has a matrix.

        The default returns the parent's image-level constraints, which is correct
        for stream-based dev versions. Subclasses override this when the dev version
        itself carries the meaningful dependency dimension (e.g. a dependency-sourced
        dev version where the resolved version *is* the matrix axis).
        """
        return self.parent.resolve_dependency_versions()

    def as_image_version(self):
        """Convert this development version to a standard image version.

        Calls _resolve_os_urls() to populate artifact download URLs.
        The channel subclass overrides _resolve_os_urls() to exclude
        OSes whose platform is unavailable in the product channel.

        When the parent image has a matrix, the returned ImageVersion reuses the
        matrix's subpath and is flagged as a matrix version so it shares the same
        Containerfile template as the production matrix builds.

        :raises RuntimeError: If no OSes remain after URL resolution.
        """
        resolved_os = self._resolve_os_urls()
        if not resolved_os:
            raise RuntimeError(f"No OSes could be resolved for {repr(self)}")

        version = self.get_version()
        metadata = {}
        # Dev versions that track a channel head expose resolved_channel_latest (set during
        # version resolution). Surface it so floating {{ Channel }} tags are suppressed when the
        # build targets an older-than-head version. getattr keeps this safe for any future
        # subclass that does not track a channel; absence defaults is_channel_latest to True.
        resolved_channel_latest = getattr(self, "resolved_channel_latest", None)
        if resolved_channel_latest is not None:
            metadata["channel_latest"] = resolved_channel_latest
        release_channel = self.get_release_channel()
        if release_channel is not None:
            metadata["release_channel"] = release_channel

        has_matrix_parent = self.parent is not None and self.parent.matrix is not None
        if has_matrix_parent:
            subpath = self.parent.matrix.subpath
            ephemeral = False
            is_matrix_version = True
            dependencies = self._get_dependencies_for_matrix(version)
        else:
            subpath = f".dev-{version}".replace(" ", "-").lower()
            ephemeral = True
            is_matrix_version = False
            dependencies = self.parent.resolve_dependency_versions()

        return ImageVersion(
            name=version,
            subpath=subpath,
            parent=self.parent,
            extraRegistries=self.extraRegistries,
            overrideRegistries=self.overrideRegistries,
            extraTagPatterns=self.extraTagPatterns,
            overrideTagPatterns=self.overrideTagPatterns,
            os=resolved_os,
            values=self.values,
            latest=False,
            dependencies=dependencies,
            ephemeral=ephemeral,
            isDevelopmentVersion=True,
            isMatrixVersion=is_matrix_version,
            metadata=metadata,
        )
