import datetime
import re
from unittest.mock import patch, MagicMock

import pytest
import python_on_whales
from pydantic import ValidationError

from posit_bakery.config.dependencies import PythonDependencyVersions, RDependencyVersions
from posit_bakery.config.image.parsed_version import ParsedVersion
from posit_bakery.config.image.variant import ImageVariant
from posit_bakery.config.image.posit_product.const import ReleaseChannelEnum
from posit_bakery.config.tag import default_tag_patterns, TagPattern, TagPatternFilter
from posit_bakery.const import OCI_LABEL_PREFIX, POSIT_LABEL_PREFIX
from posit_bakery.error import BakeryError, BakeryToolRuntimeError
from posit_bakery.image.image_metadata import BuildMetadata
from posit_bakery.image.image_target import ImageTarget, ImageTargetSettings, Tag
from posit_bakery.settings import SETTINGS
from posit_bakery.targets.selection import select_targets
from test.helpers import remove_images, SUCCESS_SUITES

pytestmark = [
    pytest.mark.unit,
]


class TestTag:
    @pytest.mark.parametrize(
        "ref,expected_registry,expected_repo,expected_suffix,expected_digest",
        [
            # Standard registry with digest
            (
                "ghcr.io/posit-dev/test/tmp@sha256:abc123",
                "ghcr.io",
                "posit-dev/test/tmp",
                None,
                "sha256:abc123",
            ),
            # Standard registry with tag
            (
                "ghcr.io/posit-dev/test:latest",
                "ghcr.io",
                "posit-dev/test",
                "latest",
                None,
            ),
            # Registry with port
            (
                "localhost:5000/repo/image:tag",
                "localhost:5000",
                "repo/image",
                "tag",
                None,
            ),
            # Docker Hub implicit registry
            (
                "library/ubuntu:24.04",
                "docker.io",
                "library/ubuntu",
                "24.04",
                None,
            ),
            # Simple image name (Docker Hub)
            (
                "ubuntu:24.04",
                "docker.io",
                "ubuntu",
                "24.04",
                None,
            ),
            # Azure Container Registry
            (
                "myregistry.azurecr.io/repo/image@sha256:def456",
                "myregistry.azurecr.io",
                "repo/image",
                None,
                "sha256:def456",
            ),
            # No tag or digest
            (
                "ghcr.io/posit-dev/image",
                "ghcr.io",
                "posit-dev/image",
                None,
                None,
            ),
        ],
    )
    def test_tag_from_string(self, ref, expected_registry, expected_repo, expected_suffix, expected_digest):
        """Test parsing various image reference formats."""
        tag = Tag.from_string(ref)
        assert tag.registry.base_url == expected_registry
        assert tag.repository == expected_repo
        assert tag.suffix == expected_suffix
        assert tag.digest == expected_digest


class TestImageTarget:
    def test_new_image_target(self, get_config_obj):
        """Test creating a new ImageTarget object."""
        basic_config_obj = get_config_obj("basic")
        image = basic_config_obj.model.get_image("test-image")
        version = image.get_version("1.0.0")
        variant = image.get_variant("Standard")
        os = version.os[0]

        target = ImageTarget.new_image_target(
            repository=basic_config_obj.model.repository,
            image_version=version,
            image_variant=variant,
            image_os=os,
        )

        assert target.context.base_path == basic_config_obj.model.path
        assert target.context.image_path == image.path
        assert target.context.version_path == version.path
        assert target.repository == basic_config_obj.model.repository
        assert target.image_version == version
        assert target.image_variant == variant
        assert target.image_os == os
        assert len(target.tag_patterns) == 12

    def test_str(self, get_config_obj, basic_standard_image_target):
        """Test the string representation of an ImageTarget."""
        basic_config_obj = get_config_obj("basic")
        image = basic_config_obj.model.get_image("test-image")
        version = image.get_version("1.0.0")
        variant = image.get_variant("Standard")
        os = version.os[0]

        expected_str = (
            f"ImageTarget(image='{image.name}', version='{version.name}', variant='{variant.name}', os='{os.name}')"
        )
        assert str(basic_standard_image_target) == expected_str

    def test_uid(self, get_config_obj, basic_standard_image_target):
        """Test the UID of an ImageTarget."""
        basic_config_obj = get_config_obj("basic")
        image = basic_config_obj.model.get_image("test-image")
        version = image.get_version("1.0.0")
        variant = image.get_variant("Standard")
        os = version.os[0]

        expected_uid = re.sub(r"[ .+/]", "-", f"{image.name}-{version.name}-{variant.name}-{os.name}").lower()
        assert basic_standard_image_target.uid == expected_uid

    def test_uid_encodes_release_channel(self, get_config_obj):
        """A dev-channel build and a release build of the same version get distinct UIDs.

        Regression test for posit-dev/images-shared#553: the UID omitted the release
        channel, so a daily/preview build of version X shared a UID with the release
        build of X and `bakery ci merge` pushed the dev image to the release registries.
        """
        config = get_config_obj("basic")
        image = config.model.get_image("test-image")
        version = image.get_version("1.0.0")
        variant = image.get_variant("Standard")
        os = version.os[0]

        release_target = ImageTarget.new_image_target(
            repository=config.model.repository,
            image_version=version,
            image_variant=variant,
            image_os=os,
        )

        dev_version = version.model_copy(deep=True)
        dev_version.parent = version.parent
        dev_version.metadata = {"release_channel": ReleaseChannelEnum.DAILY}
        dev_target = ImageTarget.new_image_target(
            repository=config.model.repository,
            image_version=dev_version,
            image_variant=variant,
            image_os=os,
        )

        assert release_target.uid != dev_target.uid
        # Release UIDs stay unsuffixed; only dev channels carry a channel suffix.
        assert release_target.uid == "test-image-1-0-0-standard-ubuntu-24-04"
        assert not release_target.uid.endswith("-release")
        assert dev_target.uid.endswith("-daily")

    def test_image_name(self, basic_standard_image_target):
        assert basic_standard_image_target.image_name == "test-image"

    def test_is_latest(self, basic_standard_image_target):
        """Test the is_latest property of an ImageTarget."""
        assert basic_standard_image_target.is_latest

        basic_standard_image_target.image_version.latest = False

        assert not basic_standard_image_target.is_latest

    def test_is_latest_patch_combination(self, basic_standard_image_target):
        """Test the is_latest_patch_combination property of an ImageTarget."""
        # Default is False — non-matrix image versions don't get the flag.
        assert not basic_standard_image_target.is_latest_patch_combination

        basic_standard_image_target.image_version.isLatestPatchCombination = True
        assert basic_standard_image_target.is_latest_patch_combination

    def test_is_primary_os(self, basic_standard_image_target):
        """Test the is_primary_os property of an ImageTarget."""
        assert basic_standard_image_target.is_primary_os

        # Change the primary OS and check again
        basic_standard_image_target.image_version.os[0].primary = False
        assert not basic_standard_image_target.is_primary_os

    def test_is_primary_os_no_os(self, basic_standard_image_target):
        """Test the is_primary_os property of an ImageTarget."""
        basic_standard_image_target.image_os = None
        assert basic_standard_image_target.is_primary_os

    def test_is_primary_variant(self, basic_standard_image_target):
        """Test the is_primary_variant property of an ImageTarget."""
        assert basic_standard_image_target.is_primary_variant

        # Change the primary variant and check again
        basic_standard_image_target.image_variant.primary = False
        assert not basic_standard_image_target.is_primary_variant

    def test_is_primary_variant_no_variant(self, basic_standard_image_target):
        """Test the is_primary_variant property of an ImageTarget."""
        basic_standard_image_target.image_variant = None
        assert basic_standard_image_target.is_primary_variant

    def test_containerfile(self, get_config_obj, basic_standard_image_target):
        """Test the containerfile property of an ImageTarget."""
        basic_config_obj = get_config_obj("basic")
        expected_path = (
            basic_standard_image_target.image_version.parent.path
            / basic_standard_image_target.image_version.path
            / f"Containerfile.{basic_standard_image_target.image_os.extension}."
            f"{basic_standard_image_target.image_variant.extension}"
        ).relative_to(basic_config_obj.model.path)
        assert basic_standard_image_target.containerfile == expected_path

    def test_containerfile_no_variant(self, get_config_obj, basic_standard_image_target):
        """Test the containerfile property of an ImageTarget without a variant."""
        basic_config_obj = get_config_obj("basic")
        basic_standard_image_target.image_variant = None
        expected_path = (
            basic_standard_image_target.image_version.parent.path
            / basic_standard_image_target.image_version.path
            / f"Containerfile.{basic_standard_image_target.image_os.extension}"
        ).relative_to(basic_config_obj.model.path)
        assert basic_standard_image_target.containerfile == expected_path

    def test_containerfile_no_os(self, get_config_obj, basic_standard_image_target):
        """Test the containerfile property of an ImageTarget without an OS."""
        basic_config_obj = get_config_obj("basic")
        basic_standard_image_target.image_os = None
        expected_path = (
            basic_standard_image_target.image_version.parent.path
            / basic_standard_image_target.image_version.path
            / f"Containerfile.{basic_standard_image_target.image_variant.extension}"
        ).relative_to(basic_config_obj.model.path)
        assert basic_standard_image_target.containerfile == expected_path

    def test_containerfile_no_variant_no_os(self, get_config_obj, basic_standard_image_target):
        """Test the containerfile property of an ImageTarget without an OS."""
        basic_config_obj = get_config_obj("basic")
        basic_standard_image_target.image_variant = None
        basic_standard_image_target.image_os = None
        expected_path = (
            basic_standard_image_target.image_version.parent.path
            / basic_standard_image_target.image_version.path
            / "Containerfile"
        ).relative_to(basic_config_obj.model.path)
        assert basic_standard_image_target.containerfile == expected_path

    def test_tag_template_values(self, basic_standard_image_target):
        """Test the tag_template_values property of an ImageTarget."""
        # Test standard behavior
        expected_values = {
            "Name": basic_standard_image_target.image_name,
            "Version": basic_standard_image_target.image_version.name,
            "Variant": basic_standard_image_target.image_variant.tagDisplayName,
            "OS": basic_standard_image_target.image_os.tagDisplayName,
            "Channel": "",
        }
        assert basic_standard_image_target.tag_template_values == expected_values

        # Check variant and OS are set to empty strings when none
        expected_values = {
            "Name": basic_standard_image_target.image_name,
            "Version": basic_standard_image_target.image_version.name,
            "Variant": "",
            "OS": "",
            "Channel": "",
        }
        basic_standard_image_target.image_variant = None
        basic_standard_image_target.image_os = None
        assert basic_standard_image_target.tag_template_values == expected_values

    def test_channel_tags(self, basic_standard_image_target):
        """Test that release_channel metadata produces channel-based floating tags."""
        from posit_bakery.config.image.posit_product.const import ReleaseChannelEnum

        target = basic_standard_image_target

        # No channel → no channel tags
        assert target.image_version.metadata.get("release_channel") is None
        channel_suffixes = [s for s in target.tag_suffixes if "daily" in s]
        assert channel_suffixes == []

        # Enum channel value
        target.image_version.metadata["release_channel"] = ReleaseChannelEnum.DAILY
        assert target.tag_template_values["Channel"] == "daily"
        channel_suffixes = sorted([s for s in target.tag_suffixes if "daily" in s])
        assert "daily" in channel_suffixes
        assert "daily-ubuntu-24.04" in channel_suffixes
        assert "daily-std" in channel_suffixes
        assert "daily-ubuntu-24.04-std" in channel_suffixes

        # Plain string channel value
        target.image_version.metadata["release_channel"] = "preview"
        assert target.tag_template_values["Channel"] == "preview"
        channel_suffixes = sorted([s for s in target.tag_suffixes if "preview" in s])
        assert "preview" in channel_suffixes

        # Clean up
        del target.image_version.metadata["release_channel"]

    def test_is_channel_latest_defaults_true(self, basic_standard_image_target):
        """Targets without channel_latest metadata report True (safe default)."""
        assert basic_standard_image_target.image_version.metadata.get("channel_latest") is None
        assert basic_standard_image_target.is_channel_latest is True

    def test_is_channel_latest_false_suppresses_channel_tags(self, basic_standard_image_target):
        """Floating channel tags are suppressed when channel_latest is False."""
        target = basic_standard_image_target
        target.image_version.metadata["release_channel"] = ReleaseChannelEnum.DAILY
        target.image_version.metadata["channel_latest"] = False

        assert target.is_channel_latest is False

        # Version-pinned tags still emit.
        assert any("1.0.0" in s for s in target.tag_suffixes)
        # Floating channel tags do not.
        assert not any("daily" in s for s in target.tag_suffixes)

        del target.image_version.metadata["release_channel"]
        del target.image_version.metadata["channel_latest"]

    def test_is_channel_latest_true_emits_channel_tags(self, basic_standard_image_target):
        """Floating channel tags emit when channel_latest is True."""
        target = basic_standard_image_target
        target.image_version.metadata["release_channel"] = ReleaseChannelEnum.DAILY
        target.image_version.metadata["channel_latest"] = True

        assert target.is_channel_latest is True
        assert any("daily" in s for s in target.tag_suffixes)

        del target.image_version.metadata["release_channel"]
        del target.image_version.metadata["channel_latest"]

    def test_collapsed_channels_float_every_channel_tag(self, basic_standard_image_target):
        """A build collapsed across channels (#632) floats each channel's tag once."""
        target = basic_standard_image_target
        # Canonical identity (UID) is the highest-precedence channel; both float.
        target.image_version.metadata["release_channel"] = "preview"
        target.image_version.metadata["release_channels"] = ["preview", "daily"]
        target.image_version.metadata["channel_latest"] = True

        assert [c.value for c in target.release_channels] == ["preview", "daily"]
        assert target.uid.endswith("-preview")

        suffixes = target.tag_suffixes
        assert "preview" in suffixes
        assert "daily" in suffixes
        assert "preview-ubuntu-24.04-std" in suffixes
        assert "daily-ubuntu-24.04-std" in suffixes
        # Version-pinned tags still emit exactly once.
        assert sum(1 for s in suffixes if s == "1.0.0") == 1

        del target.image_version.metadata["release_channel"]
        del target.image_version.metadata["release_channels"]
        del target.image_version.metadata["channel_latest"]

    def test_tag_patterns_deduplication(self, get_config_obj):
        """Test the deduplicate_tag_patterns method of an ImageTarget."""
        basic_config_obj = get_config_obj("basic")
        image = basic_config_obj.model.get_image("test-image")
        version = image.get_version("1.0.0")
        variant = image.get_variant("Standard")
        # Duplicate tag patterns by adding some default patterns that will also be present in Image
        variant.tagPatterns = default_tag_patterns()[:2]
        os = version.os[0]

        target = ImageTarget.new_image_target(
            repository=basic_config_obj.model.repository,
            image_version=version,
            image_variant=variant,
            image_os=os,
        )
        # Check that the tag patterns are deduplicated to 12, the default tag patterns length
        # (8 version-based + 4 channel-based)
        assert len(target.tag_patterns) == 12

    def test_extra_tag_patterns_appended_to_defaults(self, get_config_obj):
        """Image extraTagPatterns are rendered alongside the default tag patterns."""
        basic_config_obj = get_config_obj("basic")
        image = basic_config_obj.model.get_image("test-image")
        version = image.get_version("1.0.0")
        image.extraTagPatterns = [
            TagPattern(patterns=["{{ Version }}-extra-{{ OS }}"], only=[TagPatternFilter.PRIMARY_VARIANT])
        ]

        def target_for(variant_name):
            return ImageTarget.new_image_target(
                repository=basic_config_obj.model.repository,
                image_version=version,
                image_variant=image.get_variant(variant_name),
                image_os=version.os[0],
            )

        image.extraTagPatterns, extras = [], image.extraTagPatterns
        baseline = set(target_for("Standard").tag_suffixes)
        image.extraTagPatterns = extras

        primary = set(target_for("Standard").tag_suffixes)
        assert primary == baseline | {"1.0.0-extra-ubuntu-24.04"}
        assert "1.0.0-extra-ubuntu-24.04" not in target_for("Minimal").tag_suffixes

    def test_tag_patterns_layering(self, get_config_obj):
        """Extras append at every level; an override replaces everything inherited, like overrideRegistries."""
        basic_config_obj = get_config_obj("basic")
        image = basic_config_obj.model.get_image("test-image")
        version = image.get_version("1.0.0")
        variant = image.get_variant("Standard")
        image.tagPatterns = [TagPattern(patterns=["{{ Version }}-base"])]
        image.extraTagPatterns = [TagPattern(patterns=["{{ Version }}-image"])]
        version.extraTagPatterns = [TagPattern(patterns=["{{ Version }}-version"])]
        variant.tagPatterns = [TagPattern(patterns=["{{ Version }}-variant"])]
        variant.extraTagPatterns = [TagPattern(patterns=["{{ Version }}-variant-extra"])]

        def suffixes():
            target = ImageTarget.new_image_target(
                repository=basic_config_obj.model.repository,
                image_version=version,
                image_variant=variant,
                image_os=version.os[0],
            )
            return set(target.tag_suffixes)

        variant_suffixes = {"1.0.0-variant", "1.0.0-variant-extra"}
        assert suffixes() == {"1.0.0-base", "1.0.0-image", "1.0.0-version", *variant_suffixes}

        # Version override drops the image's tagPatterns and extraTagPatterns; variant extras still append.
        version.extraTagPatterns = []
        version.overrideTagPatterns = [TagPattern(patterns=["{{ Version }}-override"])]
        assert suffixes() == {"1.0.0-override", *variant_suffixes}

        # Variant override replaces everything, including the version override.
        variant.tagPatterns, variant.extraTagPatterns = [], []
        variant.overrideTagPatterns = [TagPattern(patterns=["{{ Version }}-variant-override"])]
        assert suffixes() == {"1.0.0-variant-override"}

        # An explicit empty variant override is unset: inherited tags plus variant extras remain.
        variant.overrideTagPatterns = []
        variant.extraTagPatterns = [TagPattern(patterns=["{{ Version }}-variant-extra"])]
        assert suffixes() == {"1.0.0-override", "1.0.0-variant-extra"}

    @pytest.mark.parametrize("field", ["extraTagPatterns", "tagPatterns"])
    def test_variant_override_tag_patterns_exclusive(self, field):
        """A variant cannot combine overrideTagPatterns with extraTagPatterns or the deprecated tagPatterns."""
        patterns = [{"patterns": ["{{ Version }}"]}]
        with pytest.raises(ValidationError, match="overrideTagPatterns"):
            ImageVariant(
                name="Standard",
                extension="std",
                tagDisplayName="std",
                overrideTagPatterns=patterns,
                **{field: patterns},
            )

    def test_tag_patterns_filtering(self, get_config_obj):
        """Test the filter_tag_patterns method of an ImageTarget."""
        basic_config_obj = get_config_obj("basic")
        # Test latest, primary variant, and primary OS
        image = basic_config_obj.model.get_image("test-image")
        version = image.get_version("1.0.0")
        variant = image.get_variant("Standard")
        os = version.os[0]

        target = ImageTarget.new_image_target(
            repository=basic_config_obj.model.repository,
            image_version=version,
            image_variant=variant,
            image_os=os,
        )
        # 8 version-based + 4 channel-based (channel patterns pass filtering
        # even when Channel is empty; they produce nothing during rendering)
        assert len(target.tag_patterns) == 12

        # Test primary variant and primary OS, but not latest
        version.latest = False

        target = ImageTarget.new_image_target(
            repository=basic_config_obj.model.repository,
            image_version=version,
            image_variant=variant,
            image_os=os,
        )
        assert len(target.tag_patterns) == 8
        assert not any(TagPatternFilter.LATEST in pattern.only for pattern in target.tag_patterns)

        # Test latest and primary OS, but not primary variant
        version.latest = True
        variant.primary = False

        target = ImageTarget.new_image_target(
            repository=basic_config_obj.model.repository,
            image_version=version,
            image_variant=variant,
            image_os=os,
        )
        assert len(target.tag_patterns) == 6
        assert not any(TagPatternFilter.PRIMARY_VARIANT in pattern.only for pattern in target.tag_patterns)

        # Test latest and primary variant, but not primary OS
        variant.primary = True
        os.primary = False

        target = ImageTarget.new_image_target(
            repository=basic_config_obj.model.repository,
            image_version=version,
            image_variant=variant,
            image_os=os,
        )
        assert len(target.tag_patterns) == 6
        assert not any(TagPatternFilter.PRIMARY_OS in pattern.only for pattern in target.tag_patterns)

    def test_tag_patterns_filters_latest_patch(self, get_config_obj):
        """LATEST_PATCH-filtered patterns are dropped unless the version is the latest patch."""
        from posit_bakery.config.tag import default_matrix_tag_patterns

        basic_config_obj = get_config_obj("basic")
        image = basic_config_obj.model.get_image("test-image")
        version = image.get_version("1.0.0")
        variant = image.get_variant("Standard")
        os = version.os[0]

        # Use matrix patterns so LATEST_PATCH-filtered entries are present.
        image.tagPatterns = default_matrix_tag_patterns()

        # When not a latest-patch row, the LATEST_PATCH patterns are filtered out.
        version.isLatestPatchCombination = False
        target = ImageTarget.new_image_target(
            repository=basic_config_obj.model.repository,
            image_version=version,
            image_variant=variant,
            image_os=os,
        )
        assert not any(TagPatternFilter.LATEST_PATCH in p.only for p in target.tag_patterns)

        # When marked as the latest patch row, LATEST_PATCH patterns are retained.
        version.isLatestPatchCombination = True
        target = ImageTarget.new_image_target(
            repository=basic_config_obj.model.repository,
            image_version=version,
            image_variant=variant,
            image_os=os,
        )
        assert any(TagPatternFilter.LATEST_PATCH in p.only for p in target.tag_patterns)

    @pytest.mark.parametrize(
        "target_name,expected_tag_suffixes",
        [
            (
                "basic_standard_image_target",
                [
                    "1.0.0-ubuntu-24.04-std",
                    "1.0.0-std",
                    "1.0.0-ubuntu-24.04",
                    "1.0.0",
                    "ubuntu-24.04-std",
                    "ubuntu-24.04",
                    "std",
                    "latest",
                ],
            ),
            (
                "basic_minimal_image_target",
                [
                    "1.0.0-ubuntu-24.04-min",
                    "1.0.0-min",
                    "ubuntu-24.04-min",
                    "min",
                ],
            ),
        ],
    )
    def test_tag_suffixes(self, request, target_name, expected_tag_suffixes):
        """Test the tag_suffixes property of an ImageTarget."""
        target = request.getfixturevalue(target_name)

        assert len(expected_tag_suffixes) == len(target.tag_suffixes)
        assert all(tag_suffix in target.tag_suffixes for tag_suffix in expected_tag_suffixes)

    def test_tag_aliases(self, basic_standard_image_target):
        """Aliases render under the same patterns and primary filters as their variant."""
        basic_standard_image_target.image_variant.tagAliases = ["default"]

        assert basic_standard_image_target.tag_suffixes == [
            "1.0.0",
            "1.0.0-default",
            "1.0.0-std",
            "1.0.0-ubuntu-24.04",
            "1.0.0-ubuntu-24.04-default",
            "1.0.0-ubuntu-24.04-std",
            "default",
            "latest",
            "std",
            "ubuntu-24.04",
            "ubuntu-24.04-default",
            "ubuntu-24.04-std",
        ]

        basic_standard_image_target.image_version.metadata["release_channel"] = ReleaseChannelEnum.DAILY
        assert {"daily-default", "daily-ubuntu-24.04-default"} <= set(basic_standard_image_target.tag_suffixes)

    @pytest.mark.parametrize(
        "target_name,expected_tag_suffixes",
        [
            (
                "basic_standard_image_target",
                [
                    "1.0.0-ubuntu-24.04-std",
                    "1.0.0-std",
                    "1.0.0-ubuntu-24.04",
                    "1.0.0",
                    "ubuntu-24.04-std",
                    "ubuntu-24.04",
                    "std",
                    "latest",
                ],
            ),
            (
                "basic_minimal_image_target",
                [
                    "1.0.0-ubuntu-24.04-min",
                    "1.0.0-min",
                    "ubuntu-24.04-min",
                    "min",
                ],
            ),
        ],
    )
    def test_tags(self, request, target_name, expected_tag_suffixes, get_config_obj):
        """Test the tag_suffixes property of an ImageTarget."""
        target = request.getfixturevalue(target_name)
        basic_config_obj = get_config_obj("basic")
        registry_urls = [u.base_url for u in basic_config_obj.model.registries]
        expected_tags = [
            f"{url}/{target.image_name}:{suffix}" for url in registry_urls for suffix in expected_tag_suffixes
        ]

        assert len(expected_tags) == len(target.tags)
        assert all(tag in target.tags.as_strings() for tag in expected_tags)

    @pytest.mark.parametrize(
        "is_matrix,dependencies,values,expected_args",
        [
            pytest.param(
                False,
                [],
                {},
                {},
                id="not-matrix-no-deps-no-values",
            ),
            pytest.param(
                True,
                [],
                {},
                {},
                id="matrix-no-deps-no-values",
            ),
            pytest.param(
                False,
                [
                    PythonDependencyVersions(dependency="python", versions=["3.13.7"]),
                    RDependencyVersions(dependency="R", versions=["4.3.3"]),
                ],
                {},
                {},
                id="no-matrix-deps-no-values",
            ),
            pytest.param(
                True,
                [
                    PythonDependencyVersions(dependency="python", versions=["3.13.7"]),
                    RDependencyVersions(dependency="R", versions=["4.3.3"]),
                ],
                {},
                {"PYTHON_VERSION": "3.13.7", "R_VERSION": "4.3.3"},
                id="matrix-deps-no-values",
            ),
            pytest.param(
                False,
                [],
                {"golang_version": "1.25.2"},
                {},
                id="no-matrix-no-deps-values",
            ),
            pytest.param(
                True,
                [],
                {"golang_version": "1.25.2"},
                {"GOLANG_VERSION": "1.25.2"},
                id="matrix-no-deps-values",
            ),
            pytest.param(
                False,
                [
                    PythonDependencyVersions(dependency="python", versions=["3.13.7"]),
                    RDependencyVersions(dependency="R", versions=["4.3.3"]),
                ],
                {"golang_version": "1.25.2"},
                {},
                id="no-matrix-deps-values",
            ),
            pytest.param(
                True,
                [
                    PythonDependencyVersions(dependency="python", versions=["3.13.7"]),
                    RDependencyVersions(dependency="R", versions=["4.3.3"]),
                ],
                {"golang_version": "1.25.2"},
                {"PYTHON_VERSION": "3.13.7", "R_VERSION": "4.3.3", "GOLANG_VERSION": "1.25.2"},
                id="matrix-deps-values",
            ),
            pytest.param(
                True,
                [
                    PythonDependencyVersions(dependency="python", versions=["3.13.7"], buildArgName="PY_VER"),
                    RDependencyVersions(dependency="R", versions=["4.3.3"]),
                ],
                {},
                {"PY_VER": "3.13.7", "R_VERSION": "4.3.3"},
                id="matrix-deps-build-arg-name-override",
            ),
        ],
    )
    def test_build_args_from_dependencies(self, get_config_obj, is_matrix, dependencies, values, expected_args):
        """Test that a version's dependencies and values resolve into build args."""
        basic_config_obj = get_config_obj("basic")
        image = basic_config_obj.model.get_image("test-image")
        version = image.get_version("1.0.0")
        version.isMatrixVersion = is_matrix
        version.dependencies = dependencies
        version.values = values
        variant = image.get_variant("Standard")
        os = version.os[0]

        target = ImageTarget.new_image_target(
            repository=basic_config_obj.model.repository,
            image_version=version,
            image_variant=variant,
            image_os=os,
        )

        assert target.build_args == expected_args

    @pytest.mark.parametrize(
        "target_name,expected_ref",
        [
            (
                "basic_standard_image_target",
                "docker.io/posit/test-image:1.0.0",
            ),
            (
                "basic_minimal_image_target",
                "docker.io/posit/test-image:1.0.0-min",
            ),
        ],
    )
    def test_ref(self, request, target_name, expected_ref):
        """Test ref returns first tag when no build metadata exists."""
        target = request.getfixturevalue(target_name)
        assert target.ref().endswith(expected_ref)

    def test_ref_from_metadata(self, basic_standard_image_target):
        """Test ref returns image_ref from metadata when platform matches."""
        mock_metadata = MagicMock(spec=BuildMetadata)
        mock_metadata.platform = f"linux/{SETTINGS.architecture}"
        mock_metadata.image_ref = "test-image@sha256:1234567890abcdef"
        basic_standard_image_target.build_metadata = [mock_metadata]
        assert basic_standard_image_target.ref() == "test-image@sha256:1234567890abcdef"

    def test_ref_without_tags_raises(self, basic_standard_image_target):
        """A target whose image has an explicitly empty tagPatterns has no tags; ref() raises a clear error."""
        image = basic_standard_image_target.image_version.parent
        original = image.tagPatterns
        image.tagPatterns = []
        try:
            assert len(basic_standard_image_target.tags) == 0
            with pytest.raises(BakeryError, match="has no tags"):
                basic_standard_image_target.ref()
        finally:
            image.tagPatterns = original

    def test_ref_from_metadata_platform_mismatch(self, basic_standard_image_target):
        """Test ref falls back to first tag when metadata exists but platform doesn't match."""
        mock_metadata = MagicMock(spec=BuildMetadata)
        mock_metadata.platform = "linux/arm64"  # Different from default
        mock_metadata.image_ref = "test-image@sha256:arm64digest"
        mock_metadata.created_at = datetime.datetime.now()
        basic_standard_image_target.build_metadata = [mock_metadata]
        # Should fall back to first tag since platform doesn't match
        assert basic_standard_image_target.ref().endswith("docker.io/posit/test-image:1.0.0")

    def test_ref_from_metadata_explicit_platform(self, basic_standard_image_target):
        """Test ref returns correct image_ref when explicit platform is specified."""
        mock_metadata_amd64 = MagicMock(spec=BuildMetadata)
        mock_metadata_amd64.platform = "linux/amd64"
        mock_metadata_amd64.image_ref = "test-image@sha256:amd64digest"
        mock_metadata_amd64.created_at = datetime.datetime.now()

        mock_metadata_arm64 = MagicMock(spec=BuildMetadata)
        mock_metadata_arm64.platform = "linux/arm64"
        mock_metadata_arm64.image_ref = "test-image@sha256:arm64digest"
        mock_metadata_arm64.created_at = datetime.datetime.now()

        basic_standard_image_target.build_metadata = [mock_metadata_amd64, mock_metadata_arm64]

        assert basic_standard_image_target.ref(platform="linux/amd64") == "test-image@sha256:amd64digest"
        assert basic_standard_image_target.ref(platform="linux/arm64") == "test-image@sha256:arm64digest"

    def test_ref_from_metadata_uses_most_recent(self, basic_standard_image_target):
        """Test ref returns image_ref from most recent metadata when multiple exist for same platform."""
        older_time = datetime.datetime(2024, 1, 1, 12, 0, 0)
        newer_time = datetime.datetime(2024, 1, 2, 12, 0, 0)

        mock_metadata_old = MagicMock(spec=BuildMetadata)
        mock_metadata_old.platform = f"linux/{SETTINGS.architecture}"
        mock_metadata_old.image_ref = "test-image@sha256:olddigest"
        mock_metadata_old.created_at = older_time

        mock_metadata_new = MagicMock(spec=BuildMetadata)
        mock_metadata_new.platform = f"linux/{SETTINGS.architecture}"
        mock_metadata_new.image_ref = "test-image@sha256:newdigest"
        mock_metadata_new.created_at = newer_time

        # Add in reverse order to verify sorting
        basic_standard_image_target.build_metadata = [mock_metadata_old, mock_metadata_new]

        assert basic_standard_image_target.ref() == "test-image@sha256:newdigest"

    def test_ref_digest_only(self, basic_standard_image_target):
        """Test ref returns the tag-free digest_ref when digest_only is requested."""
        mock_metadata = MagicMock(spec=BuildMetadata)
        mock_metadata.platform = f"linux/{SETTINGS.architecture}"
        mock_metadata.image_ref = "test-image:latest@sha256:1234567890abcdef"
        mock_metadata.digest_ref = "test-image@sha256:1234567890abcdef"
        mock_metadata.created_at = datetime.datetime.now()
        basic_standard_image_target.build_metadata = [mock_metadata]

        assert basic_standard_image_target.ref() == "test-image:latest@sha256:1234567890abcdef"
        assert basic_standard_image_target.ref(digest_only=True) == "test-image@sha256:1234567890abcdef"

    def test_ref_digest_only_explicit_platform(self, basic_standard_image_target):
        """Test digest-only ref honors an explicit platform, including a non-host one.

        Every other ref() test pins metadata to the host arch, so a caller that
        omitted `platform` while scanning another platform's artifact looked correct.
        One of these two assertions is always the cross-platform case.
        """
        metadata = {}
        for arch in ("amd64", "arm64"):
            mock_metadata = MagicMock(spec=BuildMetadata)
            mock_metadata.platform = f"linux/{arch}"
            mock_metadata.image_ref = f"test-image:latest@sha256:{arch}digest"
            mock_metadata.digest_ref = f"test-image@sha256:{arch}digest"
            mock_metadata.created_at = datetime.datetime.now()
            metadata[arch] = mock_metadata

        basic_standard_image_target.build_metadata = list(metadata.values())

        for arch in ("amd64", "arm64"):
            assert (
                basic_standard_image_target.ref(platform=f"linux/{arch}", digest_only=True)
                == f"test-image@sha256:{arch}digest"
            )

    def test_ref_digest_only_falls_back_to_tag(self, basic_standard_image_target):
        """Test ref falls back to the first tag when metadata cannot produce a digest-only ref."""
        mock_metadata = MagicMock(spec=BuildMetadata)
        mock_metadata.platform = f"linux/{SETTINGS.architecture}"
        mock_metadata.image_ref = "test-image:latest@sha256:1234567890abcdef"
        mock_metadata.digest_ref = None
        mock_metadata.created_at = datetime.datetime.now()
        basic_standard_image_target.build_metadata = [mock_metadata]

        assert basic_standard_image_target.ref(digest_only=True).endswith("docker.io/posit/test-image:1.0.0")

    def test_build_metadata_for_platform_returns_matching_metadata(self, basic_standard_image_target):
        """Test build_metadata_for_platform returns the metadata matching the requested platform."""
        mock_metadata_amd64 = MagicMock(spec=BuildMetadata)
        mock_metadata_amd64.platform = "linux/amd64"
        mock_metadata_amd64.created_at = datetime.datetime.now()

        mock_metadata_arm64 = MagicMock(spec=BuildMetadata)
        mock_metadata_arm64.platform = "linux/arm64"
        mock_metadata_arm64.created_at = datetime.datetime.now()

        basic_standard_image_target.build_metadata = [mock_metadata_amd64, mock_metadata_arm64]

        assert basic_standard_image_target.build_metadata_for_platform("linux/amd64") is mock_metadata_amd64
        assert basic_standard_image_target.build_metadata_for_platform("linux/arm64") is mock_metadata_arm64

    def test_build_metadata_for_platform_prefers_most_recent(self, basic_standard_image_target):
        """Test build_metadata_for_platform picks the newest metadata for the platform."""
        older_time = datetime.datetime(2024, 1, 1, 12, 0, 0)
        newer_time = datetime.datetime(2024, 1, 2, 12, 0, 0)

        mock_metadata_old = MagicMock(spec=BuildMetadata)
        mock_metadata_old.platform = "linux/amd64"
        mock_metadata_old.created_at = older_time

        mock_metadata_new = MagicMock(spec=BuildMetadata)
        mock_metadata_new.platform = "linux/amd64"
        mock_metadata_new.created_at = newer_time

        basic_standard_image_target.build_metadata = [mock_metadata_old, mock_metadata_new]

        assert basic_standard_image_target.build_metadata_for_platform("linux/amd64") is mock_metadata_new

    def test_build_metadata_for_platform_returns_none_when_no_match(self, basic_standard_image_target):
        """Test build_metadata_for_platform returns None when no metadata matches."""
        assert basic_standard_image_target.build_metadata_for_platform("linux/amd64") is None

    def test_labels(self, datetime_now_value, basic_standard_image_target):
        """Test the labels property of an ImageTarget."""
        expected_labels = {
            f"{OCI_LABEL_PREFIX}.created": datetime_now_value.isoformat(),
            f"{OCI_LABEL_PREFIX}.source": "https://github.com/posit-dev/images-shared",
            f"{OCI_LABEL_PREFIX}.title": "Test Image",
            f"{OCI_LABEL_PREFIX}.vendor": "Posit Software, PBC",
            f"{POSIT_LABEL_PREFIX}.maintainer": "Posit Docker Team <docker@posit.co>",
            f"{OCI_LABEL_PREFIX}.authors": "Author 1 <author1@posit.co>, Author 2 <author2@posit.co>",
            f"{POSIT_LABEL_PREFIX}.name": "Test Image",
            f"{POSIT_LABEL_PREFIX}.version": "1.0.0",
            f"{OCI_LABEL_PREFIX}.version": "1.0.0",
            f"{POSIT_LABEL_PREFIX}.variant": "Standard",
            f"{POSIT_LABEL_PREFIX}.os": "Ubuntu 24.04",
        }

        labels = basic_standard_image_target.labels

        for key, value in expected_labels.items():
            assert key in labels
            assert labels[key] == value

    def test_labels_tools_emitted_for_minimal_variant(self, basic_minimal_image_target):
        """Tool labels reflect resolved dependencies regardless of variant name."""
        basic_minimal_image_target.image_version.dependencies = [
            RDependencyVersions(dependency="R", versions=["4.4.3", "4.5.0"])
        ]
        labels = basic_minimal_image_target.labels
        assert labels[f"{POSIT_LABEL_PREFIX}.tools.R"] == "4.4.3, 4.5.0"

    def test_labels_tools_omitted_when_variant_disables_tool_labels(self, basic_minimal_image_target):
        """A variant with toolLabels: false emits no tool labels."""
        basic_minimal_image_target.image_version.dependencies = [
            RDependencyVersions(dependency="R", versions=["4.4.3"])
        ]
        basic_minimal_image_target.image_variant.toolLabels = False
        assert f"{POSIT_LABEL_PREFIX}.tools.R" not in basic_minimal_image_target.labels

    def test_temp_name(self, basic_standard_image_target):
        """Test the temp_name property of an ImageTarget."""
        assert basic_standard_image_target.temp_name is None
        basic_standard_image_target.settings = ImageTargetSettings(temp_registry="ghcr.io/posit-dev")
        assert basic_standard_image_target.temp_name == "ghcr.io/posit-dev/test-image/tmp"

    @pytest.mark.build
    def test_build_args(self, basic_standard_image_target):
        """Test the build property of an ImageTarget."""
        expected_build_args = {
            "context_path": basic_standard_image_target.context.base_path,
            "file": basic_standard_image_target.context.base_path / basic_standard_image_target.containerfile,
            "build_args": {},
            "tags": basic_standard_image_target.tags.as_strings(),
            "labels": basic_standard_image_target.labels,
            "load": True,
            "push": False,
            "pull": False,
            "output": {},
            "cache": True,
            "cache_from": None,
            "cache_to": None,
            "metadata_file": None,
            "platforms": ["linux/amd64"],
            "target": None,
            "secrets": [],
            "progress": "auto",
            "stream_logs": False,
        }

        with patch("python_on_whales.docker.build") as mock_build:
            basic_standard_image_target.build()

        mock_build.assert_called_once_with(**expected_build_args)

    @pytest.mark.build
    def test_build_args_with_build_args(self, basic_standard_image_target):
        """Test the build property of an ImageTarget when build args are applicable."""
        basic_standard_image_target.image_version.isMatrixVersion = True
        basic_standard_image_target.image_version.dependencies = [
            PythonDependencyVersions(dependency="python", versions=["3.13.7"]),
            RDependencyVersions(dependency="R", versions=["4.3.3"]),
        ]

        expected_build_args = {
            "context_path": basic_standard_image_target.context.base_path,
            "file": basic_standard_image_target.context.base_path / basic_standard_image_target.containerfile,
            "build_args": {"PYTHON_VERSION": "3.13.7", "R_VERSION": "4.3.3"},
            "tags": basic_standard_image_target.tags.as_strings(),
            "labels": basic_standard_image_target.labels,
            "load": True,
            "push": False,
            "pull": False,
            "output": {},
            "cache": True,
            "cache_from": None,
            "cache_to": None,
            "metadata_file": None,
            "platforms": ["linux/amd64"],
            "target": None,
            "secrets": [],
            "progress": "auto",
            "stream_logs": False,
        }

        with patch("python_on_whales.docker.build") as mock_build:
            basic_standard_image_target.build()

        mock_build.assert_called_once_with(**expected_build_args)

    @pytest.mark.build
    def test_build_args_cache_registry(self, basic_standard_image_target):
        """Test that cache-from is set but cache-to is omitted when not pushing."""
        basic_standard_image_target.settings = ImageTargetSettings(cache_registry="ghcr.io/posit-dev")
        cache_name = basic_standard_image_target.cache_name(platform="linux/amd64")
        expected_build_args = {
            "context_path": basic_standard_image_target.context.base_path,
            "file": basic_standard_image_target.context.base_path / basic_standard_image_target.containerfile,
            "build_args": {},
            "tags": basic_standard_image_target.tags.as_strings(),
            "labels": basic_standard_image_target.labels,
            "load": True,
            "push": False,
            "pull": False,
            "output": {},
            "cache": True,
            "cache_from": f"type=registry,ref={cache_name}",
            "cache_to": None,
            "metadata_file": None,
            "platforms": ["linux/amd64"],
            "target": None,
            "secrets": [],
            "progress": "auto",
            "stream_logs": False,
        }

        with patch("python_on_whales.docker.build") as mock_build:
            basic_standard_image_target.build()

        mock_build.assert_called_once_with(**expected_build_args)

    @pytest.mark.build
    def test_build_args_cache_registry_push(self, basic_standard_image_target):
        """Test that cache-to is set when pushing with a cache registry."""
        basic_standard_image_target.settings = ImageTargetSettings(cache_registry="ghcr.io/posit-dev")
        cache_name = basic_standard_image_target.cache_name(platform="linux/amd64")
        expected_build_args = {
            "context_path": basic_standard_image_target.context.base_path,
            "file": basic_standard_image_target.context.base_path / basic_standard_image_target.containerfile,
            "build_args": {},
            "tags": basic_standard_image_target.tags.as_strings(),
            "labels": basic_standard_image_target.labels,
            "load": True,
            "push": True,
            "pull": False,
            "output": {},
            "cache": True,
            "cache_from": f"type=registry,ref={cache_name}",
            "cache_to": f"type=registry,ref={cache_name},mode=max,compression=zstd,oci-mediatypes=true",
            "metadata_file": None,
            "platforms": ["linux/amd64"],
            "target": None,
            "secrets": [],
            "progress": "auto",
            "stream_logs": False,
        }

        with patch("python_on_whales.docker.build") as mock_build:
            basic_standard_image_target.build(push=True)

        mock_build.assert_called_once_with(**expected_build_args)

    @pytest.mark.build
    def test_build_args_temp_registry(self, basic_standard_image_target):
        """Test the build property of an ImageTarget."""
        basic_standard_image_target.settings = ImageTargetSettings(temp_registry="ghcr.io/posit-dev")
        expected_build_args = {
            "context_path": basic_standard_image_target.context.base_path,
            "file": basic_standard_image_target.context.base_path / basic_standard_image_target.containerfile,
            "build_args": {},
            "tags": [basic_standard_image_target.temp_name],
            "labels": basic_standard_image_target.labels,
            "load": True,
            "push": False,
            "pull": False,
            "output": {"type": "image", "push-by-digest": True, "name-canonical": True, "push": True},
            "cache": True,
            "cache_from": None,
            "cache_to": None,
            "metadata_file": None,
            "platforms": ["linux/amd64"],
            "target": None,
            "secrets": [],
            "progress": "auto",
            "stream_logs": False,
        }

        with patch("python_on_whales.docker.build") as mock_build:
            basic_standard_image_target.build(push=True)

        mock_build.assert_called_once_with(**expected_build_args)

    @pytest.mark.build
    def test_build_args_with_target(self, basic_standard_image_target):
        """Test the build property of an ImageTarget when a target stage is specified."""
        basic_standard_image_target.image_version.buildTarget = "my-stage"

        expected_build_args = {
            "context_path": basic_standard_image_target.context.base_path,
            "file": basic_standard_image_target.context.base_path / basic_standard_image_target.containerfile,
            "build_args": {},
            "tags": basic_standard_image_target.tags.as_strings(),
            "labels": basic_standard_image_target.labels,
            "load": True,
            "push": False,
            "pull": False,
            "output": {},
            "cache": True,
            "cache_from": None,
            "cache_to": None,
            "metadata_file": None,
            "platforms": ["linux/amd64"],
            "target": "my-stage",
            "secrets": [],
            "progress": "auto",
            "stream_logs": False,
        }

        with patch("python_on_whales.docker.build") as mock_build:
            basic_standard_image_target.build()

        mock_build.assert_called_once_with(**expected_build_args)

    @pytest.mark.build
    def test_build_args_with_target_from_image(self, basic_standard_image_target):
        """Test that build_target falls back to the parent Image's buildTarget."""
        basic_standard_image_target.image_version.parent.buildTarget = "image-stage"

        expected_build_args = {
            "context_path": basic_standard_image_target.context.base_path,
            "file": basic_standard_image_target.context.base_path / basic_standard_image_target.containerfile,
            "build_args": {},
            "tags": basic_standard_image_target.tags.as_strings(),
            "labels": basic_standard_image_target.labels,
            "load": True,
            "push": False,
            "pull": False,
            "output": {},
            "cache": True,
            "cache_from": None,
            "cache_to": None,
            "metadata_file": None,
            "platforms": ["linux/amd64"],
            "target": "image-stage",
            "secrets": [],
            "progress": "auto",
            "stream_logs": False,
        }

        with patch("python_on_whales.docker.build") as mock_build:
            basic_standard_image_target.build()

        mock_build.assert_called_once_with(**expected_build_args)

    @pytest.mark.build
    def test_build_args_with_target_version_overrides_image(self, basic_standard_image_target):
        """Test that version-level buildTarget takes precedence over image-level."""
        basic_standard_image_target.image_version.parent.buildTarget = "image-stage"
        basic_standard_image_target.image_version.buildTarget = "version-stage"

        expected_build_args = {
            "context_path": basic_standard_image_target.context.base_path,
            "file": basic_standard_image_target.context.base_path / basic_standard_image_target.containerfile,
            "build_args": {},
            "tags": basic_standard_image_target.tags.as_strings(),
            "labels": basic_standard_image_target.labels,
            "load": True,
            "push": False,
            "pull": False,
            "output": {},
            "cache": True,
            "cache_from": None,
            "cache_to": None,
            "metadata_file": None,
            "platforms": ["linux/amd64"],
            "target": "version-stage",
            "secrets": [],
            "progress": "auto",
            "stream_logs": False,
        }

        with patch("python_on_whales.docker.build") as mock_build:
            basic_standard_image_target.build()

        mock_build.assert_called_once_with(**expected_build_args)

    def test_resolved_build_secrets_returns_secrets_with_set_env(self, basic_standard_image_target, monkeypatch):
        """resolved_build_secrets returns BuildSecret objects whose envVar is set."""
        from posit_bakery.config.image.build_secret import BuildSecret

        secret = BuildSecret(id="github_token", envVar="GITHUB_TOKEN")
        basic_standard_image_target.image_version.parent.buildSecrets = [secret]
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")

        assert basic_standard_image_target.resolved_build_secrets == [secret]

    def test_resolved_build_secrets_skips_unset_env_with_warning(
        self, basic_standard_image_target, monkeypatch, caplog
    ):
        """Secrets whose envVar is unset are skipped and a warning is logged."""
        from posit_bakery.config.image.build_secret import BuildSecret

        set_secret = BuildSecret(id="set_secret", envVar="SET_TOKEN")
        unset_secret = BuildSecret(id="unset_secret", envVar="UNSET_TOKEN")
        basic_standard_image_target.image_version.parent.buildSecrets = [set_secret, unset_secret]
        monkeypatch.setenv("SET_TOKEN", "value")
        monkeypatch.delenv("UNSET_TOKEN", raising=False)

        with caplog.at_level("WARNING"):
            result = basic_standard_image_target.resolved_build_secrets

        assert result == [set_secret]
        assert "unset_secret" in caplog.text
        assert "UNSET_TOKEN" in caplog.text

    def test_resolved_build_secrets_empty_when_none_configured(self, basic_standard_image_target):
        """resolved_build_secrets returns an empty list when no secrets are configured."""
        assert basic_standard_image_target.image_version.parent.buildSecrets == []
        assert basic_standard_image_target.resolved_build_secrets == []

    @pytest.mark.build
    def test_build_args_with_secrets(self, basic_standard_image_target, monkeypatch):
        """Test that build secrets are passed to docker.build via the `secrets` kwarg."""
        from posit_bakery.config.image.build_secret import BuildSecret

        basic_standard_image_target.image_version.parent.buildSecrets = [
            BuildSecret(id="github_token", envVar="GITHUB_TOKEN"),
        ]
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")

        expected_build_args = {
            "context_path": basic_standard_image_target.context.base_path,
            "file": basic_standard_image_target.context.base_path / basic_standard_image_target.containerfile,
            "build_args": {},
            "tags": basic_standard_image_target.tags.as_strings(),
            "labels": basic_standard_image_target.labels,
            "load": True,
            "push": False,
            "pull": False,
            "output": {},
            "cache": True,
            "cache_from": None,
            "cache_to": None,
            "metadata_file": None,
            "platforms": ["linux/amd64"],
            "target": None,
            "secrets": ["id=github_token,env=GITHUB_TOKEN"],
            "progress": "auto",
            "stream_logs": False,
        }

        with patch("python_on_whales.docker.build") as mock_build:
            basic_standard_image_target.build()

        mock_build.assert_called_once_with(**expected_build_args)

    @pytest.mark.build
    def test_build_streams_lines_to_log_callback(self, basic_standard_image_target):
        """When log_callback is set, docker.build streams lines into it and build() returns None."""
        lines_yielded = ["Step 1/3 : FROM ubuntu", "Step 2/3 : RUN true", 'Step 3/3 : CMD ["bash"]']
        received = []

        with patch("python_on_whales.docker.build") as mock_build:
            mock_build.return_value = iter(lines_yielded)
            result = basic_standard_image_target.build(log_callback=received.append)

        assert received == lines_yielded
        assert result is None
        assert mock_build.call_args.kwargs["stream_logs"] is True
        assert mock_build.call_args.kwargs["progress"] == "plain"

    @pytest.mark.build
    def test_build_wraps_docker_exception_raised_during_streaming(self, basic_standard_image_target):
        """DockerException raised while iterating streamed lines must still be wrapped.

        python_on_whales.docker.build(stream_logs=True) returns lazily: the actual subprocess
        failure surfaces while iterating its result, not from the initial call -- the wrapping
        try/except must cover that iteration too, not just the call.
        """

        def fake_stream():
            yield "Step 1/2 : FROM ubuntu"
            raise python_on_whales.exceptions.DockerException(
                ["docker", "buildx", "build"], 1, stdout=b"", stderr=b"boom"
            )

        with patch("python_on_whales.docker.build") as mock_build:
            mock_build.return_value = fake_stream()
            with pytest.raises(BakeryToolRuntimeError) as exc_info:
                basic_standard_image_target.build(log_callback=lambda line: None)

        assert exc_info.value.cmd == ["docker", "buildx", "build"]
        assert exc_info.value.exit_code == 1

    @pytest.mark.build
    def test_build_file_path_is_absolute_regardless_of_cwd(self, basic_standard_image_target, monkeypatch, tmp_path):
        """build() must not depend on the process cwd (prerequisite for concurrent builds)."""
        monkeypatch.chdir(tmp_path)

        with patch("python_on_whales.docker.build") as mock_build:
            basic_standard_image_target.build()

        called_file = mock_build.call_args.kwargs["file"]
        assert called_file.is_absolute()
        assert called_file == basic_standard_image_target.context.base_path / basic_standard_image_target.containerfile

    @pytest.mark.build
    @pytest.mark.image_build
    @pytest.mark.parametrize("suite", SUCCESS_SUITES)
    def test_build(self, suite, get_tmpconfig):
        """Test the build property of an ImageTarget."""
        config_obj = get_tmpconfig(suite)
        for target in select_targets(config_obj, config_obj.settings):
            target.build()
            for tag in target.tags.as_strings():
                assert python_on_whales.docker.image.exists(tag)
                for key, value in target.labels.items():
                    meta = python_on_whales.docker.image.inspect(tag)
                    assert key in meta.config.labels
                    assert value == meta.config.labels[key]

            remove_images(target)

    @pytest.mark.build
    @pytest.mark.image_build
    @pytest.mark.parametrize("suite", SUCCESS_SUITES)
    def test_build_metadata_file(self, suite, get_tmpconfig):
        """Test the build property of an ImageTarget."""
        config_obj = get_tmpconfig(suite)
        for target in select_targets(config_obj, config_obj.settings):
            target.build(metadata_file=True)
            for tag in target.tags.as_strings():
                assert python_on_whales.docker.image.exists(tag)
                for key, value in target.labels.items():
                    meta = python_on_whales.docker.image.inspect(tag)
                    assert key in meta.config.labels
                    assert value == meta.config.labels[key]

            metadata_file = SETTINGS.temporary_storage / f"{target.uid}.json"
            assert metadata_file.is_file()
            with open(metadata_file) as f:
                data = f.read()
            metadata = BuildMetadata.model_validate_json(data)
            metadata.image_tags.sort()
            assert metadata.image_tags == target.tags.as_strings()

            remove_images(target)

    def test_get_merge_sources_multiple_platforms(self, basic_standard_image_target):
        """Test get_merge_sources returns most recent source for each platform."""
        basic_standard_image_target.build_metadata = [
            MagicMock(spec=BuildMetadata),
            MagicMock(spec=BuildMetadata),
        ]
        basic_standard_image_target.build_metadata[0].created_at = datetime.datetime.now()
        basic_standard_image_target.build_metadata[1].created_at = datetime.datetime.now()
        basic_standard_image_target.build_metadata[0].platform = "linux/amd64"
        basic_standard_image_target.build_metadata[1].platform = "linux/arm64"
        basic_standard_image_target.build_metadata[0].image_ref = "image1@sha256:amd64digest"
        basic_standard_image_target.build_metadata[0].digest_ref = "image1@sha256:amd64digest"
        basic_standard_image_target.build_metadata[1].image_ref = "image2@sha256:arm64digest"
        basic_standard_image_target.build_metadata[1].digest_ref = "image2@sha256:arm64digest"

        sources = basic_standard_image_target.get_merge_sources()

        assert len(sources) == 2
        assert "image1@sha256:amd64digest" in sources
        assert "image2@sha256:arm64digest" in sources

    def test_get_merge_sources_duplicate_platforms_uses_most_recent(self, basic_standard_image_target):
        """Test get_merge_sources returns only most recent source when platform appears multiple times."""
        older_time = datetime.datetime(2024, 1, 1, 12, 0, 0)
        newer_time = datetime.datetime(2024, 1, 2, 12, 0, 0)

        basic_standard_image_target.build_metadata = [
            MagicMock(spec=BuildMetadata),
            MagicMock(spec=BuildMetadata),
            MagicMock(spec=BuildMetadata),
        ]
        # Older amd64 build
        basic_standard_image_target.build_metadata[0].created_at = older_time
        basic_standard_image_target.build_metadata[0].platform = "linux/amd64"
        basic_standard_image_target.build_metadata[0].image_ref = "old-amd64@sha256:old"
        basic_standard_image_target.build_metadata[0].digest_ref = "old-amd64@sha256:old"
        # Newer amd64 build
        basic_standard_image_target.build_metadata[1].created_at = newer_time
        basic_standard_image_target.build_metadata[1].platform = "linux/amd64"
        basic_standard_image_target.build_metadata[1].image_ref = "new-amd64@sha256:new"
        basic_standard_image_target.build_metadata[1].digest_ref = "new-amd64@sha256:new"
        # arm64 build
        basic_standard_image_target.build_metadata[2].created_at = older_time
        basic_standard_image_target.build_metadata[2].platform = "linux/arm64"
        basic_standard_image_target.build_metadata[2].image_ref = "arm64@sha256:arm"
        basic_standard_image_target.build_metadata[2].digest_ref = "arm64@sha256:arm"

        sources = basic_standard_image_target.get_merge_sources()

        assert len(sources) == 2
        assert "new-amd64@sha256:new" in sources
        assert "old-amd64@sha256:old" not in sources
        assert "arm64@sha256:arm" in sources

    def test_get_merge_sources_empty_metadata_no_sources(self, basic_standard_image_target):
        """Test get_merge_source with empty metadata returns no sources."""
        basic_standard_image_target.build_metadata = []

        assert len(basic_standard_image_target.get_merge_sources()) == 0

    def test_get_merge_sources_single_platform(self, basic_standard_image_target):
        """Test get_merge_sources works with single platform."""
        basic_standard_image_target.build_metadata = [
            MagicMock(spec=BuildMetadata),
        ]
        basic_standard_image_target.build_metadata[0].created_at = datetime.datetime.now()
        basic_standard_image_target.build_metadata[0].platform = "linux/amd64"
        basic_standard_image_target.build_metadata[0].image_ref = "image@sha256:digest"
        basic_standard_image_target.build_metadata[0].digest_ref = "image@sha256:digest"

        sources = basic_standard_image_target.get_merge_sources()

        assert sources == ["image@sha256:digest"]

    def test_get_merge_sources_normalizes_inconsistent_tags(self, basic_standard_image_target):
        """Push-by-digest metadata may report the same repository with or without :latest."""
        basic_standard_image_target.build_metadata = [MagicMock(spec=BuildMetadata), MagicMock(spec=BuildMetadata)]
        for metadata, platform, image_ref, digest_ref in (
            (
                basic_standard_image_target.build_metadata[0],
                "linux/amd64",
                "ghcr.io/posit-dev/test/tmp@sha256:amd64",
                "ghcr.io/posit-dev/test/tmp@sha256:amd64",
            ),
            (
                basic_standard_image_target.build_metadata[1],
                "linux/arm64",
                "ghcr.io/posit-dev/test/tmp:latest@sha256:arm64",
                "ghcr.io/posit-dev/test/tmp@sha256:arm64",
            ),
        ):
            metadata.created_at = datetime.datetime.now()
            metadata.platform = platform
            metadata.image_ref = image_ref
            metadata.digest_ref = digest_ref

        assert set(basic_standard_image_target.get_merge_sources()) == {
            "ghcr.io/posit-dev/test/tmp@sha256:amd64",
            "ghcr.io/posit-dev/test/tmp@sha256:arm64",
        }


class TestGetToolOption:
    """Tests for ImageTarget.get_tool_option — see posit-dev/images-shared#756."""

    def test_delegates_to_variant_when_present(self, basic_standard_image_target):
        """When a variant is set, resolution delegates to ImageVariant.get_tool_option (which
        already merges with the parent Image's options)."""
        assert basic_standard_image_target.image_variant is not None
        expected = basic_standard_image_target.image_variant.get_tool_option("goss")
        assert basic_standard_image_target.get_tool_option("goss") == expected

    def test_falls_back_to_parent_image_when_variant_less(self, get_config_obj):
        """When no variant is set, image-level Image.options must not be silently ignored."""
        config_obj = get_config_obj("variant-less-options")
        image = config_obj.model.get_image("no-variant-image")
        version = image.get_version("1.0.0")
        os = version.os[0]

        target = ImageTarget.new_image_target(
            repository=config_obj.model.repository,
            image_version=version,
            image_variant=None,
            image_os=os,
        )

        goss_options = target.get_tool_option("goss")
        assert goss_options is not None
        assert goss_options.command == "entrypoint-jupyter-server"
        assert goss_options.wait == 20

        hadolint_options = target.get_tool_option("hadolint")
        assert hadolint_options is not None
        assert hadolint_options.failureThreshold == "warning"

        wizcli_options = target.get_tool_option("wizcli")
        assert wizcli_options is not None
        assert wizcli_options.projects == ["test-project"]

    def test_returns_none_when_no_options_configured(self, get_config_obj):
        """A variant-less image with no matching tool option returns None, not a default."""
        config_obj = get_config_obj("barebones")
        image = config_obj.model.get_image("scratch")
        version = image.get_version("1.0.0")
        os = version.os[0]

        target = ImageTarget.new_image_target(
            repository=config_obj.model.repository,
            image_version=version,
            image_variant=None,
            image_os=os,
        )

        assert target.get_tool_option("goss") is None


class TestPushSortKey:
    """Tests for ImageTarget.push_sort_key — see ordered-push design spec."""

    @staticmethod
    def _make(
        *,
        image_name="connect",
        is_latest=False,
        version_name="2026.03.0",
        is_primary_os=True,
        is_primary_variant=True,
        variant_name="Standard",
        os_name="Ubuntu 24.04",
        is_matrix=False,
    ):
        """Build a MagicMock(spec=ImageTarget) with the inputs push_sort_key reads."""
        target = MagicMock(spec=ImageTarget)
        target.image_name = image_name
        target.is_latest = is_latest
        target.is_primary_os = is_primary_os
        target.is_primary_variant = is_primary_variant

        image_version = MagicMock()
        image_version.name = version_name
        image_version.parsed_version = None if is_matrix else ParsedVersion.parse(version_name)
        target.image_version = image_version

        variant = MagicMock()
        variant.name = variant_name
        target.image_variant = variant

        os_obj = MagicMock()
        os_obj.name = os_name
        target.image_os = os_obj

        # Bind the real property — push_sort_key reads only these attributes,
        # so we can borrow ImageTarget's actual implementation.
        target.push_sort_key = ImageTarget.push_sort_key.fget(target)
        return target

    def test_latest_sorts_last(self):
        """Within one image+version, the is_latest=True target sorts after is_latest=False."""
        non_latest = self._make(is_latest=False, version_name="2026.04.0")
        latest = self._make(is_latest=True, version_name="2026.04.0")
        assert sorted([latest, non_latest], key=lambda t: t.push_sort_key) == [non_latest, latest]

    def test_within_version_primary_sorts_last(self):
        """Within one version, primary_score 0 < 1 < 2 — most-primary pushed last."""
        non_primary = self._make(
            is_primary_os=False, is_primary_variant=False, os_name="Ubuntu 26.04", variant_name="Minimal"
        )
        partial_primary = self._make(
            is_primary_os=True, is_primary_variant=False, os_name="Ubuntu 24.04", variant_name="Minimal"
        )
        full_primary = self._make(
            is_primary_os=True, is_primary_variant=True, os_name="Ubuntu 24.04", variant_name="Standard"
        )
        ordered = sorted(
            [full_primary, non_primary, partial_primary],
            key=lambda t: t.push_sort_key,
        )
        assert ordered == [non_primary, partial_primary, full_primary]

    def test_older_version_sorts_first(self):
        """Two non-latest stable targets — older (2026.03.0) sorts before newer (2026.04.0)."""
        old = self._make(version_name="2026.03.0")
        new = self._make(version_name="2026.04.0")
        assert sorted([new, old], key=lambda t: t.push_sort_key) == [old, new]

    def test_dev_prerelease_orders_correctly(self):
        """Locks in ParsedVersion semver §11: daily < dev < release at same release tuple."""
        daily = self._make(version_name="2026.04.0-daily+92")
        dev = self._make(version_name="2026.04.0-dev+485-gdb8245deea")
        release = self._make(version_name="2026.04.0")
        assert sorted([release, dev, daily], key=lambda t: t.push_sort_key) == [daily, dev, release]

    def test_matrix_non_latest_rows_use_name_tiebreaker(self):
        """Non-latest matrix rows collapse to MIN on version key; deterministic via version.name lex."""
        a = self._make(is_matrix=True, version_name="R4.3-python3.11")
        b = self._make(is_matrix=True, version_name="R4.3-python3.12")
        c = self._make(is_matrix=True, version_name="R4.4-python3.11")
        ordered = sorted([c, a, b], key=lambda t: t.push_sort_key)
        assert [t.image_version.name for t in ordered] == [
            "R4.3-python3.11",
            "R4.3-python3.12",
            "R4.4-python3.11",
        ]

    def test_matrix_latest_row_sorts_last(self):
        """The is_latest=True matrix row sorts after all non-latest matrix rows."""
        non_latest = self._make(is_matrix=True, version_name="R4.3-python3.11", is_latest=False)
        latest = self._make(is_matrix=True, version_name="R4.4-python3.12", is_latest=True)
        assert sorted([latest, non_latest], key=lambda t: t.push_sort_key) == [non_latest, latest]

    def test_multi_image_grouped(self):
        """Two image_names in one list — output fully grouped, no interleaving."""
        connect_old = self._make(image_name="connect", version_name="2026.03.0")
        connect_new = self._make(image_name="connect", version_name="2026.04.0", is_latest=True)
        content_a = self._make(image_name="connect-content", is_matrix=True, version_name="R4.3-python3.11")
        content_b = self._make(
            image_name="connect-content", is_matrix=True, version_name="R4.4-python3.12", is_latest=True
        )
        ordered = sorted(
            [content_b, connect_old, content_a, connect_new],
            key=lambda t: t.push_sort_key,
        )
        names = [t.image_name for t in ordered]
        assert names == ["connect", "connect", "connect-content", "connect-content"]
