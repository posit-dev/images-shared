import pytest
from pydantic import ValidationError


from posit_bakery.config.dependencies import get_dependency_constraint_class
from posit_bakery.config.dependencies.positron import PositronDependencyConstraint, PositronDependencyVersions
from posit_bakery.config.dependencies.python import PythonDependencyConstraint, PythonDependencyVersions
from posit_bakery.config.dependencies.quarto import QuartoDependencyConstraint, QuartoDependencyVersions
from posit_bakery.config.dependencies.r import RDependencyConstraint, RDependencyVersions

pytestmark = [
    pytest.mark.unit,
    pytest.mark.config,
    pytest.mark.dependency,
]


@pytest.mark.parametrize("dependency_cls", [PositronDependencyConstraint, QuartoDependencyConstraint])
@pytest.mark.parametrize("bound", ["stable", "oldstable"])
def test_rolling_max_rejects_prerelease(dependency_cls, bound):
    with pytest.raises(ValidationError, match="Cannot use 'prerelease: true'"):
        dependency_cls(prerelease=True, constraint={"max": bound, "count": 1})


@pytest.mark.parametrize("count", [None, 2])
def test_quarto_rolling_max_requires_count_one(count):
    with pytest.raises(ValidationError, match="Quarto requires 'count: 1'"):
        QuartoDependencyConstraint(constraint={"max": "oldstable", "count": count})


class TestDependencyConstraint:
    # See ./testdata/download-metadata.json for versions in mocked response
    @pytest.mark.parametrize(
        "constraint,expected_versions",
        [
            pytest.param({"latest": True}, PythonDependencyVersions(versions=["3.13.7"]), id="latest_only"),
            pytest.param(
                {"latest": True, "count": 5},
                PythonDependencyVersions(versions=["3.13.7", "3.12.11", "3.11.13", "3.10.18", "3.9.23"]),
                id="latest_count_5",
            ),
            pytest.param({"max": "3", "count": 1}, PythonDependencyVersions(versions=["3.13.7"]), id="max_major"),
            pytest.param({"max": "3.10", "count": 1}, PythonDependencyVersions(versions=["3.10.18"]), id="max_minor"),
            pytest.param(
                {"max": "3.11", "count": 2},
                PythonDependencyVersions(versions=["3.11.13", "3.10.18"]),
                id="max_minor_count_2",
            ),
            pytest.param({"max": "3.10.2", "count": 1}, PythonDependencyVersions(versions=["3.10.2"]), id="max_patch"),
            pytest.param(
                {"max": "3.12", "min": "3.10"},
                PythonDependencyVersions(versions=["3.12.11", "3.11.13", "3.10.18"]),
                id="min_max_minor",
            ),
        ],
    )
    def test_python_constraints(self, patch_requests_get, constraint, expected_versions):
        """Test that a valid python dependency contsraint returns expected versions.

        This test mocks the request to fetch available python versions and checks
        that the constraint filtering logic works as expected.
        """

        dep = PythonDependencyConstraint(
            dependency="python",
            constraint=constraint,
        )

        vers = dep.resolve_versions()
        assert vers == expected_versions

    # See ./testdata/quarto_* for versions in mocked response
    @pytest.mark.parametrize(
        "constraint,prerelease,expected_versions",
        [
            pytest.param({"latest": True}, False, QuartoDependencyVersions(versions=["1.7.34"]), id="latest_only"),
            pytest.param({"latest": True}, True, QuartoDependencyVersions(versions=["1.8.23"]), id="latest_prerelease"),
            pytest.param(
                {"max": "stable", "count": 1}, False, QuartoDependencyVersions(versions=["1.7.34"]), id="stable"
            ),
            pytest.param(
                {"max": "1.6", "count": 1}, False, QuartoDependencyVersions(versions=["1.6.43"]), id="max_minor"
            ),
        ],
    )
    def test_quarto_constraints(self, patch_requests_get, constraint, prerelease, expected_versions):
        """Test that a valid quarto dependency contsraint returns expected versions.

        This test mocks the request to fetch available quarto versions and checks
        that the constraint filtering logic works as expected.
        """

        dep = QuartoDependencyConstraint(
            dependency="quarto",
            prerelease=prerelease,
            constraint=constraint,
        )

        vers = dep.resolve_versions()
        assert vers == expected_versions

    # See ./testdata/r_versions.json for versions in mocked response
    @pytest.mark.parametrize(
        "constraint,expected_versions",
        [
            pytest.param({"latest": True}, RDependencyVersions(versions=["4.5.1"]), id="latest_only"),
            pytest.param(
                {"latest": True, "count": 2}, RDependencyVersions(versions=["4.5.1", "4.4.3"]), id="latest_count_2"
            ),
            pytest.param(
                {"latest": True, "min": "4.2"},
                RDependencyVersions(versions=["4.5.1", "4.4.3", "4.3.3", "4.2.3"]),
                id="latest_min",
            ),
            pytest.param({"max": "3", "count": 1}, RDependencyVersions(versions=["3.6.3"]), id="r_version_3"),
        ],
    )
    def test_r_constraints(self, patch_requests_get, constraint, expected_versions):
        """Test that a valid R dependency contsraint returns expected versions.

        This test mocks the request to fetch available R versions and checks
        that the constraint filtering logic works as expected.
        """

        dep = RDependencyConstraint(
            dependency="R",
            constraint=constraint,
        )

        vers = dep.resolve_versions()
        assert vers == expected_versions

    # See ./testdata/positron_releases.json for versions in mocked response
    @pytest.mark.parametrize(
        "constraint,expected_versions",
        [
            pytest.param(
                {"latest": True},
                PositronDependencyVersions(versions=["2026.03.0-212"]),
                id="latest_only",
            ),
            pytest.param(
                {"latest": True, "count": 3},
                PositronDependencyVersions(versions=["2026.03.0-212", "2026.02.1-5", "2026.01.0-50"]),
                id="latest_count_3",
            ),
            pytest.param(
                {"max": "2026.02", "count": 1},
                PositronDependencyVersions(versions=["2026.02.1-5"]),
                id="max_minor",
            ),
        ],
    )
    def test_positron_constraints(self, patch_requests_get, constraint, expected_versions):
        """Test that a valid positron dependency constraint returns expected versions.

        This test mocks the request to fetch available positron versions and checks
        that the constraint filtering logic works as expected.
        """

        dep = PositronDependencyConstraint(
            dependency="positron",
            constraint=constraint,
        )

        vers = dep.resolve_versions()
        assert vers == expected_versions

    def test_positron_prerelease_includes_daily(self, patch_requests_get):
        """prerelease=True appends the daily build and it sorts to the front."""
        dep = PositronDependencyConstraint(
            dependency="positron",
            prerelease=True,
            constraint={"latest": True, "count": 99},
        )
        versions = [str(v) for v in dep.available_versions()]
        assert "2026.07.0-55" in versions  # daily build from testdata
        assert versions[0] == "2026.07.0-55"  # must be the highest version

    def test_positron_prerelease_false_excludes_daily(self, patch_requests_get):
        """prerelease=False (default) never fetches the daily URL."""
        dep = PositronDependencyConstraint(
            dependency="positron",
            constraint={"latest": True, "count": 99},
        )
        versions = [str(v) for v in dep.available_versions()]
        assert "2026.07.0-55" not in versions

    def test_positron_prerelease_count_one(self, patch_requests_get):
        """prerelease=True + count=1 resolves to the single latest version."""
        dep = PositronDependencyConstraint(
            dependency="positron",
            prerelease=True,
            constraint={"latest": True, "count": 1},
        )
        result = dep.resolve_versions()
        assert len(result.versions) == 1
        assert result.versions[0] == "2026.07.0-55"

    def test_positron_prerelease_deduplicates_when_daily_matches_release(self, mocker):
        """If the daily version already appears in the release list, it must appear only once."""
        daily_version = "2026.03.0-212"  # matches the top release in testdata
        daily_data = {"version": daily_version}

        from posit_bakery.config.dependencies.const import POSITRON_DAILY_URL_TEMPLATE
        from unittest.mock import MagicMock

        original_get = mocker.patch("posit_bakery.util.CachedSession").return_value.get

        def mock_get(url):
            resp = MagicMock()
            if url == POSITRON_DAILY_URL_TEMPLATE.format(arch="x86_64"):
                resp.json.return_value = daily_data
            else:
                from test.config.conftest import patch_testdata_response

                return patch_testdata_response(url)
            return resp

        original_get.side_effect = mock_get

        dep = PositronDependencyConstraint(
            dependency="positron",
            prerelease=True,
            constraint={"latest": True, "count": 99},
        )
        versions = [str(v) for v in dep.available_versions()]
        assert versions.count(daily_version) == 1


class TestGetDependencyConstraintClass:
    """Tests for the get_dependency_constraint_class helper function."""

    @pytest.mark.parametrize(
        "dependency_name,expected_class",
        [
            pytest.param("python", PythonDependencyConstraint, id="python"),
            pytest.param("R", RDependencyConstraint, id="R"),
            pytest.param("quarto", QuartoDependencyConstraint, id="quarto"),
            pytest.param("positron", PositronDependencyConstraint, id="positron"),
        ],
    )
    def test_valid_dependency_names(self, dependency_name: str, expected_class: type):
        """Test that valid dependency names return the correct class."""
        result = get_dependency_constraint_class(dependency_name)
        assert result is expected_class

    @pytest.mark.parametrize(
        "invalid_name",
        [
            pytest.param("Python", id="wrong_case_python"),
            pytest.param("r", id="wrong_case_r"),
            pytest.param("Quarto", id="wrong_case_quarto"),
            pytest.param("Positron", id="wrong_case_positron"),
            pytest.param("java", id="unsupported_java"),
            pytest.param("go", id="unsupported_go"),
            pytest.param("", id="empty_string"),
            pytest.param("unknown", id="unknown_name"),
        ],
    )
    def test_invalid_dependency_name_raises(self, invalid_name: str):
        """Test that invalid dependency names raise ValueError."""
        with pytest.raises(ValueError, match=f"Unsupported dependency name: {invalid_name}"):
            get_dependency_constraint_class(invalid_name)
