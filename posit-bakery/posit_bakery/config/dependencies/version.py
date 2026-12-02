import re
from typing import Annotated, Self, Any

from packaging.version import InvalidVersion, Version
from pydantic import Field, model_validator, field_validator
from ruamel.yaml.scalarfloat import ScalarFloat
from ruamel.yaml.scalarint import ScalarInt

from posit_bakery.config.shared import BakeryYAMLModel


_ROLLING_MAX = ("stable", "oldstable")
_STRIP_PATCH_RE = re.compile(r"(\d+\.\d+)(?:\.\d+)+")
_VERSION_SUBSTRING_RE = re.compile(r"\d+(?:\.\d+)+")


def strip_patch(s: str) -> str:
    """Collapse dotted numeric runs in a string to their first two segments.

    Any ``\\d+(\\.\\d+)+`` substring with three or more components reduces to
    ``MAJOR.MINOR``; 4+ component versions (e.g. ``1.2.3.4``) collapse the
    same way, not partially (which the old ``(\\d+\\.\\d+)\\.\\d+`` regex did,
    producing ``1.2.4``).

    Shared between the ``stripPatch`` Jinja filter and matrix latest-patch
    grouping so the two stay consistent — anything that would render the
    same after the filter must land in the same group, otherwise rows
    collide on the rendered tag.
    """
    return _STRIP_PATCH_RE.sub(r"\1", s)


def extract_versions(s: str) -> tuple["DependencyVersion", ...]:
    """Return every ``\\d+(\\.\\d+)+`` substring in ``s`` parsed as a
    ``DependencyVersion``.

    Returning a tuple (rather than the first match) is load-bearing: it lets
    values with several version segments (e.g. ``"go1.24-lib2.3.1"``) sort on
    the later segment when the earlier one ties. Unparseable substrings are
    skipped; the empty tuple means no version was found.
    """
    parsed: list[DependencyVersion] = []
    for match in _VERSION_SUBSTRING_RE.finditer(s):
        try:
            parsed.append(DependencyVersion(match.group()))
        except InvalidVersion:
            continue
    return tuple(parsed)


class DependencyVersion(Version):
    """A version class for dependencies that extends packaging's Version.

    We require this so we can properly handle versions that are specified that
    only include a major and minor version, such as "1.4".
    The packaging library treats this a "1.4.0".

    This class overrides the minor and micro properties to return None if
    they were not specified in the original version string.

    The original version string is preserved for string representation, since
    the packaging library normalizes versions (e.g. "2026.03.0-212" becomes
    "2026.3.0.post212").
    """

    _has_minor: bool
    _has_micro: bool
    _original: str

    def __init__(self, version: str):
        """Initialize the DepencencyVersion with a version string."""

        # Strip off leading "v" if present. Common for GitHub tags/releases.
        if version.startswith("v"):
            version = version[1:]

        # Initialize the parent class to catch any version parsing errors.
        super().__init__(version)

        # Preserve the original version string for faithful string representation.
        self._original = version

        # Track how the version was specified
        parts = version.split(".")
        self._has_minor = len(parts) > 1
        self._has_micro = len(parts) > 2

    def __deepcopy__(self, memo: dict[int, Any]) -> Self:
        """Return a copy without depending on packaging's internal state."""
        copied = type(self)(self._original)
        memo[id(self)] = copied
        return copied

    def __str__(self) -> str:
        """Return the original version string."""
        return self._original

    @property
    def minor(self) -> int | None:
        """Return the minor version, or None if not specified.

        This overrides the parent class to return 0 if the minor is unspecified.
        """

        if self._has_minor:
            return super().minor

        return None

    @property
    def micro(self) -> int | None:
        """Return the micro version, or None if not specified.

        This overrides the parent class to return 0 if the micro is unspecified.
        """

        if self._has_micro:
            return super().micro

        return None


class VersionConstraint(BakeryYAMLModel):
    """Define versions using a constraint.

    :param latest: Whether to include the latest version.
    :param count: Number of versions to include.
    :param max: Maximum version to include.
    :param min: Minimum version to include.

    At least one of `latest` or `max` must be specified.

    If `latest` is True and no other fields are set, `count` defaults to 1.

    Examples:
    ---------

    Include the 2 most recent minor versions of R, using the latest patch
    version for each minor version:

    ```yaml
    latest: true
    count: 2
    ```

    Include the latest patch version of Python 3.12:

    ```
    max: "3.12"
    count: 1
    ```

    Include all minor versions of R starting from 4.0, using the latest
    patch version for each minor version:

    ```yaml
    latest: true
    min: "4.0"
    ```

    """

    count: Annotated[
        int | None, Field(default=None, gt=0, description="Number of versions to include. Must be greater than 0.")
    ]
    latest: Annotated[bool | None, Field(default=None, description="Include the latest version.")]
    max: Annotated[str | None, Field(default=None, description="Maximum version to include.")]
    min: Annotated[str | None, Field(default=None, description="Minimum version to include.")]

    @field_validator("max", "min", mode="before")
    @classmethod
    def validate_version_string(cls, v: Any) -> str | None:
        """Ensure that version strings are properly converted to strings."""
        if isinstance(v, (int, float, ScalarFloat, ScalarInt)):
            return str(v)
        return v

    @model_validator(mode="after")
    def validate_minimum_required_fields(self) -> Self:
        """Ensure we have enough fields to calculate a list of versions."""

        if self.latest and all([f is None for f in [self.count, self.max, self.min]]):
            # Default to 1 version if latest is True and no other fields are set.
            self.count = 1
            return self

        if all([f is None for f in [self.latest, self.max]]):
            raise ValueError("Version constraint must specify 'latest' or 'max'.")

        return self

    @model_validator(mode="after")
    def validate_versions_constraint_mutually_exclusive(self) -> Self:
        """Ensure that the versions constraint is valid."""

        if self.latest is not None:
            if self.max is not None:
                raise ValueError("Cannot specify both 'latest' and 'max' in versions constraint.")

        if self.count is not None:
            if self.latest is not None and self.min is not None:
                raise ValueError("Cannot specify 'count' with both 'latest' and 'min' in versions constraint.")
            if self.max is not None and self.min is not None:
                raise ValueError("Cannot specify 'count' with both 'max' and 'min' in versions constraint.")

        return self

    @property
    def has_rolling_max(self) -> bool:
        return self.max in _ROLLING_MAX

    @model_validator(mode="after")
    def validate_max_min(self) -> Self:
        """Ensure that the versions constraint has valid value combinations."""

        if self.max is not None and self.min is not None:
            min_version = DependencyVersion(self.min)
            if not self.has_rolling_max and min_version > DependencyVersion(self.max):
                raise ValueError("Cannot specify 'min' that is greater than 'max' in version constraint.")

        return self

    def _filter_range(self, versions: list[DependencyVersion]) -> list[DependencyVersion]:
        """Filter the versions based on the min and max constraints.

        Since the python packaging library treats "1.4" as "1.4.0", we need to
        handle filtering differently based on how the min and max were specified.

        For max, we want to retain all the patch versions that match a given
        minor version if it does not have a micro version if the max was
        specified without a micro version. Similarly if, only a major version
        was specified, we want to retain all minor and patch versions that
        match the major version.

        :param versions: List of versions to filter.

        :return: List of versions that match the min and max constraints.
        """

        filtered_versions = versions

        if self.has_rolling_max:
            filtered_versions = self._filter_minor([v for v in versions if not v.is_prerelease])
            if self.max == "oldstable":
                if len(filtered_versions) < 2:
                    raise ValueError("max: oldstable requires at least two released minor versions.")
                filtered_versions = filtered_versions[1:]
            elif not filtered_versions:
                raise ValueError("max: stable requires at least one released version.")
        elif self.max is not None:
            max_ = DependencyVersion(self.max)
            filtered_versions = [
                v
                for v in filtered_versions
                if (max_.minor is None and v.major == max_.major)
                or (max_.micro is None and v.major == max_.major and v.minor == max_.minor)
                or v <= max_
            ]

        if self.min is not None:
            min_ = DependencyVersion(self.min)
            if self.has_rolling_max and min_ > filtered_versions[0]:
                raise ValueError(f"min: {self.min} exceeds max: {self.max} (resolved to {filtered_versions[0]}).")
            filtered_versions = [v for v in filtered_versions if v >= min_]

        return filtered_versions

    def _filter_minor(self, versions: list[DependencyVersion]) -> list[DependencyVersion]:
        """Filter the versions to only include the latest patch version for each minor version.

        :param versions: List of versions to filter.

        :return: List of versions that only include the latest patch version for each minor version.
        """

        # Ensure versions are sorted in descending order
        versions = sorted(versions, reverse=True)
        found = set()

        filtered_versions = []
        for v in versions:
            minor_id = (v.major, v.minor)
            if minor_id not in found:
                filtered_versions.append(v)
                found.add(minor_id)

        return filtered_versions

    def resolve_versions(self, available_versions: list[DependencyVersion]) -> list[DependencyVersion]:
        """Resolve the versions based on the constraint and available versions.

        :param available_versions: List of available versions to filter.

        :return: List of versions that match the constraint.
        """

        versions = sorted(available_versions, reverse=True)
        # Filter based on min and max
        versions = self._filter_range(versions)
        # Filter to the most recent patch version for each minor version
        versions = self._filter_minor(versions)

        if self.count is not None:
            versions = versions[: self.count]

        return versions
