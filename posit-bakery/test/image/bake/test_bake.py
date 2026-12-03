import os
import textwrap
from pathlib import Path
from unittest.mock import patch, call

import pytest
import python_on_whales
from pytest_mock import MockFixture

from posit_bakery.config import BakeryConfig
from posit_bakery.image.bake import BakePlan
from posit_bakery.image.bake.bake import BakeTarget, BakeGroup
from posit_bakery.image.image_target import ImageTargetSettings
from posit_bakery.targets.selection import select_targets
from test.helpers import remove_images, SUCCESS_SUITES

pytestmark = [
    pytest.mark.unit,
    pytest.mark.bake,
]


@pytest.fixture
def patch_bakeplan_write(mocker: MockFixture):
    """Patch the BakePlan write method to prevent file system operations."""
    import posit_bakery.image.bake

    mock_write = mocker.patch.object(
        posit_bakery.image.bake.BakePlan,
        "write",
    )
    yield mock_write


@pytest.fixture
def patch_bakeplan_remove(mocker: MockFixture):
    """Patch the BakePlan remove method to prevent file system operations."""
    import posit_bakery.image.bake

    mock_remove = mocker.patch.object(
        posit_bakery.image.bake.BakePlan,
        "remove",
    )
    yield mock_remove


@pytest.fixture
def bake_testdata():
    """Fixture to provide the path to the bake test data directory."""
    return Path(__file__).parent / "testdata"


@pytest.fixture
def get_expected_plan(bake_testdata):
    """Fixture to provide the expected bake plan."""

    def _get_expected_plan(result_set: str, suite_name: str) -> Path:
        return bake_testdata / result_set / f"{suite_name}_plan.json"

    return _get_expected_plan


class TestBakeTarget:
    def test_from_image_target(self, basic_standard_image_target):
        """Test that BakeTarget can be created from an ImageTarget."""
        bake_target = BakeTarget.from_image_target(basic_standard_image_target)
        assert bake_target.image_name == "test-image"
        assert bake_target.image_variant == "Standard"
        assert bake_target.image_os == "Ubuntu 24.04"
        assert bake_target.dockerfile == basic_standard_image_target.containerfile
        assert bake_target.labels == basic_standard_image_target.labels
        assert bake_target.tags == basic_standard_image_target.tags.as_strings()
        assert bake_target.target is None

    def test_from_image_target_with_target(self, basic_standard_image_target):
        """Test that BakeTarget propagates the target stage from ImageTarget."""
        basic_standard_image_target.image_version.buildTarget = "my-stage"
        bake_target = BakeTarget.from_image_target(basic_standard_image_target)
        assert bake_target.target == "my-stage"

    def test_target_excluded_from_json_when_none(self, basic_standard_image_target):
        """Test that target is excluded from bake JSON when None."""
        bake_target = BakeTarget.from_image_target(basic_standard_image_target)
        json_data = bake_target.model_dump(exclude_none=True)
        assert "target" not in json_data

    def test_target_included_in_json_when_set(self, basic_standard_image_target):
        """Test that target is included in bake JSON when set."""
        basic_standard_image_target.image_version.buildTarget = "my-stage"
        bake_target = BakeTarget.from_image_target(basic_standard_image_target)
        json_data = bake_target.model_dump(exclude_none=True)
        assert json_data["target"] == "my-stage"

    def test_temp_registry_with_port_not_mangled(self, basic_standard_image_target):
        """A temp registry with a port keeps its full reference as the bake target tag (#738)."""
        basic_standard_image_target.settings = ImageTargetSettings(temp_registry="localhost:5000")
        bake_target = BakeTarget.from_image_target(basic_standard_image_target)
        assert bake_target.tags == ["localhost:5000/test-image/tmp"]

    def test_temp_name_matches_build_strategy(self, basic_standard_image_target):
        """Bake and build strategies derive the same temp image.name (#738)."""
        basic_standard_image_target.settings = ImageTargetSettings(temp_registry="localhost:5000")
        bake_target = BakeTarget.from_image_target(basic_standard_image_target)
        assert bake_target.tags == [basic_standard_image_target.temp_name]

    def test_secret_populated_when_env_set(self, basic_standard_image_target, monkeypatch):
        """Configured build secrets surface on the bake target as env-typed dicts."""
        from posit_bakery.config.image.build_secret import BuildSecret

        basic_standard_image_target.image_version.parent.buildSecrets = [
            BuildSecret(id="github_token", envVar="GITHUB_TOKEN"),
        ]
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")

        bake_target = BakeTarget.from_image_target(basic_standard_image_target)

        assert bake_target.secret == [{"type": "env", "id": "github_token", "env": "GITHUB_TOKEN"}]

    def test_secret_skipped_when_env_unset(self, basic_standard_image_target, monkeypatch, caplog):
        """Bake targets omit secrets whose envVar is unset and warn."""
        from posit_bakery.config.image.build_secret import BuildSecret

        basic_standard_image_target.image_version.parent.buildSecrets = [
            BuildSecret(id="set_secret", envVar="SET_TOKEN"),
            BuildSecret(id="unset_secret", envVar="UNSET_TOKEN"),
        ]
        monkeypatch.setenv("SET_TOKEN", "value")
        monkeypatch.delenv("UNSET_TOKEN", raising=False)

        with caplog.at_level("WARNING"):
            bake_target = BakeTarget.from_image_target(basic_standard_image_target)

        assert bake_target.secret == [{"type": "env", "id": "set_secret", "env": "SET_TOKEN"}]
        assert "unset_secret" in caplog.text
        assert "UNSET_TOKEN" in caplog.text

    def test_secret_excluded_from_json_when_empty(self, basic_standard_image_target):
        """The secret key is not emitted in bake JSON when no secrets are configured."""
        bake_target = BakeTarget.from_image_target(basic_standard_image_target)
        json_data = bake_target.model_dump(exclude_none=True, by_alias=True)
        assert "secret" not in json_data

    def test_secret_included_in_json_when_set(self, basic_standard_image_target, monkeypatch):
        """The secret key appears in bake JSON when secrets are configured and env is set."""
        from posit_bakery.config.image.build_secret import BuildSecret

        basic_standard_image_target.image_version.parent.buildSecrets = [
            BuildSecret(id="github_token", envVar="GITHUB_TOKEN"),
        ]
        monkeypatch.setenv("GITHUB_TOKEN", "ghp_test")

        bake_target = BakeTarget.from_image_target(basic_standard_image_target)
        json_data = bake_target.model_dump(exclude_none=True, by_alias=True)

        assert json_data["secret"] == [{"type": "env", "id": "github_token", "env": "GITHUB_TOKEN"}]


class TestBakePlan:
    def test_update_groups_new(self):
        """Test that update_groups creates a new group if it doesn't exist."""
        groups = {"default": BakeGroup()}
        BakePlan.update_groups(groups, "new-uid", "new-image", "new-variant")
        assert "new-uid" in groups["default"].targets
        assert "new-image" in groups.keys()
        assert "new-uid" in groups["new-image"].targets
        assert "new-variant" in groups.keys()
        assert "new-uid" in groups["new-variant"].targets

    def test_update_groups_existing_image(self):
        """Test that update_groups appends on existing images."""
        groups = {
            "default": BakeGroup(targets=["existing-uid"]),
            "existing-image": BakeGroup(targets=["existing-uid"]),
            "existing-variant": BakeGroup(targets=["existing-uid"]),
        }
        BakePlan.update_groups(groups, "new-uid", "existing-image", "new-variant")
        assert "existing-uid" in groups["default"].targets
        assert "new-uid" in groups["default"].targets
        assert "existing-uid" in groups["existing-image"].targets
        assert "new-uid" in groups["existing-image"].targets
        assert "existing-uid" in groups["existing-variant"].targets
        assert "new-uid" in groups["new-variant"].targets
        assert "existing-uid" not in groups["new-variant"].targets

    def test_update_groups_existing_variant(self):
        """Test that update_groups appends on existing images."""
        groups = {
            "default": BakeGroup(targets=["existing-uid"]),
            "existing-image": BakeGroup(targets=["existing-uid"]),
            "existing-variant": BakeGroup(targets=["existing-uid"]),
        }
        BakePlan.update_groups(groups, "new-uid", "new-image", "existing-variant")
        assert "existing-uid" in groups["default"].targets
        assert "new-uid" in groups["default"].targets
        assert "existing-uid" not in groups["new-image"].targets
        assert "new-uid" in groups["new-image"].targets
        assert "existing-uid" in groups["existing-variant"].targets
        assert "new-uid" in groups["existing-variant"].targets

    def test_bake_file(self, basic_standard_image_target):
        """Test that the bake file path is constructed correctly."""
        plan = BakePlan.from_image_targets(Path("/path/to/context"), [basic_standard_image_target])
        assert Path("/path/to/context/.bakery-bake.json") == plan.bake_file

    def test_explicit_ubuntu_2204_renders_and_plans(self, tmp_path):
        """Ubuntu 22.04 is no longer the default but must still render and plan when set explicitly."""
        (tmp_path / "bakery.yaml").write_text(
            textwrap.dedent("""\
                repository:
                  url: "github.com/posit-dev/images-shared"
                registries:
                  - host: "docker.io"
                    namespace: "posit"
                images:
                  - name: "test-image"
                    versions:
                      - name: 1.0.0
                        latest: true
                        os:
                          - name: Ubuntu 22.04
                            primary: true
                    variants:
                      - name: "Standard"
                        extension: "std"
                        tagDisplayName: "std"
                        primary: true
            """)
        )
        template_dir = tmp_path / "test-image" / "template"
        template_dir.mkdir(parents=True)
        (template_dir / "Containerfile.ubuntu2204.jinja2").write_text(
            textwrap.dedent("""\
                {%- import "r.j2" as r -%}
                FROM docker.io/library/ubuntu:{{ Image.OS.Version }}
                ENV CRAN={{ r.get_p3m_cran_repo(Image.OS) }}
            """)
        )

        config = BakeryConfig(tmp_path / "bakery.yaml")
        image = config.model.images[0]
        version = image.versions[0]
        version_os = version.os[0]
        assert version_os.buildOS.version == "22.04"
        assert version_os.buildOS.codename == "jammy"
        assert version_os.extension == "ubuntu2204"
        assert version_os.tagDisplayName == "ubuntu-22.04"

        version.render_files(variants=image.variants)
        containerfile = tmp_path / "test-image" / "1.0.0" / "Containerfile.ubuntu2204.std"
        rendered = containerfile.read_text()
        assert "FROM docker.io/library/ubuntu:22.04" in rendered
        assert "https://p3m.dev/cran/__linux__/jammy/latest" in rendered

        config = BakeryConfig(tmp_path / "bakery.yaml")
        plan = BakePlan.from_image_targets(config.base_path, select_targets(config, config.settings))
        assert len(plan.target) == 1
        uid, target = next(iter(plan.target.items()))
        assert "ubuntu-22-04" in uid
        assert target.dockerfile == Path("test-image/1.0.0/Containerfile.ubuntu2204.std")
        assert "docker.io/posit/test-image:1.0.0-ubuntu-22.04-std" in target.tags

    @pytest.mark.parametrize("suite", SUCCESS_SUITES)
    def test_from_image_targets(self, get_expected_plan, get_config_obj, suite, resource_path):
        """Test that bake plans generate as expected."""
        expected_plan = get_expected_plan("default", suite)
        config_obj = get_config_obj(suite)

        plan = BakePlan.from_image_targets(config_obj.base_path, select_targets(config_obj, config_obj.settings))
        output = plan.model_dump_json(indent=2, exclude_none=True)

        assert plan.bake_file == resource_path / suite / ".bakery-bake.json"
        assert expected_plan.read_text().strip() == output

    @pytest.mark.parametrize("suite", SUCCESS_SUITES)
    def test_from_image_targets_with_cache_registry(self, get_expected_plan, get_config_obj, suite, resource_path):
        """Test that cache-from is set but cache-to is omitted when not pushing."""
        expected_plan = get_expected_plan("cache_registry", suite)
        config_obj = get_config_obj(suite)

        settings = ImageTargetSettings(cache_registry="ghcr.io/posit-dev")
        # select_targets returns new objects per call; reuse one list to observe mutation
        targets = select_targets(config_obj, config_obj.settings)
        for target in targets:
            target.settings = settings

        plan = BakePlan.from_image_targets(config_obj.base_path, targets)
        output = plan.model_dump_json(indent=2, exclude_none=True)

        # Strip cache_to from expected plan — without push, only cache_from should be set
        import json

        expected_data = json.loads(expected_plan.read_text())
        for target in expected_data.get("target", {}).values():
            target.pop("cache_to", None)
        expected_output = json.dumps(expected_data, indent=2)

        assert plan.bake_file == resource_path / suite / ".bakery-bake.json"
        assert expected_output == output

    @pytest.mark.parametrize("suite", SUCCESS_SUITES)
    def test_from_image_targets_with_cache_registry_push(self, get_expected_plan, get_config_obj, suite, resource_path):
        """Test that cache-to is set when pushing with a cache registry."""
        expected_plan = get_expected_plan("cache_registry", suite)
        config_obj = get_config_obj(suite)

        settings = ImageTargetSettings(cache_registry="ghcr.io/posit-dev")
        # select_targets returns new objects per call; reuse one list to observe mutation
        targets = select_targets(config_obj, config_obj.settings)
        for target in targets:
            target.settings = settings

        plan = BakePlan.from_image_targets(config_obj.base_path, targets, push=True)
        output = plan.model_dump_json(indent=2, exclude_none=True)

        assert plan.bake_file == resource_path / suite / ".bakery-bake.json"
        assert expected_plan.read_text().strip() == output

    @pytest.mark.parametrize("suite", SUCCESS_SUITES)
    def test_from_image_targets_with_temp_registry(self, get_expected_plan, get_config_obj, suite, resource_path):
        """Test that bake plans generate as expected with a temp registry."""
        expected_plan = get_expected_plan("temp_registry", suite)
        config_obj = get_config_obj(suite)

        settings = ImageTargetSettings(temp_registry="ghcr.io/posit-dev")
        # select_targets returns new objects per call; reuse one list to observe mutation
        targets = select_targets(config_obj, config_obj.settings)
        for target in targets:
            target.settings = settings

        plan = BakePlan.from_image_targets(config_obj.base_path, targets)
        output = plan.model_dump_json(indent=2, exclude_none=True)

        assert plan.bake_file == resource_path / suite / ".bakery-bake.json"
        assert expected_plan.read_text().strip() == output

    @pytest.mark.parametrize("suite", SUCCESS_SUITES)
    def test_from_image_targets_alternate_context(
        self, get_expected_plan, get_config_obj, suite, project_path, resource_path
    ):
        """Test that a BakePlan can be loaded in an alternate context directory."""
        expected_plan = get_expected_plan("default", suite)
        config_obj = get_config_obj(suite)

        original_dir = os.getcwd()
        os.chdir(project_path)  # Change to root directory

        plan = BakePlan.from_image_targets(config_obj.base_path, select_targets(config_obj, config_obj.settings))
        output = plan.model_dump_json(indent=2, exclude_none=True)

        assert plan.bake_file == resource_path / suite / ".bakery-bake.json"
        assert expected_plan.read_text().strip() == output

        os.chdir(original_dir)  # Change back to original directory

    @pytest.mark.parametrize("suite", SUCCESS_SUITES)
    def test_write_remove(self, get_expected_plan, get_tmpconfig, suite):
        """Test that barebones bake plan generates as expected."""
        expected_plan = get_expected_plan("default", suite)
        config_obj = get_tmpconfig(suite)

        plan = BakePlan.from_image_targets(config_obj.base_path, select_targets(config_obj, config_obj.settings))
        assert not plan.bake_file.is_file()
        plan.write()

        assert plan.bake_file == config_obj.base_path / ".bakery-bake.json"
        assert plan.bake_file.is_file()
        assert expected_plan.read_text().strip() == plan.bake_file.read_text()

        plan.remove()
        assert not plan.bake_file.is_file()

    @pytest.mark.parametrize("suite", SUCCESS_SUITES)
    def test_build_args(
        self,
        patch_os_getcwd,
        patch_os_chdir,
        patch_bakeplan_write,
        patch_bakeplan_remove,
        suite,
        get_config_obj,
    ):
        """Test that the build arguments are constructed correctly."""
        config_obj = get_config_obj(suite)

        plan = BakePlan.from_image_targets(config_obj.base_path, select_targets(config_obj, config_obj.settings))

        expected_build_args = {
            "files": [str(plan.bake_file.name)],
            "load": True,
            "push": False,
            "pull": False,
            "cache": True,
            "set": {},
            "metadata_file": None,
            "progress": "auto",
        }

        with patch("python_on_whales.docker.buildx.bake") as mock_bake:
            plan.build()
            mock_bake.assert_called_once_with(**expected_build_args)

    @pytest.mark.parametrize("suite", SUCCESS_SUITES)
    def test_build_args_metadata_file(
        self,
        patch_os_getcwd,
        patch_os_chdir,
        patch_bakeplan_write,
        patch_bakeplan_remove,
        suite,
        get_config_obj,
        tmp_path,
    ):
        """Test that a given metadata_file is forwarded to `docker buildx bake --metadata-file`."""
        config_obj = get_config_obj(suite)

        plan = BakePlan.from_image_targets(config_obj.base_path, select_targets(config_obj, config_obj.settings))
        metadata_file = tmp_path / "metadata.json"

        with patch("python_on_whales.docker.buildx.bake") as mock_bake:
            plan.build(metadata_file=metadata_file)
            assert mock_bake.call_args.kwargs["metadata_file"] == metadata_file

        patch_os_getcwd.assert_called_once()
        patch_os_chdir.assert_has_calls([call(plan.context), call("/cwd")])
        patch_bakeplan_write.assert_called_once()
        patch_bakeplan_remove.assert_called_once()

    @pytest.mark.image_build
    @pytest.mark.parametrize("suite", SUCCESS_SUITES)
    def test_build(self, suite, get_tmpconfig):
        """Test that the build arguments are constructed correctly."""
        config_obj = get_tmpconfig(suite)

        plan = BakePlan.from_image_targets(config_obj.base_path, select_targets(config_obj, config_obj.settings))

        plan.build()

        for bake_target in plan.target.values():
            for tag in bake_target.tags:
                assert python_on_whales.docker.image.exists(tag)
                for key, value in bake_target.labels.items():
                    meta = python_on_whales.docker.image.inspect(tag)
                    assert key in meta.config.labels
                    assert value == meta.config.labels[key]

        remove_images(config_obj)
