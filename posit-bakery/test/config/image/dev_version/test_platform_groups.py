"""Per-platform Workbench/Session Init dev resolution: version groups, lookup files, tags, platform narrowing."""

from unittest.mock import MagicMock, patch

import pytest

from posit_bakery.config import BakeryConfigDocument, BaseRegistry, Image
from posit_bakery.config.image.build_os import TargetPlatform
from posit_bakery.config.image.dev_version import ImageDevelopmentVersionFromProductChannel
from posit_bakery.config.image.posit_product.errors import VersionSubstitutionError
from posit_bakery.config.image.posit_product.main import ReleaseChannelResult

AMD, ARM = TargetPlatform.LINUX_AMD64, TargetPlatform.LINUX_ARM64
U = "https://dl.example.com/{}/{}"


def fake_get(artifacts):
    """artifacts: {(os major, platform): (version, url)}; a missing key mimics an index without the platform."""

    def get(product, channel, build_os, version_override=None, release_branch="latest", platform=AMD):
        key = (build_os.majorVersion, platform)
        if key not in artifacts:
            raise ValueError(f"No artifact for {key}")
        version, url = artifacts[key]
        return ReleaseChannelResult(version=version, download_url=url)

    return get


def make_dev(tmp_path, oses, product="workbench"):
    parent = MagicMock(spec=BakeryConfigDocument)
    parent.path = tmp_path
    parent.registries = [BaseRegistry(host="docker.io", namespace="posit")]
    image = Image(name="wb", versions=[{"name": "1.0.0"}], parent=parent)
    dev = ImageDevelopmentVersionFromProductChannel(
        sourceType="channel", product=product, channel="daily", os=oses, parent=image
    )
    return image, dev


def resolve(dev, artifacts):
    with patch("posit_bakery.config.image.dev_version.channel.get_product_artifact_by_channel", fake_get(artifacts)):
        return dev.as_image_versions()


OS24 = {"name": "Ubuntu 24.04", "primary": True, "platforms": ["linux/amd64", "linux/arm64"]}
OS9 = {"name": "RHEL 9", "platforms": ["linux/amd64", "linux/arm64"]}


def test_same_version_different_urls_is_one_target(tmp_path):
    _, dev = make_dev(tmp_path, [OS24])
    (v,) = resolve(
        dev,
        {
            ("24", AMD): ("2026.12.0+298.pro10", U.format("a", "amd64")),
            ("24", ARM): ("2026.12.0+298.pro10", U.format("a", "arm64")),
        },
    )
    assert v.os[0].platforms == [AMD, ARM]
    assert v.os[0].artifactURLs == {"amd64": U.format("a", "amd64"), "arm64": U.format("a", "arm64")}
    assert not v.os[0].channelTagConflict


def test_split_versions_make_separate_versions_and_withhold_moving_tag(tmp_path):
    _, dev = make_dev(tmp_path, [OS9])
    vs = resolve(
        dev,
        {
            ("9", AMD): ("2026.12.0+298.pro10", U.format("x", "x")),
            ("9", ARM): ("2026.12.0+298.pro9", U.format("y", "y")),
        },
    )
    assert [v.name for v in vs] == ["2026.12.0+298.pro10", "2026.12.0+298.pro9"]
    assert [v.os[0].platforms for v in vs] == [[AMD], [ARM]]
    assert all(v.os[0].channelTagConflict for v in vs)
    assert vs[0].subpath != vs[1].subpath


def test_unavailable_platform_is_dropped_not_substituted(tmp_path):
    _, dev = make_dev(tmp_path, [OS24])
    (v,) = resolve(dev, {("24", AMD): ("2026.12.0+298.pro10", U.format("a", "amd64"))})
    assert v.os[0].artifactURLs == {"amd64": U.format("a", "amd64")}


def test_pin_error_propagates(tmp_path):
    _, dev = make_dev(tmp_path, [OS24])
    with patch(
        "posit_bakery.config.image.dev_version.channel.get_product_artifact_by_channel",
        side_effect=VersionSubstitutionError("bad pin"),
    ):
        with pytest.raises(VersionSubstitutionError):
            dev.as_image_versions()


def test_variantless_render_writes_lookup_and_exposes_path(tmp_path):
    image, dev = make_dev(tmp_path, [OS24], product="workbench-session")
    image.template_path.mkdir(parents=True)
    (image.template_path / "Containerfile.ubuntu2404.jinja2").write_text("{{ Image.ArtifactURLsFile }}\n")
    (v,) = resolve(
        dev,
        {
            ("24", AMD): ("2026.12.0+298.pro10", U.format("m", "x86_64")),
            ("24", ARM): ("2026.12.0+298.pro10", U.format("m", "arm64")),
        },
    )
    v.parent = image
    v.render_files(variants=[])
    lookup = v.path / "artifact-urls.ubuntu2404.tsv"
    assert lookup.read_text() == f"amd64\t{U.format('m', 'x86_64')}\narm64\t{U.format('m', 'arm64')}\n"
    rendered = (v.path / "Containerfile.ubuntu2404").read_text().strip()
    assert rendered == str(lookup.relative_to(tmp_path))


def test_collapse_only_when_inputs_agree(tmp_path):
    image, dev = make_dev(tmp_path, [OS24])
    same = {("24", AMD): ("2026.12.0+1.pro1", U.format("a", "amd64"))}
    image.devVersions = [dev, dev.model_copy(update={"channel": "preview"})]
    with patch("posit_bakery.config.image.dev_version.channel.get_product_artifact_by_channel", fake_get(same)):
        image.load_dev_versions()
    assert len([v for v in image.versions if v.isDevelopmentVersion]) == 1


def test_different_inputs_not_collapsed(tmp_path):
    image, dev = make_dev(tmp_path, [OS24])
    daily = fake_get({("24", AMD): ("2026.12.0+1.pro1", U.format("a", "amd64"))})
    preview = fake_get({("24", AMD): ("2026.12.0+1.pro1", U.format("b", "amd64"))})
    prev = dev.model_copy(update={"channel": "preview"})
    image.devVersions = [dev, prev]

    def routed(product, channel, *a, **k):
        return (daily if str(getattr(channel, "value", channel)) == "daily" else preview)(product, channel, *a, **k)

    with patch("posit_bakery.config.image.dev_version.channel.get_product_artifact_by_channel", routed):
        image.load_dev_versions()
    devs = [v for v in image.versions if v.isDevelopmentVersion]
    assert len(devs) == 2 and devs[0].subpath != devs[1].subpath


def test_bake_platform_override_never_broadens(tmp_path):
    from posit_bakery.image.image_target import ImageTarget

    image, dev = make_dev(tmp_path, [OS9])
    (v,) = resolve(dev, {("9", ARM): ("2026.12.0+1.pro1", U.format("r", "arm64"))})
    target = MagicMock(spec=ImageTarget)
    target.image_os = v.os[0]
    assert ImageTarget.effective_platforms(target, ["linux/amd64", "linux/arm64"]) == [ARM]
    assert ImageTarget.effective_platforms(target, None) == [ARM]
