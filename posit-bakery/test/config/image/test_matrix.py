import stat
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from pydantic import ValidationError

from posit_bakery.config import BakeryConfigDocument, ImageVariant
from posit_bakery.config import Image
from posit_bakery.config.dependencies import (
    PythonDependencyVersions,
    RDependencyVersions,
    QuartoDependencyVersions,
    PythonDependencyConstraint,
    RDependencyConstraint,
    QuartoDependencyConstraint,
)
from posit_bakery.config.dependencies.version import DependencyVersion
from posit_bakery.config.image.matrix import generate_default_name_pattern, ImageMatrix, DEFAULT_MATRIX_SUBPATH
from posit_bakery.config.repository import Repository
from posit_bakery.image.image_target import ImageTarget


@pytest.mark.parametrize(
    "data,expected",
    [
        pytest.param(
            {},
            ValueError,
            id="no-parameters",
        ),
        pytest.param(
            {
                "dependencies": [
                    PythonDependencyVersions(
                        dependency="python",
                        versions=["3.8", "3.9", "3.10"],
                    ),
                ],
            },
            "python{{ Dependencies.python }}",
            id="one-dependency",
        ),
        pytest.param(
            {
                "dependencies": [
                    PythonDependencyVersions(
                        dependency="python",
                        versions=["3.8", "3.9", "3.10"],
                    ),
                    RDependencyVersions(
                        dependency="R",
                        versions=["4.0", "4.1"],
                    ),
                    QuartoDependencyVersions(
                        dependency="quarto",
                        versions=["1.2"],
                    ),
                ],
            },
            "python{{ Dependencies.python }}-R{{ Dependencies.R }}-quarto{{ Dependencies.quarto }}",
            id="multiple-dependencies",
        ),
        pytest.param(
            {
                "dependencyConstraints": [
                    PythonDependencyConstraint(
                        dependency="python",
                        constraint={
                            "latest": True,
                            "count": 3,
                        },
                    ),
                ],
            },
            "python{{ Dependencies.python }}",
            id="single-dependency-constraint",
        ),
        pytest.param(
            {
                "dependencyConstraints": [
                    PythonDependencyConstraint(
                        dependency="python",
                        constraint={
                            "latest": True,
                            "count": 3,
                        },
                    ),
                    RDependencyConstraint(
                        dependency="R",
                        constraint={
                            "latest": True,
                            "count": 2,
                        },
                    ),
                    QuartoDependencyConstraint(dependency="quarto", constraint={"latest": True}),
                ],
            },
            "python{{ Dependencies.python }}-R{{ Dependencies.R }}-quarto{{ Dependencies.quarto }}",
            id="mutliple-dependency-constraints",
        ),
        pytest.param(
            {
                "values": {"go_version": ["1.24", "1.25"]},
            },
            "go_version{{ Values.go_version }}",
            id="one-value",
        ),
        pytest.param(
            {
                "values": {"go_version": ["1.24", "1.25"], "pro_drivers_version": "2025.07.0"},
            },
            "go_version{{ Values.go_version }}-pro_drivers_version{{ Values.pro_drivers_version }}",
            id="multiple-values",
        ),
        pytest.param(
            {
                "dependencies": [
                    PythonDependencyVersions(
                        dependency="python",
                        versions=["3.8", "3.9", "3.10"],
                    ),
                    RDependencyVersions(
                        dependency="R",
                        versions=["4.0", "4.1"],
                    ),
                ],
                "values": {"go_version": ["1.24", "1.25"]},
            },
            "python{{ Dependencies.python }}-R{{ Dependencies.R }}-go_version{{ Values.go_version }}",
            id="dependencies-and-values",
        ),
        pytest.param(
            {
                "dependencies": [
                    PythonDependencyVersions(
                        dependency="python",
                        versions=["3.8", "3.9", "3.10"],
                    ),
                    RDependencyVersions(
                        dependency="R",
                        versions=["4.0", "4.1"],
                    ),
                ],
                "dependencyConstraints": [
                    QuartoDependencyConstraint(
                        dependency="quarto",
                        constraint={
                            "latest": True,
                        },
                    ),
                ],
                "values": {"go_version": ["1.24", "1.25"]},
            },
            "python{{ Dependencies.python }}-R{{ Dependencies.R }}-quarto{{ Dependencies.quarto }}-go_version{{ Values.go_version }}",
            id="dependencies-constraints-and-values",
        ),
    ],
)
def test_generate_default_name_pattern(data, expected):
    if expected is ValueError:
        with pytest.raises(expected):
            generate_default_name_pattern(data)
    else:
        pattern = generate_default_name_pattern(data)
        assert pattern == expected


class TestImageMatrix:
    def test_dependencies_or_values_required(self, caplog):
        """Test that an ImageMatrix object requires a name."""
        with pytest.raises(
            ValidationError, match="At least one of 'dependencies' or 'values' must be defined for an image matrix"
        ):
            ImageMatrix(namePattern="test")
        assert "WARNING" not in caplog.text

    def test_valid(self):
        """Test that a valid ImageMatrix object can be created."""
        matrix = ImageMatrix(
            dependencies=[
                PythonDependencyVersions(
                    dependency="python",
                    versions=["3.8", "3.9"],
                ),
            ],
            values={
                "go_version": ["1.24", "1.25"],
            },
        )
        assert matrix.namePattern == "python{{ Dependencies.python }}-go_version{{ Values.go_version }}"
        assert matrix.subpath == DEFAULT_MATRIX_SUBPATH
        assert len(matrix.dependencies) == 1
        assert matrix.dependencies[0].dependency == "python"
        assert matrix.dependencies[0].versions == ["3.8", "3.9"]
        assert matrix.values == {"go_version": ["1.24", "1.25"]}

    def test_deduplicate_registries(self, caplog):
        """Test that duplicate registries are deduplicated."""
        ImageMatrix(
            values={"go_version": ["1.24", "1.25"]},
            extraRegistries=[
                {"host": "registry1.example.com", "namespace": "namespace1"},
                {"host": "registry1.example.com", "namespace": "namespace1"},  # Duplicate
            ],
        )
        assert "WARNING" in caplog.text
        assert (
            "Duplicate registry defined in config for image matrix with name pattern 'go_version{{ Values.go_version }}': "
            "registry1.example.com/namespace1" in caplog.text
        )

    def test_check_os_not_empty(self, caplog):
        """Test that an ImageMatrix must have at least one OS defined."""
        ImageMatrix(values={"go_version": ["1.24", "1.25"]}, os=[])
        assert "WARNING" in caplog.text
        assert (
            "No OSes defined for image matrix with name pattern 'go_version{{ Values.go_version }}'. At least one OS should be "
            "defined for complete tagging and labeling of images." in caplog.text
        )

    def test_deduplicate_os(self, caplog):
        """Test that duplicate OSes are deduplicated."""
        mock_parent = MagicMock(spec=Image)
        mock_parent.path = Path("/tmp/path")
        matrix = ImageMatrix(
            parent=mock_parent,
            values={"go_version": ["1.24", "1.25"]},
            os=[
                {"name": "Ubuntu 24.04", "primary": True},
                {"name": "Ubuntu 24.04"},  # Duplicate
            ],
        )
        assert len(matrix.os) == 1
        assert matrix.os[0].name == "Ubuntu 24.04"
        assert "WARNING" in caplog.text
        assert (
            "Duplicate OS defined in config for image matrix with name pattern 'go_version{{ Values.go_version }}': Ubuntu 24.04"
        ) in caplog.text

    def test_make_single_os_primary(self, caplog):
        """Test that if only one OS is defined, it is automatically made primary."""
        matrix = ImageMatrix(values={"go_version": ["1.24", "1.25"]}, os=[{"name": "Ubuntu 24.04"}])
        assert len(matrix.os) == 1
        assert matrix.os[0].primary is True
        assert matrix.os[0].name == "Ubuntu 24.04"
        assert "WARNING" not in caplog.text

    def test_max_one_primary_os(self):
        """Test that an error is raised if multiple primary OSes are defined."""
        with pytest.raises(
            ValidationError,
            match="Only one OS can be marked as primary for image matrix with name pattern 'go_version{{ Values.go_version }}'. Found 2 OSes marked primary.",
        ):
            ImageMatrix(
                values={"go_version": ["1.24", "1.25"]},
                os=[
                    {"name": "Ubuntu 26.04", "primary": True},
                    {"name": "Ubuntu 24.04", "primary": True},  # Multiple primary OSes
                ],
            )

    def test_no_primary_os_warning(self, caplog):
        """Test that a warning is logged if no primary OS is defined."""
        ImageMatrix(values={"go_version": ["1.24", "1.25"]}, os=[{"name": "Ubuntu 26.04"}, {"name": "Ubuntu 24.04"}])
        assert "WARNING" in caplog.text
        assert (
            "No OS marked as primary for image matrix with name pattern 'go_version{{ Values.go_version }}'. At least one OS should be marked as primary for "
            "complete tagging and labeling of images." in caplog.text
        )

    def test_check_duplicate_dependencies(self):
        """Test an error is raised if duplicate dependencies are defined."""
        with pytest.raises(
            ValidationError,
            match="Duplicate dependency definition found in image matrix",
        ):
            ImageMatrix(
                values={"go_version": ["1.24", "1.25"]},
                dependencies=[
                    {"dependency": "R", "versions": ["4.2.3", "4.3.3"]},
                    {"dependency": "R", "versions": ["4.3.0"]},  # Duplicate dependency
                ],
            )

    def test_build_arg_name_override_propagates(self):
        """Test buildArgName is kept on each flattened single-version dependency."""
        flattened = ImageMatrix._flatten_dependencies(
            [RDependencyVersions(versions=["4.2.3", "4.3.3"], buildArgName="R_VER")]
        )
        assert [d.build_arg_name for d in flattened[0]] == ["R_VER", "R_VER"]

    def test_build_arg_name_constraint_propagates(self):
        """Test buildArgName on a constraint survives version resolution."""
        constraint = RDependencyConstraint(constraint={"latest": True, "count": 1}, buildArgName="R_VER")
        with patch.object(RDependencyConstraint, "available_versions", return_value=[DependencyVersion("4.3.3")]):
            assert constraint.resolve_versions().build_arg_name == "R_VER"

    @pytest.mark.parametrize(
        "dependencies,values",
        [
            pytest.param(
                [
                    {"dependency": "R", "versions": ["4.3.3"], "buildArgName": "PYTHON_VERSION"},
                    {"dependency": "python", "versions": ["3.13.7"]},
                ],
                {},
                id="dependency-collision",
            ),
            pytest.param(
                [{"dependency": "R", "versions": ["4.3.3"], "buildArgName": "GO_VERSION"}],
                {"go_version": ["1.24"]},
                id="value-collision",
            ),
            pytest.param(
                [
                    {"dependency": "R", "versions": ["4.3.3"], "buildArgName": "r_version"},
                    {"dependency": "python", "versions": ["3.13.7"], "buildArgName": "R_VERSION"},
                ],
                {},
                id="case-insensitive-collision",
            ),
        ],
    )
    def test_check_unique_build_arg_names(self, dependencies, values):
        """Test an error is raised if two matrix axes map to the same build arg name."""
        with pytest.raises(ValidationError, match="Duplicate build arg names"):
            ImageMatrix(dependencies=dependencies, values=values, namePattern="test")

    def test_build_arg_name_dump_round_trip(self):
        """Test buildArgName survives the model_dump flags used when writing bakery.yaml."""
        matrix = ImageMatrix(
            dependencies=[{"dependency": "R", "versions": ["4.3.3"], "buildArgName": "R_VER"}],
            dependencyConstraints=[{"dependency": "python", "constraint": {"latest": True}, "buildArgName": "PY_VER"}],
        )
        dumped = matrix.model_dump(exclude_defaults=True, exclude_none=True, exclude_unset=True)
        assert dumped["dependencies"][0]["buildArgName"] == "R_VER"
        assert dumped["dependencyConstraints"][0]["buildArgName"] == "PY_VER"

        reloaded = ImageMatrix(**dumped)
        assert reloaded.dependencies[0].build_arg_name == "R_VER"
        assert reloaded.dependencyConstraints[0].build_arg_name == "PY_VER"

    def test_build_arg_name_invalid(self):
        """Test an invalid buildArgName is rejected."""
        with pytest.raises(ValidationError):
            RDependencyVersions(versions=["4.3.3"], buildArgName="R-VERSION")

    def test_extra_registries_or_override_registries(self):
        """Test that only one of extraRegistries or overrideRegistries can be defined."""
        with pytest.raises(
            ValidationError,
            match="Only one of 'extraRegistries' or 'overrideRegistries' can be defined for image matrix with name pattern 'go_version{{ Values.go_version }}'.",
        ):
            ImageMatrix(
                values={"go_version": ["1.24", "1.25"]},
                extraRegistries=[{"host": "registry.example.com", "namespace": "namespace"}],
                overrideRegistries=[{"host": "another.registry.com", "namespace": "another_namespace"}],
            )

    def test_path_resolution(self):
        """Test that the path property resolves correctly based on the parent image's path and subpath."""
        mock_parent = MagicMock(spec=Image)
        mock_parent.path = Path("/tmp/path")
        matrix = ImageMatrix(
            values={"go_version": ["1.24", "1.25"]},
            parent=mock_parent,
        )
        assert matrix.path == Path("/tmp/path/matrix")

        matrix.subpath = "1.0"
        assert matrix.path == Path("/tmp/path/1.0")

    def test_supported_platforms(self):
        matrix = ImageMatrix(
            values={"go_version": ["1.24", "1.25"]},
            extraRegistries=[
                {"host": "registry1.example.com", "namespace": "namespace1"},
                {"host": "registry2.example.com", "namespace": "namespace2"},
            ],
            os=[
                {"name": "Ubuntu 26.04", "platforms": ["linux/amd64"]},
                {"name": "Ubuntu 24.04", "primary": True, "platforms": ["linux/amd64", "linux/arm64"]},
            ],
            dependencies=[
                {"dependency": "R", "versions": ["4.5.1", "4.4.3"]},
                {"dependency": "python", "versions": ["3.13.7", "3.12.11"]},
                {"dependency": "quarto", "versions": ["1.8.24"]},
            ],
        )

        assert matrix.supported_platforms == ["linux/amd64", "linux/arm64"]

    @pytest.mark.usefixtures("patch_requests_get")
    def test_resolved_dependencies(self):
        """Test that dependency constraints are correctly resolved to specific versions."""
        matrix = ImageMatrix(
            values={"go_version": ["1.24", "1.25"]},
            dependencyConstraints=[
                {
                    "dependency": "python",
                    "constraint": {"latest": True, "count": 2},
                },
                {
                    "dependency": "R",
                    "constraint": {"max": "4.2", "count": 3},
                },
                {
                    "dependency": "quarto",
                    "constraint": {"latest": True},
                    "prerelease": False,
                },
            ],
        )

        assert len(matrix.resolved_dependencies) == 3

        python_dep = next(dep for dep in matrix.resolved_dependencies if dep.dependency == "python")
        assert isinstance(python_dep, PythonDependencyVersions)
        assert python_dep.versions == ["3.13.7", "3.12.11"]

        r_dep = next(dep for dep in matrix.resolved_dependencies if dep.dependency == "R")
        assert isinstance(r_dep, RDependencyVersions)
        assert r_dep.versions == ["4.2.3", "4.1.3", "4.0.5"]

        quarto_dep = next(dep for dep in matrix.resolved_dependencies if dep.dependency == "quarto")
        assert isinstance(quarto_dep, QuartoDependencyVersions)
        assert quarto_dep.versions == ["1.7.34"]

    @pytest.mark.usefixtures("patch_requests_get")
    def test_duplicate_dependencies(self):
        """Test that an error is raised if resolving dependency constraints results in duplicate dependencies."""
        with pytest.raises(
            ValidationError,
            match="The following dependencies are defined in both 'dependencies' and 'dependencyConstraints' for image "
            "matrix with name pattern",
        ):
            ImageMatrix(
                values={"go_version": ["1.24", "1.25"]},
                dependencies=[
                    {
                        "dependency": "python",
                        "versions": ["3.9.5"],
                    },
                ],
                dependencyConstraints=[
                    {
                        "dependency": "python",
                        "constraint": {"latest": True, "count": 2},
                    },
                ],
            )

    def test_to_image_versions(self, patch_requests_get):
        """Test that to_image_versions correctly generates image versions from the matrix.

        This test verifies the full public API behavior including:
        - Cartesian product of dependencies and values produces correct count
        - Each generated version has single-version dependencies (flattened from multi-version input)
        - Values are correctly distributed across versions
        - Name pattern rendering produces expected version names
        """
        matrix = ImageMatrix(
            values={
                "go_version": ["1.24", "1.25"],
                "pro_drivers_version": "2025.07.0",
            },
            dependencies=[
                {
                    "dependency": "python",
                    "versions": ["3.13.7", "3.12.11"],
                },
                {
                    "dependency": "R",
                    "versions": ["4.2.3", "4.1.3"],
                },
            ],
        )

        image_versions = matrix.to_image_versions()

        # Verify cartesian product produces correct count: 2 python * 2 R * 2 go_version * 1 pro_drivers_version
        assert len(image_versions) == 8

        for image_version in image_versions:
            # Verify each version has the expected dependencies
            assert len(image_version.dependencies) == 2
            dep_names = [dep.dependency for dep in image_version.dependencies]
            assert "python" in dep_names
            assert "R" in dep_names

            # Verify dependencies are flattened to single versions (not multi-version lists)
            for dep in image_version.dependencies:
                assert len(dep.versions) == 1, "Each dependency should have exactly one version per image version"

            # Verify values are correctly assigned
            assert image_version.values["pro_drivers_version"] == "2025.07.0"
            assert image_version.values["go_version"] in ["1.24", "1.25"]
            assert image_version.isMatrixVersion

        # Verify name pattern rendering produces all expected combinations
        expected_names = [
            "python3.13.7-R4.2.3-go_version1.24-pro_drivers_version2025.07.0",
            "python3.13.7-R4.2.3-go_version1.25-pro_drivers_version2025.07.0",
            "python3.13.7-R4.1.3-go_version1.24-pro_drivers_version2025.07.0",
            "python3.13.7-R4.1.3-go_version1.25-pro_drivers_version2025.07.0",
            "python3.12.11-R4.2.3-go_version1.24-pro_drivers_version2025.07.0",
            "python3.12.11-R4.2.3-go_version1.25-pro_drivers_version2025.07.0",
            "python3.12.11-R4.1.3-go_version1.24-pro_drivers_version2025.07.0",
            "python3.12.11-R4.1.3-go_version1.25-pro_drivers_version2025.07.0",
        ]
        actual_names = [iv.name for iv in image_versions]
        assert sorted(expected_names) == sorted(actual_names)

    def test_to_image_versions_with_three_dependencies(self, patch_requests_get):
        """Test to_image_versions with three dependencies and multiple multi-valued keys."""
        matrix = ImageMatrix(
            values={
                "go_version": ["1.24", "1.25"],
                "pro_drivers_version": ["2025.07.0", "2025.08.0"],
            },
            dependencies=[
                {"dependency": "python", "versions": ["3.13.7", "3.12.11"]},
                {"dependency": "R", "versions": ["4.2.3", "4.1.3", "4.0.5"]},
                {"dependency": "quarto", "versions": ["1.7.34"]},
            ],
        )

        image_versions = matrix.to_image_versions()

        # 2 python * 3 R * 1 quarto * 2 go_version * 2 pro_drivers_version = 24
        assert len(image_versions) == 24

        for image_version in image_versions:
            # Verify all three dependencies present
            dep_names = [dep.dependency for dep in image_version.dependencies]
            assert sorted(dep_names) == ["R", "python", "quarto"]

            # Verify each dependency is single-version
            for dep in image_version.dependencies:
                assert len(dep.versions) == 1

            # Verify both values are assigned
            assert image_version.values["go_version"] in ["1.24", "1.25"]
            assert image_version.values["pro_drivers_version"] in ["2025.07.0", "2025.08.0"]

    def test_to_image_versions_marks_latest_combination(self, patch_requests_get):
        """Exactly one ImageVersion produced from a fully version-parseable matrix has latest=True."""
        matrix = ImageMatrix(
            dependencies=[
                {"dependency": "python", "versions": ["3.13.7", "3.12.11"]},
                {"dependency": "R", "versions": ["4.2.3", "4.1.3"]},
            ],
            values={
                "go_version": ["1.24", "1.25"],
                "pro_drivers_version": "2025.07.0",
            },
        )

        image_versions = matrix.to_image_versions()
        latest_versions = [iv for iv in image_versions if iv.latest]
        assert len(latest_versions) == 1, (
            f"expected exactly one latest version, got {len(latest_versions)}: {[iv.name for iv in latest_versions]}"
        )

        latest = latest_versions[0]
        dep_versions = {dep.dependency: dep.versions[0] for dep in latest.dependencies}
        assert dep_versions == {"python": "3.13.7", "R": "4.2.3"}
        assert latest.values["go_version"] == "1.25"
        # Scalar values are present but not selecting on them
        assert latest.values["pro_drivers_version"] == "2025.07.0"

    def test_to_image_versions_passes_tag_patterns(self):
        """Matrix tagPatterns and extraTagPatterns are copied onto each generated ImageVersion."""
        matrix = ImageMatrix(
            values={"flavor": ["alpha", "beta"]},
            tagPatterns=[{"patterns": ["{{ Version }}"]}],
            extraTagPatterns=[{"patterns": ["{{ Version }}-extra"]}],
        )

        for iv in matrix.to_image_versions():
            assert [p.patterns for p in iv.tagPatterns] == [["{{ Version }}"]]
            assert [p.patterns for p in iv.extraTagPatterns] == [["{{ Version }}-extra"]]

    def test_to_image_versions_no_latest_when_combination_is_none(self):
        """When latest_combination returns None, no ImageVersion is marked latest."""
        matrix = ImageMatrix(
            dependencies=[
                {"dependency": "python", "versions": ["3.13.7", "3.12.11"]},
            ],
            values={"flavor": ["alpha", "beta"]},
        )

        image_versions = matrix.to_image_versions()
        assert len(image_versions) == 4  # 2 python * 2 flavor
        assert not any(iv.latest for iv in image_versions)

    def test_to_image_versions_marks_all_latest_patch_when_minors_unique(self):
        """When every row's (minor, ...) tuple is unique, every row is a latest-patch combination."""
        matrix = ImageMatrix(
            dependencies=[
                PythonDependencyVersions(dependency="python", versions=["3.11.15", "3.12.3"]),
                RDependencyVersions(dependency="R", versions=["4.3.3", "4.4.1"]),
            ],
        )

        image_versions = matrix.to_image_versions()
        assert len(image_versions) == 4
        # Each (python_minor, R_minor) pair appears once → all are latest-patch.
        assert all(iv.isLatestPatchCombination for iv in image_versions)

    def test_to_image_versions_picks_highest_patch_per_minor_group(self):
        """Within a (minor, ...) group, only the highest-patch row is the latest-patch combination."""
        matrix = ImageMatrix(
            dependencies=[
                PythonDependencyVersions(dependency="python", versions=["3.12.1", "3.12.3", "3.12.5"]),
                RDependencyVersions(dependency="R", versions=["4.3.3"]),
            ],
        )

        image_versions = matrix.to_image_versions()
        latest_patch_versions = [iv for iv in image_versions if iv.isLatestPatchCombination]
        # One python minor group (3.12), one R minor group (4.3) → one latest-patch row.
        assert len(latest_patch_versions) == 1
        latest = latest_patch_versions[0]
        dep_versions = {dep.dependency: dep.versions[0] for dep in latest.dependencies}
        assert dep_versions == {"python": "3.12.5", "R": "4.3.3"}

    def test_to_image_versions_latest_patch_per_minor_combination(self):
        """Each unique (minor, minor) pair gets its own latest-patch row."""
        matrix = ImageMatrix(
            dependencies=[
                PythonDependencyVersions(dependency="python", versions=["3.11.10", "3.11.15", "3.12.3", "3.12.5"]),
                RDependencyVersions(dependency="R", versions=["4.3.2", "4.3.3", "4.4.1"]),
            ],
        )

        image_versions = matrix.to_image_versions()
        latest_patch_versions = [iv for iv in image_versions if iv.isLatestPatchCombination]
        # (3.11, 4.3), (3.11, 4.4), (3.12, 4.3), (3.12, 4.4) → 4 latest-patch rows.
        assert len(latest_patch_versions) == 4

        def deps_dict(iv):
            return {dep.dependency: dep.versions[0] for dep in iv.dependencies}

        latest_pairs = {(deps_dict(iv)["python"], deps_dict(iv)["R"]) for iv in latest_patch_versions}
        assert latest_pairs == {
            ("3.11.15", "4.3.3"),
            ("3.11.15", "4.4.1"),
            ("3.12.5", "4.3.3"),
            ("3.12.5", "4.4.1"),
        }

    def test_to_image_versions_latest_patch_per_list_value(self):
        """List-typed values partition the latest-patch grouping; each value gets its own latest-patch row."""
        matrix = ImageMatrix(
            dependencies=[
                PythonDependencyVersions(dependency="python", versions=["3.12.3", "3.12.5"]),
            ],
            values={"flavor": ["alpha", "beta"]},
        )

        image_versions = matrix.to_image_versions()
        latest_patch_versions = [iv for iv in image_versions if iv.isLatestPatchCombination]
        # (3.12, alpha) and (3.12, beta) → 2 latest-patch rows, both using 3.12.5.
        assert len(latest_patch_versions) == 2
        for iv in latest_patch_versions:
            dep_versions = {dep.dependency: dep.versions[0] for dep in iv.dependencies}
            assert dep_versions == {"python": "3.12.5"}
        flavors = {iv.values["flavor"] for iv in latest_patch_versions}
        assert flavors == {"alpha", "beta"}

    def test_to_image_versions_unparseable_dependency_skips_latest_patch(self, caplog):
        """An unparseable dependency version means no row gets the latest-patch flag."""
        matrix = ImageMatrix.model_validate(
            {
                "dependencies": [
                    {"dependency": "python", "versions": ["3.12.3", "not-a-version"]},
                ],
            }
        )
        caplog.clear()
        with caplog.at_level("WARNING"):
            image_versions = matrix.to_image_versions()

        assert len(image_versions) == 2
        assert not any(iv.isLatestPatchCombination for iv in image_versions)
        warnings = [r for r in caplog.records if r.levelname == "WARNING" and "latestPatch" in r.message]
        assert len(warnings) >= 1

    def test_to_image_versions_non_parsing_exception_skips_latest_patch(self, caplog, mocker):
        """An unexpected exception from DependencyVersion is caught and skips latest-patch emission."""
        matrix = ImageMatrix(
            dependencies=[PythonDependencyVersions(dependency="python", versions=["3.12.3"])],
        )
        mocker.patch(
            "posit_bakery.config.image.matrix.DependencyVersion",
            side_effect=RuntimeError("disk on fire"),
        )
        caplog.clear()
        with caplog.at_level("WARNING"):
            image_versions = matrix.to_image_versions()

        assert len(image_versions) == 1
        assert not any(iv.isLatestPatchCombination for iv in image_versions)
        warnings = [r for r in caplog.records if r.levelname == "WARNING" and "latestPatch" in r.message]
        assert len(warnings) == 1, f"Expected exactly one warning, got: {[r.message for r in warnings]}"
        message = warnings[0].message
        # Should not falsely claim the version is unparseable.
        assert "unparseable" not in message.lower()
        # Should still surface the dependency, candidate, and underlying error.
        assert "python" in message
        assert "3.12.3" in message
        assert "disk on fire" in message

    def test_to_image_versions_values_only_non_parsing_exception_skips_latest_patch(self, caplog, mocker):
        """A non-InvalidVersion exception on the value-axis path is also caught.

        Dependency pre-validation in ``_compute_latest_patch_signatures`` doesn't cover
        values, so the safety net lives at the ``max()`` call site. Patches
        ``DependencyVersion`` at the source module — that's the one ``extract_versions``
        imports — and uses a values-only matrix so the only ``DependencyVersion``
        call path is through ``extract_versions``. Regression for the asymmetric
        hedge that previously only protected the dependency axis.
        """
        matrix = ImageMatrix(
            values={"build": ["1.24.1", "1.24.2"]},
        )
        mocker.patch(
            "posit_bakery.config.dependencies.version.DependencyVersion",
            side_effect=RuntimeError("disk on fire"),
        )
        caplog.clear()
        with caplog.at_level("WARNING"):
            image_versions = matrix.to_image_versions()

        assert len(image_versions) == 2
        assert not any(iv.isLatestPatchCombination for iv in image_versions)
        warnings = [r for r in caplog.records if r.levelname == "WARNING" and "latestPatch" in r.message]
        assert len(warnings) == 1, f"Expected exactly one warning, got: {[r.message for r in warnings]}"
        message = warnings[0].message
        assert "unparseable" not in message.lower()
        assert "disk on fire" in message

    def test_to_image_versions_no_dependencies_marks_all_latest_patch(self):
        """A matrix with only ``values`` axes has no patch versions to compete on; every row qualifies."""
        matrix = ImageMatrix(
            values={"go_version": ["1.24", "1.25"]},
        )

        image_versions = matrix.to_image_versions()
        assert len(image_versions) == 2
        # No dependency versions means each (no-deps, value) group has one row → all latest-patch.
        assert all(iv.isLatestPatchCombination for iv in image_versions)

    def test_to_image_versions_values_only_groups_by_minor(self):
        """Version-like list values compete on patch within their minor — matching ``stripPatch``.

        Without this, two rows with values like ``1.24.1`` and ``1.24.2`` would both be flagged
        latest-patch but render the same stripped tag (``1.24``), colliding on push.
        """
        matrix = ImageMatrix(
            values={"go_version": ["1.24.1", "1.24.2", "1.25.0"]},
        )

        image_versions = matrix.to_image_versions()
        latest_patch_versions = [iv for iv in image_versions if iv.isLatestPatchCombination]
        # (1.24, *) collapses to one row — 1.24.2; (1.25, *) is its own group — 1.25.0.
        assert len(latest_patch_versions) == 2
        latest_values = {iv.values["go_version"] for iv in latest_patch_versions}
        assert latest_values == {"1.24.2", "1.25.0"}

    def test_to_image_versions_values_only_non_version_keeps_all(self):
        """Values without ``MAJOR.MINOR.PATCH`` substrings are untouched by ``stripPatch`` and
        therefore land in distinct groups, leaving each row eligible as latest-patch.
        """
        matrix = ImageMatrix(
            values={"flavor": ["alpha", "beta"]},
        )

        image_versions = matrix.to_image_versions()
        assert len(image_versions) == 2
        # "alpha" and "beta" have no patch component for stripPatch to collapse,
        # so the stripped group key for each is its own raw string → both latest-patch.
        assert all(iv.isLatestPatchCombination for iv in image_versions)

    def test_to_image_versions_metadata_bearing_dep_grouped_by_stripped_minor(self):
        """Pre-release / build metadata on dep versions survives ``stripPatch`` intact.

        Constraint resolution today never emits metadata-bearing strings (clean patches win
        in ``_filter_minor``), but an explicit ``dependencies:`` list can carry e.g.
        ``3.12.3-rc1``. Pin that the patch numeric is the only thing collapsed, so prerelease
        rows group with their own siblings rather than with clean-version rows. Guards
        against regex widenings that would eat the trailing ``-rc1``.
        """
        matrix = ImageMatrix(
            dependencies=[
                PythonDependencyVersions(
                    dependency="python",
                    versions=["3.12.3-rc1", "3.12.5-rc1", "3.12.5", "3.13.0"],
                ),
            ],
        )

        image_versions = matrix.to_image_versions()
        latest_patch_versions = [iv for iv in image_versions if iv.isLatestPatchCombination]

        # Three stripped groups: "python3.12-rc1" → 3.12.5-rc1 wins;
        # "python3.12" → 3.12.5; "python3.13" → 3.13.0.
        assert len(latest_patch_versions) == 3
        assert {iv.name for iv in latest_patch_versions} == {
            "python3.12.5-rc1",
            "python3.12.5",
            "python3.13.0",
        }

    def test_to_image_versions_multi_version_value_sorts_on_later_segment(self):
        """Values with multiple version-like segments must sort on the later segment when the
        earlier one ties, otherwise ``max()`` picks an arbitrary row and the ``LATEST_PATCH``
        tag can end up pointing at an older patch. Regression test for the single-segment
        sort key.
        """
        matrix = ImageMatrix(
            values={"build": ["go1.24-lib2.3.1", "go1.24-lib2.3.2", "go1.24-lib2.3.5"]},
        )

        image_versions = matrix.to_image_versions()
        latest_patch_versions = [iv for iv in image_versions if iv.isLatestPatchCombination]
        # All three strip to ``go1.24-lib2.3`` → one group, only the highest lib patch wins.
        assert len(latest_patch_versions) == 1
        assert latest_patch_versions[0].values["build"] == "go1.24-lib2.3.5"

    def test_to_image_versions_values_only_groups_four_segment_versions(self):
        """Four-segment versions must collapse fully to ``MAJOR.MINOR`` for grouping, then the
        highest-version row in the group wins. Regression for the old regex which collapsed
        ``1.2.3.4`` to ``1.2.4`` and split rows that share a minor into separate groups.
        """
        matrix = ImageMatrix(
            values={"build": ["1.2.3.4", "1.2.3.5", "1.2.5.0", "1.3.0.0"]},
        )

        image_versions = matrix.to_image_versions()
        latest_patch_versions = [iv for iv in image_versions if iv.isLatestPatchCombination]
        # All three 1.2.* rows share the ``1.2`` group; 1.3.0.0 is its own group.
        # Within ``1.2``, 1.2.5.0 outranks the 1.2.3.* rows.
        assert len(latest_patch_versions) == 2
        latest_values = {iv.values["build"] for iv in latest_patch_versions}
        assert latest_values == {"1.2.5.0", "1.3.0.0"}

    def test_to_image_versions_values_only_groups_prefixed_versions(self):
        """Prefixed version strings (e.g. ``go1.24.1``) that ``stripPatch`` collapses to the
        same form must land in the same group, even though they don't parse as a standalone
        ``DependencyVersion``. Otherwise the two rows would both be flagged latest-patch and
        emit the same stripped tag, racing on push.
        """
        matrix = ImageMatrix(
            values={"build": ["go1.24.1", "go1.24.2", "go1.25.0"]},
        )

        image_versions = matrix.to_image_versions()
        latest_patch_versions = [iv for iv in image_versions if iv.isLatestPatchCombination]
        # (go1.24, *) collapses to one row — go1.24.2; (go1.25, *) is its own group — go1.25.0.
        assert len(latest_patch_versions) == 2
        latest_values = {iv.values["build"] for iv in latest_patch_versions}
        assert latest_values == {"go1.24.2", "go1.25.0"}

    def test_check_duplicate_dependency_constraints(self):
        """Test that duplicate dependency constraints raise error."""
        with pytest.raises(
            ValidationError,
            match="Duplicate dependency constraints found in image matrix",
        ):
            ImageMatrix(
                values={"go_version": ["1.24", "1.25"]},
                dependencyConstraints=[
                    {
                        "dependency": "python",
                        "constraint": {"latest": True, "count": 2},
                    },
                    {
                        "dependency": "python",  # Duplicate
                        "constraint": {"latest": True, "count": 3},
                    },
                ],
            )

    def test_generate_template_values_with_variant_and_os(self):
        """Test generate_template_values includes variant and OS info."""
        mock_config_parent = MagicMock(spec=BakeryConfigDocument)
        mock_config_parent.path = Path("/tmp/path")

        mock_image_parent = MagicMock(spec=Image)
        mock_image_parent.name = "test-image"
        mock_image_parent.displayName = "Test Image"
        mock_image_parent.path = Path("/tmp/path/test-image")
        mock_image_parent.parent = mock_config_parent

        matrix = ImageMatrix(
            values={"go_version": ["1.24"]},
            os=[{"name": "Ubuntu 24.04", "primary": True}],
            parent=mock_image_parent,
        )

        variant = ImageVariant(name="Standard", extension="std", primary=True)

        values = matrix.generate_template_values(variant, matrix.os[0])

        assert values["Image"]["Name"] == "test-image"
        assert values["Image"]["DisplayName"] == "Test Image"
        assert values["Image"]["Variant"] == "Standard"
        assert values["Image"]["OS"]["Name"] == "ubuntu"
        assert values["Image"]["OS"]["Family"] == "debian"

    def test_generate_template_values_without_variant_or_os(self):
        """Test generate_template_values without variant and OS."""
        mock_config_parent = MagicMock(spec=BakeryConfigDocument)
        mock_config_parent.path = Path("/tmp/path")

        mock_image_parent = MagicMock(spec=Image)
        mock_image_parent.name = "test-image"
        mock_image_parent.displayName = "Test Image"
        mock_image_parent.path = Path("/tmp/path/test-image")
        mock_image_parent.parent = mock_config_parent

        matrix = ImageMatrix(
            values={"go_version": ["1.24"]},
            parent=mock_image_parent,
        )

        values = matrix.generate_template_values()

        assert values["Image"]["Name"] == "test-image"
        assert "Variant" not in values["Image"]
        assert "OS" not in values["Image"]

    def test_render_files_creates_directory(self, tmp_path):
        """Test that render_files creates the matrix directory."""
        # Create minimal template structure
        image_dir = tmp_path / "test-image"
        template_dir = image_dir / "template"
        template_dir.mkdir(parents=True)

        # Create a simple template that doesn't require Image.Version
        simple_template = template_dir / "simple.txt.jinja2"
        simple_template.write_text("Image: {{ Image.Name }}\n")

        mock_config_parent = MagicMock(spec=BakeryConfigDocument)
        mock_config_parent.path = tmp_path

        mock_image_parent = MagicMock(spec=Image)
        mock_image_parent.name = "test-image"
        mock_image_parent.displayName = "Test Image"
        mock_image_parent.path = image_dir
        mock_image_parent.template_path = template_dir
        mock_image_parent.parent = mock_config_parent

        matrix = ImageMatrix(
            parent=mock_image_parent,
            values={"go_version": ["1.24"]},
        )

        matrix.render_files()

        expected_path = image_dir / "matrix"
        assert expected_path.exists() and expected_path.is_dir()
        assert (expected_path / "simple.txt").is_file()
        content = (expected_path / "simple.txt").read_text()
        assert "Image: test-image" in content

    def test_render_files_copies_non_template_files(self, tmp_path):
        """Test that render_files copies non-template files verbatim without Jinja2 processing."""
        # Create minimal template structure
        image_dir = tmp_path / "test-image"
        template_dir = image_dir / "template"
        template_dir.mkdir(parents=True)

        # Create a Jinja2 template
        jinja_template = template_dir / "config.txt.jinja2"
        jinja_template.write_text("Image: {{ Image.Name }}\n")

        # Create a non-template file that should be copied verbatim
        static_file = template_dir / "static_file.txt"
        static_file.write_text("This is static.\n{{ Image.Name }} should appear literally.\n")

        # Create a nested non-template file
        scripts_dir = template_dir / "scripts"
        scripts_dir.mkdir()
        script_file = scripts_dir / "setup.sh"
        script_file.write_text("#!/bin/bash\necho '{{ Image.Name }}'\n")

        mock_config_parent = MagicMock(spec=BakeryConfigDocument)
        mock_config_parent.path = tmp_path

        mock_image_parent = MagicMock(spec=Image)
        mock_image_parent.name = "test-image"
        mock_image_parent.displayName = "Test Image"
        mock_image_parent.path = image_dir
        mock_image_parent.template_path = template_dir
        mock_image_parent.parent = mock_config_parent

        matrix = ImageMatrix(
            parent=mock_image_parent,
            values={"go_version": ["1.24"]},
        )

        matrix.render_files()

        expected_path = image_dir / "matrix"

        # Verify Jinja2 template was rendered
        rendered_config = expected_path / "config.txt"
        assert rendered_config.is_file()
        assert "Image: test-image" in rendered_config.read_text()

        # Verify static file was copied verbatim (Jinja2 syntax preserved)
        copied_static = expected_path / "static_file.txt"
        assert copied_static.is_file()
        content = copied_static.read_text()
        assert "{{ Image.Name }}" in content  # Should be literal, not rendered

        # Verify nested script was copied with directory structure preserved
        copied_script = expected_path / "scripts" / "setup.sh"
        assert copied_script.is_file()
        script_content = copied_script.read_text()
        assert "{{ Image.Name }}" in script_content  # Should be literal
        assert "#!/bin/bash" in script_content

    def test_latest_matrix_target_emits_latest_tag(self, patch_requests_get):
        """Integration: latest matrix row + primary OS + no variants emits 'latest' tag."""
        # Minimal Image with a matrix; tagPatterns defaults to default_matrix_tag_patterns()
        image = Image(
            name="content",
            matrix={
                "namePattern": "python{{ Dependencies.python }}",
                "dependencies": [
                    {"dependency": "python", "versions": ["3.11.5", "3.12.3"]},
                ],
                "os": [
                    {"name": "Ubuntu 24.04", "primary": True},
                ],
            },
        )

        # The Image needs a parent (BakeryConfigDocument) for path resolution in
        # ImageTarget. A mock with a valid path is sufficient for tag rendering.
        mock_config_parent = MagicMock(spec=BakeryConfigDocument)
        mock_config_parent.path = Path("/tmp/path")
        mock_config_parent.registries = []
        image.parent = mock_config_parent

        repo = Repository(url="https://example.com/repo", vendor="Example", maintainer="dev <dev@example.com>")
        image_versions = image.matrix.to_image_versions()
        latest_iv = next(iv for iv in image_versions if iv.latest)
        primary_os = latest_iv.os[0]

        target = ImageTarget.new_image_target(
            repository=repo,
            image_version=latest_iv,
            image_variant=None,
            image_os=primary_os,
        )

        suffixes = set(target.tag_suffixes)
        # Latest + primary OS + (no variant -> primary by default) yields the bare 'latest' tag.
        assert "latest" in suffixes
        # Existing matrix tag still emitted.
        assert "python3.12.3" in suffixes

    def test_latest_patch_matrix_target_emits_minor_tag(self, patch_requests_get):
        """End-to-end: a non-latest row that IS latest-patch emits the stripped minor tag.

        Pins the full chain isLatestPatchCombination → filter retains LATEST_PATCH
        patterns → tag renders. Picks 3.11.10 (highest patch in the 3.11 minor group)
        rather than 3.12.3 (overall latest) so the assertion isn't satisfied accidentally
        by the LATEST-filtered patterns.
        """
        image = Image(
            name="content",
            matrix={
                "namePattern": "python{{ Dependencies.python }}",
                "dependencies": [
                    {"dependency": "python", "versions": ["3.11.5", "3.11.10", "3.12.3"]},
                ],
                "os": [
                    {"name": "Ubuntu 24.04", "primary": True},
                ],
            },
        )

        mock_config_parent = MagicMock(spec=BakeryConfigDocument)
        mock_config_parent.path = Path("/tmp/path")
        mock_config_parent.registries = []
        image.parent = mock_config_parent

        repo = Repository(url="https://example.com/repo", vendor="Example", maintainer="dev <dev@example.com>")
        image_versions = image.matrix.to_image_versions()
        latest_patch_iv = next(
            iv
            for iv in image_versions
            if iv.isLatestPatchCombination and not iv.latest and iv.dependencies[0].versions[0] == "3.11.10"
        )
        primary_os = latest_patch_iv.os[0]

        target = ImageTarget.new_image_target(
            repository=repo,
            image_version=latest_patch_iv,
            image_variant=None,
            image_os=primary_os,
        )

        assert "python3.11" in set(target.tag_suffixes)

    def test_render_files_preserves_template_file_mode(self, tmp_path):
        """Test that matrix render_files propagates the template file mode to rendered output."""
        image_dir = tmp_path / "test-image"
        template_dir = image_dir / "template"
        scripts_dir = template_dir / "scripts"
        scripts_dir.mkdir(parents=True)

        # Executable Jinja2 template: rendered output should inherit the exec bit.
        exec_tpl = scripts_dir / "startup.sh.jinja2"
        exec_tpl.write_text("#!/bin/bash\necho {{ Image.Name }}\n")
        exec_tpl.chmod(0o755)

        # Non-executable Jinja2 template: rendered output should stay 0o644.
        plain_tpl = scripts_dir / "config.sh.jinja2"
        plain_tpl.write_text("# config for {{ Image.Name }}\n")
        plain_tpl.chmod(0o644)

        mock_config_parent = MagicMock(spec=BakeryConfigDocument)
        mock_config_parent.path = tmp_path

        mock_image_parent = MagicMock(spec=Image)
        mock_image_parent.name = "test-image"
        mock_image_parent.displayName = "Test Image"
        mock_image_parent.path = image_dir
        mock_image_parent.template_path = template_dir
        mock_image_parent.parent = mock_config_parent

        matrix = ImageMatrix(
            parent=mock_image_parent,
            values={"go_version": ["1.24"]},
        )

        matrix.render_files()

        expected_path = image_dir / "matrix"
        exec_out = expected_path / "scripts" / "startup.sh"
        plain_out = expected_path / "scripts" / "config.sh"
        assert exec_out.stat().st_mode & stat.S_IXUSR, "executable template should render to executable file"
        assert not (plain_out.stat().st_mode & stat.S_IXUSR), "non-executable template should stay non-executable"


class TestLatestCombination:
    def test_single_dependency_returns_max_version(self):
        matrix = ImageMatrix(
            dependencies=[
                PythonDependencyVersions(dependency="python", versions=["3.11.5", "3.12.3", "3.10.14"]),
            ],
        )
        assert matrix.latest_combination == {"python": "3.12.3"}

    def test_multiple_dependencies_picks_max_per_axis(self):
        matrix = ImageMatrix(
            dependencies=[
                PythonDependencyVersions(dependency="python", versions=["3.11.5", "3.12.3"]),
                RDependencyVersions(dependency="R", versions=["4.4.1", "4.3.3"]),
            ],
        )
        assert matrix.latest_combination == {"python": "3.12.3", "R": "4.4.1"}

    def test_dependency_constraints_resolve_then_pick_max(self, patch_requests_get):
        matrix = ImageMatrix(
            dependencyConstraints=[
                PythonDependencyConstraint(
                    dependency="python",
                    constraint={"latest": True, "count": 2},
                ),
            ],
        )
        result = matrix.latest_combination
        assert result is not None
        assert "python" in result
        # Highest of the two resolved versions, original-string from the resolved list
        assert result["python"] == matrix.resolved_dependencies[0].versions[0]

    def test_list_values_included_under_value_namespace(self):
        matrix = ImageMatrix(
            values={"go_version": ["1.24", "1.25.1"]},
        )
        assert matrix.latest_combination == {"value:go_version": "1.25.1"}

    def test_scalar_values_not_in_returned_dict(self):
        matrix = ImageMatrix(
            dependencies=[PythonDependencyVersions(dependency="python", versions=["3.11.5", "3.12.3"])],
            values={"pro_drivers_version": "2025.07.0"},
        )
        result = matrix.latest_combination
        assert result == {"python": "3.12.3"}
        assert "value:pro_drivers_version" not in result

    def test_dependencies_and_list_values_combined(self):
        matrix = ImageMatrix(
            dependencies=[
                PythonDependencyVersions(dependency="python", versions=["3.11.5", "3.12.3"]),
            ],
            values={
                "go_version": ["1.24", "1.25.1"],
                "pro_drivers_version": "2025.07.0",
            },
        )
        assert matrix.latest_combination == {
            "python": "3.12.3",
            "value:go_version": "1.25.1",
        }

    def test_preserves_original_version_string(self):
        # Verify we record the candidate string, not packaging.Version's normalized form.
        matrix = ImageMatrix(
            dependencies=[PythonDependencyVersions(dependency="python", versions=["3.12", "3.11.5"])],
        )
        # "3.12" should be picked; result should preserve "3.12" rather than "3.12.0"
        result = matrix.latest_combination
        assert result == {"python": "3.12"}

    def test_unparseable_list_value_returns_none_and_warns(self, caplog):
        matrix = ImageMatrix(
            dependencies=[PythonDependencyVersions(dependency="python", versions=["3.11.5"])],
            values={"flavor": ["alpha", "beta"]},
        )
        # Discard construction-time warnings (e.g., missing OS) so we only assert
        # on warnings emitted by the latest_combination property itself.
        caplog.clear()
        with caplog.at_level("WARNING"):
            result = matrix.latest_combination
        assert result is None
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1, f"Expected exactly one warning, got: {[r.message for r in warnings]}"
        assert "value:flavor" in warnings[0].message
        # Iteration is in-order; the first unparseable candidate ("alpha") is reported.
        assert "alpha" in warnings[0].message

    def test_unparseable_dependency_version_returns_none_and_warns(self, caplog):
        # Build via dict so pydantic discriminator accepts arbitrary version strings.
        matrix = ImageMatrix.model_validate(
            {
                "dependencies": [
                    {"dependency": "python", "versions": ["3.12.3", "not-a-version"]},
                ],
            }
        )
        # Discard construction-time warnings (e.g., missing OS) so we only assert
        # on warnings emitted by the latest_combination property itself.
        caplog.clear()
        with caplog.at_level("WARNING"):
            result = matrix.latest_combination
        assert result is None
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1, f"Expected exactly one warning, got: {[r.message for r in warnings]}"
        assert "python" in warnings[0].message
        assert "not-a-version" in warnings[0].message

    def test_first_failing_axis_short_circuits(self, caplog):
        # Two unparseable axes: only the first one encountered should produce a warning.
        matrix = ImageMatrix(
            dependencies=[PythonDependencyVersions(dependency="python", versions=["3.12.3"])],
            values={
                "first": ["x", "y"],
                "second": ["a", "b"],
            },
        )
        # Discard construction-time warnings (e.g., missing OS) so we only assert
        # on warnings emitted by the latest_combination property itself.
        caplog.clear()
        with caplog.at_level("WARNING"):
            result = matrix.latest_combination
        assert result is None
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1, f"Expected exactly one warning, got: {[r.message for r in warnings]}"
        assert "value:first" in warnings[0].message
        assert "value:second" not in warnings[0].message

    def test_non_parsing_exception_returns_none_with_distinct_warning(self, caplog, mocker):
        """A non-InvalidVersion exception during construction should not be reported as a parse failure."""
        matrix = ImageMatrix(
            dependencies=[PythonDependencyVersions(dependency="python", versions=["3.12.3"])],
        )
        mocker.patch(
            "posit_bakery.config.image.matrix.DependencyVersion",
            side_effect=RuntimeError("disk on fire"),
        )
        caplog.clear()
        with caplog.at_level("WARNING"):
            result = matrix.latest_combination
        assert result is None
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1, f"Expected exactly one warning, got: {[r.message for r in warnings]}"
        message = warnings[0].message
        # Should not falsely claim the version is unparseable.
        assert "unparseable" not in message.lower()
        # Should still surface the axis, candidate, and underlying error.
        assert "python" in message
        assert "3.12.3" in message
        assert "disk on fire" in message

    def test_empty_list_value_returns_none_and_warns(self, caplog):
        """An empty list-typed value has no candidates; latest is undeterminable."""
        matrix = ImageMatrix(
            dependencies=[PythonDependencyVersions(dependency="python", versions=["3.12.3"])],
            values={"flavor": []},
        )
        caplog.clear()
        with caplog.at_level("WARNING"):
            result = matrix.latest_combination
        assert result is None
        warnings = [r for r in caplog.records if r.levelname == "WARNING"]
        assert len(warnings) == 1, f"Expected exactly one warning, got: {[r.message for r in warnings]}"
        message = warnings[0].message
        assert "value:flavor" in message
        # Should not be reported as a parse failure — the list is empty, not malformed.
        assert "unparseable" not in message.lower()

    def test_resolved_dependencies_is_cached(self, patch_requests_get):
        """Repeated reads should reuse the resolved list to avoid re-resolving constraints.

        Constraint resolution (e.g., for Python) hits the network, so callers that
        access ``resolved_dependencies`` multiple times — directly or via
        ``latest_combination`` and ``to_image_versions`` — should hit the cache.
        """
        matrix = ImageMatrix(
            dependencyConstraints=[
                PythonDependencyConstraint(
                    dependency="python",
                    constraint={"latest": True, "count": 1},
                ),
            ],
        )

        first = matrix.resolved_dependencies
        second = matrix.resolved_dependencies

        # Same object reference proves the result was cached, not recomputed.
        assert first is second

    def test_resolved_dependencies_cache_invalidates_on_assignment(self, patch_requests_get):
        """Mutating dependency fields should invalidate the cache so callers see fresh data."""
        matrix = ImageMatrix(
            dependencyConstraints=[
                PythonDependencyConstraint(
                    dependency="python",
                    constraint={"latest": True, "count": 1},
                ),
            ],
        )

        before = matrix.resolved_dependencies
        assert len(before) == 1

        # Replace the constraints entirely; the cached list must not be reused.
        matrix.dependencyConstraints = [
            PythonDependencyConstraint(
                dependency="python",
                constraint={"latest": True, "count": 2},
            ),
            RDependencyConstraint(
                dependency="R",
                constraint={"latest": True, "count": 1},
            ),
        ]

        after = matrix.resolved_dependencies
        assert after is not before
        assert {dv.dependency for dv in after} == {"python", "R"}
