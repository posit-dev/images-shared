import re
from enum import Enum
from typing import Annotated

from pydantic import Field, field_serializer

from posit_bakery.config.shared import BakeryYAMLModel
from posit_bakery.config.templating.render import jinja2_env
from posit_bakery.const import REGEX_IMAGE_TAG_SUFFIX_ALLOWED_CHARACTERS_PATTERN


# TODO: Consider how to implement filter logic either as part of TagPattern or as part of images
class TagPatternFilter(str, Enum):
    """Enum representing filters for tag patterns."""

    ALL = "all"  # Matches all image targets.
    LATEST = "latest"  # Matches the image targets at the latest image version.
    LATEST_PATCH = "latestPatch"  # Matches matrix rows that are the latest patch for their minor combination.
    PRIMARY_OS = "primaryOS"  # Matches image targets using the primary OS.
    PRIMARY_VARIANT = "primaryVariant"  # Matches image targets of the primary variant.
    CHANNEL_LATEST = "channelLatest"  # Suppresses tags when the build targets an older-than-head channel version.


class TagPattern(BakeryYAMLModel):
    """Model representing a tag pattern for images in the Bakery configuration."""

    patterns: list[
        Annotated[
            str,
            Field(
                pattern=r"^([a-z0-9-_.]|(?P<jinja>\{{2}.+?}{2}))+$",
                description="Tag pattern using Jinja2 syntax.",
                examples=["{{ Version }}-{{ OS }}-{{ Variant }}", "latest"],
            ),
        ]
    ]
    only: Annotated[
        list[TagPatternFilter],
        Field(
            default_factory=lambda: [TagPatternFilter.ALL],
            description="Filters for which image targets should use the tag pattern(s). All filters listed must be "
            "true for the tag pattern to be applied.",
        ),
    ]

    @field_serializer("only")
    def serialize_only(self, only: list[TagPatternFilter]):  # no return hint: keeps the enum in the schema
        """Dump filters as plain strings so bakery.yaml writers (ruamel) can represent them."""
        return [f.value for f in only]

    def render(self, **kwargs) -> list[str]:
        """Render the Jinja2 tag patterns with the provided keyword arguments.

        :param kwargs: Key-value pairs to render variables in the Jinja2 tag template.
        """
        rendered_tags = []
        for pattern in self.patterns:
            if "{{ OS }}" in pattern and not kwargs.get("OS"):
                continue
            if "{{ Variant }}" in pattern and not kwargs.get("Variant"):
                continue
            if "{{ Channel }}" in pattern and not kwargs.get("Channel"):
                continue

            env = jinja2_env()
            template = env.from_string(pattern)
            tag = template.render(**kwargs)
            tag = tag.strip()
            tag = tag.strip("-._")  # Ensure no leading or trailing separators.

            # Ensure tag is safe for use.
            tag = re.sub(REGEX_IMAGE_TAG_SUFFIX_ALLOWED_CHARACTERS_PATTERN, "-", tag)

            # An empty suffix would become a bare repository reference (implicit :latest).
            if tag:
                rendered_tags.append(tag)

        return rendered_tags

    def __hash__(self):
        """Hash the TagPattern based on its patterns and only fields."""
        return hash((tuple(self.patterns), tuple(self.only)))


def _shared_latest_tag_patterns() -> list[TagPattern]:
    """Return the LATEST-filtered tag patterns shared by every default-pattern set.

    These patterns don't reference ``Version``, so they're version-shape-agnostic and
    safe to use for both static-version images (where ``Version`` may be ``"1.2.3"``)
    and matrix images (where ``Version`` may be a composite like ``"R4.3.3-python3.11.15"``).
    """
    return [
        TagPattern(
            patterns=["{{ OS }}-{{ Variant }}"],
            only=[TagPatternFilter.LATEST],
        ),
        TagPattern(
            patterns=["{{ OS }}"],
            only=[TagPatternFilter.LATEST, TagPatternFilter.PRIMARY_VARIANT],
        ),
        TagPattern(
            patterns=["{{ Variant }}"],
            only=[TagPatternFilter.LATEST, TagPatternFilter.PRIMARY_OS],
        ),
        TagPattern(
            patterns=["latest"],
            only=[TagPatternFilter.LATEST, TagPatternFilter.PRIMARY_OS, TagPatternFilter.PRIMARY_VARIANT],
        ),
    ]


def default_tag_patterns() -> list[TagPattern]:
    """Return the default tag patterns for images in the Bakery configuration.

    The default patterns include various combinations of Version, OS, and Variant,
    allowing for flexible tagging of images based on their attributes.

    :return: A list of TagPattern objects representing the default tag patterns.
    """
    return [
        TagPattern(
            patterns=["{{ Version }}-{{ OS }}-{{ Variant }}", "{{ Version | stripMetadata }}-{{ OS }}-{{ Variant }}"],
            only=[TagPatternFilter.ALL],
        ),
        TagPattern(
            patterns=["{{ Version }}-{{ Variant }}", "{{ Version | stripMetadata }}-{{ Variant }}"],
            only=[TagPatternFilter.PRIMARY_OS],
        ),
        TagPattern(
            patterns=["{{ Version }}-{{ OS }}", "{{ Version | stripMetadata }}-{{ OS }}"],
            only=[TagPatternFilter.PRIMARY_VARIANT],
        ),
        TagPattern(
            patterns=["{{ Version }}", "{{ Version | stripMetadata }}"],
            only=[TagPatternFilter.PRIMARY_OS, TagPatternFilter.PRIMARY_VARIANT],
        ),
        *_shared_latest_tag_patterns(),
        TagPattern(
            patterns=["{{ Channel }}-{{ OS }}-{{ Variant }}"],
            only=[TagPatternFilter.CHANNEL_LATEST],
        ),
        TagPattern(
            patterns=["{{ Channel }}-{{ Variant }}"],
            only=[TagPatternFilter.CHANNEL_LATEST, TagPatternFilter.PRIMARY_OS],
        ),
        TagPattern(
            patterns=["{{ Channel }}-{{ OS }}"],
            only=[TagPatternFilter.CHANNEL_LATEST, TagPatternFilter.PRIMARY_VARIANT],
        ),
        TagPattern(
            patterns=["{{ Channel }}"],
            only=[TagPatternFilter.CHANNEL_LATEST, TagPatternFilter.PRIMARY_OS, TagPatternFilter.PRIMARY_VARIANT],
        ),
    ]


def default_matrix_tag_patterns() -> list[TagPattern]:
    """Return the default tag patterns for matrix images in the Bakery configuration.

    Matrix images use composite version names (e.g., "R4.3.3-python3.11.15") where the
    hyphen separators conflict with the stripMetadata filter, which strips from the last
    hyphen onward. This set excludes stripMetadata patterns to avoid tag collisions across
    matrix combinations.

    The ``stripPatch`` variants emit additional minor-only tags (e.g., "R4.3-python3.11")
    for rows that represent the latest patch in their (minor, ...) group, gated by the
    ``LATEST_PATCH`` filter so non-latest rows do not collide on the stripped tag.

    :return: A list of TagPattern objects representing the default matrix tag patterns.
    """
    return [
        TagPattern(
            patterns=["{{ Version }}-{{ OS }}-{{ Variant }}"],
            only=[TagPatternFilter.ALL],
        ),
        TagPattern(
            patterns=["{{ Version | stripPatch }}-{{ OS }}-{{ Variant }}"],
            only=[TagPatternFilter.LATEST_PATCH],
        ),
        TagPattern(
            patterns=["{{ Version }}-{{ Variant }}"],
            only=[TagPatternFilter.PRIMARY_OS],
        ),
        TagPattern(
            patterns=["{{ Version | stripPatch }}-{{ Variant }}"],
            only=[TagPatternFilter.LATEST_PATCH, TagPatternFilter.PRIMARY_OS],
        ),
        TagPattern(
            patterns=["{{ Version }}-{{ OS }}"],
            only=[TagPatternFilter.PRIMARY_VARIANT],
        ),
        TagPattern(
            patterns=["{{ Version | stripPatch }}-{{ OS }}"],
            only=[TagPatternFilter.LATEST_PATCH, TagPatternFilter.PRIMARY_VARIANT],
        ),
        TagPattern(
            patterns=["{{ Version }}"],
            only=[TagPatternFilter.PRIMARY_OS, TagPatternFilter.PRIMARY_VARIANT],
        ),
        TagPattern(
            patterns=["{{ Version | stripPatch }}"],
            only=[TagPatternFilter.LATEST_PATCH, TagPatternFilter.PRIMARY_OS, TagPatternFilter.PRIMARY_VARIANT],
        ),
        TagPattern(
            patterns=["{{ Channel }}-{{ Variant }}"],
            only=[TagPatternFilter.CHANNEL_LATEST, TagPatternFilter.PRIMARY_OS],
        ),
        TagPattern(
            patterns=["{{ Channel }}-{{ OS }}"],
            only=[TagPatternFilter.CHANNEL_LATEST, TagPatternFilter.PRIMARY_VARIANT],
        ),
        TagPattern(
            patterns=["{{ Channel }}"],
            only=[TagPatternFilter.CHANNEL_LATEST, TagPatternFilter.PRIMARY_OS, TagPatternFilter.PRIMARY_VARIANT],
        ),
        *_shared_latest_tag_patterns(),
    ]
