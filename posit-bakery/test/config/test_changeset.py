import subprocess
import textwrap
import types
from pathlib import Path

import pytest

from posit_bakery.config import BakeryConfig
from posit_bakery.config.changeset import (
    classify_bakery_yaml_diff,
    classify_changes,
    git_changed_files,
    git_show_file,
    ImageChangeSet,
    MatrixSelection,
)
from posit_bakery.cli.ci import _version_selected


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True)


@pytest.fixture
def temp_git_repo(tmp_path: Path) -> Path:
    repo = tmp_path / "repo"
    repo.mkdir()
    _git(repo, "init", "-q", "-b", "main")
    _git(repo, "config", "user.email", "t@example.com")
    _git(repo, "config", "user.name", "Test")
    (repo / "base.txt").write_text("base\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "base")
    _git(repo, "checkout", "-q", "-b", "feature")
    (repo / "connect" / "2026.05").mkdir(parents=True)
    (repo / "connect" / "2026.05" / "Containerfile").write_text("FROM scratch\n")
    _git(repo, "add", "-A")
    _git(repo, "commit", "-q", "-m", "change")
    return repo


def test_git_changed_files_lists_paths_against_merge_base(temp_git_repo: Path):
    changed = git_changed_files(temp_git_repo, "main")
    assert "connect/2026.05/Containerfile" in changed
    assert "base.txt" not in changed


def test_git_changed_files_returns_posix_relative_paths(temp_git_repo: Path):
    changed = git_changed_files(temp_git_repo, "main")
    assert all(not c.startswith("/") for c in changed)
    assert all("\\" not in c for c in changed)


@pytest.fixture
def changeset_config(resource_path) -> BakeryConfig:
    return BakeryConfig(resource_path / "changeset" / "bakery.yaml")


def test_markdown_changes_are_ignored(changeset_config):
    sel = classify_changes(changeset_config, ["README.md", "app/README.md", "app/2.0.0/notes.md"])
    assert sel.full is False
    assert sel.images == {}


def test_bakery_yaml_change_forces_full(changeset_config):
    sel = classify_changes(changeset_config, ["bakery.yaml"])
    assert sel.full is True


def test_workflow_change_forces_full(changeset_config):
    sel = classify_changes(changeset_config, [".github/workflows/production.yml"])
    assert sel.full is True


def test_meta_files_are_ignored(changeset_config):
    sel = classify_changes(changeset_config, [".gitignore", ".idea/x.xml", ".github/ISSUE_TEMPLATE/bug.yml"])
    assert sel.full is False
    assert sel.images == {}


def test_version_dir_change_selects_that_version(changeset_config):
    sel = classify_changes(changeset_config, ["app/2.0.0/Containerfile.ubuntu2404.std"])
    assert sel.full is False
    assert set(sel.images.keys()) == {"app"}
    cs = sel.images["app"]
    assert cs.versions == {"2.0.0"}
    assert cs.include_dev is False
    assert cs.include_all_release is False


def test_template_change_selects_dev_versions(changeset_config):
    sel = classify_changes(changeset_config, ["app/template/Containerfile.ubuntu2404.jinja2"])
    assert set(sel.images.keys()) == {"app"}
    cs = sel.images["app"]
    assert cs.include_dev is True
    assert cs.versions == set()
    assert cs.include_all_release is False


def test_version_and_template_change_unions(changeset_config):
    sel = classify_changes(
        changeset_config,
        ["app/1.0.0/scripts/startup.sh", "app/template/deps/packages.txt.jinja2"],
    )
    cs = sel.images["app"]
    assert cs.versions == {"1.0.0"}
    assert cs.include_dev is True


def test_image_root_change_fails_safe_to_all_release(changeset_config):
    sel = classify_changes(changeset_config, ["app/some-shared-file.sh"])
    cs = sel.images["app"]
    assert cs.include_all_release is True


def test_matrix_image_change_selects_latest_and_dev(changeset_config):
    # content has a matrix but no declared dev versions -> latest slice only.
    sel = classify_changes(changeset_config, ["content/template/Containerfile.ubuntu2404.jinja2"])
    cs = sel.images["content"]
    assert cs.include_matrix_latest is True
    assert cs.include_dev is False


def test_unattributable_path_fails_safe_to_full(changeset_config):
    sel = classify_changes(changeset_config, ["scripts/shared-tool.sh"])
    assert sel.full is True


def _fake_ver(**kwargs) -> types.SimpleNamespace:
    """Create a minimal fake version object for _version_selected tests."""
    defaults = {
        "isDevelopmentVersion": False,
        "isMatrixVersion": False,
        "latest": False,
        "name": "1.0.0",
    }
    defaults.update(kwargs)
    return types.SimpleNamespace(**defaults)


class TestVersionSelected:
    """Unit tests for the _version_selected helper in posit_bakery.cli.ci."""

    def test_dev_version_included_when_include_dev_true(self):
        ver = _fake_ver(isDevelopmentVersion=True)
        cs = ImageChangeSet(include_dev=True)
        assert _version_selected(ver, cs) is True

    def test_dev_version_excluded_when_include_dev_false(self):
        ver = _fake_ver(isDevelopmentVersion=True)
        cs = ImageChangeSet(include_dev=False)
        assert _version_selected(ver, cs) is False

    def test_matrix_latest_version_included_when_flag_and_latest(self):
        ver = _fake_ver(isMatrixVersion=True, latest=True)
        cs = ImageChangeSet(include_matrix_latest=True)
        assert _version_selected(ver, cs) is True

    def test_matrix_non_latest_version_excluded_even_when_flag(self):
        ver = _fake_ver(isMatrixVersion=True, latest=False)
        cs = ImageChangeSet(include_matrix_latest=True)
        assert _version_selected(ver, cs) is False

    def test_matrix_latest_version_excluded_when_flag_false(self):
        ver = _fake_ver(isMatrixVersion=True, latest=True)
        cs = ImageChangeSet(include_matrix_latest=False)
        assert _version_selected(ver, cs) is False

    def test_release_version_included_by_name(self):
        ver = _fake_ver(name="2.0.0")
        cs = ImageChangeSet(versions={"2.0.0"})
        assert _version_selected(ver, cs) is True

    def test_release_version_excluded_when_not_in_set(self):
        ver = _fake_ver(name="1.0.0")
        cs = ImageChangeSet(versions={"2.0.0"})
        assert _version_selected(ver, cs) is False

    def test_release_version_included_by_include_all_release(self):
        ver = _fake_ver(name="1.0.0")
        cs = ImageChangeSet(include_all_release=True)
        assert _version_selected(ver, cs) is True


def test_git_show_file_returns_content_at_ref(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "bakery.yaml").write_text("images: []\n")
    subprocess.run(["git", "add", "bakery.yaml"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=tmp_path, check=True, capture_output=True)

    content = git_show_file(tmp_path, "HEAD", "bakery.yaml")

    assert content == "images: []\n"


def test_git_show_file_raises_on_missing_path(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True, capture_output=True)
    (tmp_path / "placeholder.txt").write_text("x")
    subprocess.run(["git", "add", "placeholder.txt"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=tmp_path, check=True, capture_output=True)

    with pytest.raises(subprocess.CalledProcessError):
        git_show_file(tmp_path, "HEAD", "bakery.yaml")


class TestClassifyBakeryYamlDiff:
    """classify_bakery_yaml_diff: structural diff between two bakery.yaml texts."""

    def test_version_added_narrows_to_that_version(self):
        old = """
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
"""
        new = """
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
      - name: "2026.07.0"
        latest: true
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert selection.images["workbench"].versions == {"2026.07.0"}
        assert not selection.images["workbench"].include_all_release

    def test_version_removed_produces_no_signal(self):
        old = """
images:
  - name: workbench
    versions:
      - name: "2026.05.0"
      - name: "2026.06.0"
        latest: true
"""
        new = """
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert "workbench" not in selection.images

    def test_latest_moving_narrows_only_to_the_gaining_version(self):
        old = """
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
      - name: "2026.07.0"
"""
        new = """
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
      - name: "2026.07.0"
        latest: true
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert selection.images["workbench"].versions == {"2026.07.0"}

    def test_other_field_change_falls_back_to_include_all_release(self):
        old = """
images:
  - name: workbench
    variants: [std]
    versions:
      - name: "2026.06.0"
        latest: true
"""
        new = """
images:
  - name: workbench
    variants: [std, min]
    versions:
      - name: "2026.06.0"
        latest: true
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert selection.images["workbench"].include_all_release

    @staticmethod
    def _workbench_yaml(*, count: int = 1, dev: bool = True, extra_version: bool = False) -> str:
        """A non-matrix image modeled on images-workbench' bakery.yaml."""
        dev_block = textwrap.dedent("""\
            devVersions:
              - sourceType: stream
                product: workbench
                channel: daily
                os:
                  - name: Ubuntu 24.04
                    primary: true
        """)
        extra = '  - name: "2026.07.0"\n' if extra_version else ""
        return (
            "images:\n"
            "  - name: workbench\n"
            + textwrap.indent(
                textwrap.dedent(f"""\
                    dependencyConstraints:
                      - dependency: R
                        constraint:
                          latest: true
                          count: {count}
                """),
                "    ",
            )
            + (textwrap.indent(dev_block, "    ") if dev else "")
            + "    versions:\n"
            + '      - name: "2026.06.0"\n'
            + "        latest: true\n"
            + textwrap.indent(extra, "    ")
        )

    def test_image_dependency_constraints_change_includes_dev_when_declared(self):
        selection = classify_bakery_yaml_diff(self._workbench_yaml(count=1), self._workbench_yaml(count=2))

        cs = selection.images["workbench"]
        assert cs.include_all_release
        assert cs.include_dev

    def test_image_dependency_constraints_change_skips_dev_when_not_declared(self):
        selection = classify_bakery_yaml_diff(
            self._workbench_yaml(count=1, dev=False), self._workbench_yaml(count=2, dev=False)
        )

        cs = selection.images["workbench"]
        assert cs.include_all_release
        assert not cs.include_dev

    @pytest.mark.parametrize("old_dev, new_dev", [(False, True), (True, False)])
    def test_adding_or_removing_dev_versions_includes_dev(self, old_dev, new_dev):
        selection = classify_bakery_yaml_diff(self._workbench_yaml(dev=old_dev), self._workbench_yaml(dev=new_dev))

        assert selection.images["workbench"].include_dev

    def test_version_only_change_does_not_include_dev(self):
        selection = classify_bakery_yaml_diff(self._workbench_yaml(), self._workbench_yaml(extra_version=True))

        cs = selection.images["workbench"]
        assert cs.versions == {"2026.07.0"}
        assert not cs.include_dev

    def test_mixed_version_and_other_field_change_falls_back_to_include_all_release(self):
        old = """
images:
  - name: workbench
    variants: [std]
    versions:
      - name: "2026.06.0"
        latest: true
"""
        new = """
images:
  - name: workbench
    variants: [std, min]
    versions:
      - name: "2026.06.0"
      - name: "2026.07.0"
        latest: true
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        cs = selection.images["workbench"]
        assert cs.include_all_release
        assert "2026.07.0" not in cs.versions

    def test_image_added_produces_no_signal(self):
        old = """
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
"""
        new = """
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
  - name: workbench-session-init
    versions:
      - name: "2026.07.0"
        latest: true
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert selection.images == {}

    def test_image_removed_produces_no_signal(self):
        old = """
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
  - name: old-image
    versions:
      - name: "1.0.0"
        latest: true
"""
        new = """
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert selection.images == {}

    def test_top_level_key_change_fails_safe_to_full(self):
        old = """
registries:
  - name: ghcr
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
"""
        new = """
registries:
  - name: ghcr
  - name: dockerhub
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert selection.full

    def test_unparseable_old_content_fails_safe_to_full(self):
        selection = classify_bakery_yaml_diff("images: [unterminated", "images: []\n")

        assert selection.full

    def test_old_content_not_shaped_as_expected_fails_safe_to_full(self):
        selection = classify_bakery_yaml_diff("just a string, not a mapping\n", "images: []\n")

        assert selection.full

    def test_matrix_dependency_value_added_sets_include_matrix_latest(self):
        old = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - dependency: python
          versions: ["3.12.1", "3.13.0"]
"""
        new = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - dependency: python
          versions: ["3.12.1", "3.13.0", "3.14.0"]
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert selection.images["connect-content"].include_matrix_latest

    def test_matrix_dependency_value_removed_only_produces_no_signal(self):
        old = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - dependency: python
          versions: ["3.12.1", "3.13.0"]
"""
        new = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - dependency: python
          versions: ["3.13.0"]
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert "connect-content" not in selection.images

    def test_matrix_dependency_build_arg_name_change_sets_include_matrix_latest(self):
        old = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - dependency: python
          versions: ["3.12.1"]
"""
        new = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - dependency: python
          versions: ["3.12.1"]
          buildArgName: PY_VER
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert selection.images["connect-content"].include_matrix_latest

    def test_matrix_whole_dependency_axis_added_sets_include_matrix_latest(self):
        old = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - dependency: python
          versions: ["3.12.1"]
"""
        new = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - dependency: python
          versions: ["3.12.1"]
        - dependency: r
          versions: ["4.5.0"]
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert selection.images["connect-content"].include_matrix_latest

    def test_matrix_whole_dependency_axis_removed_sets_include_matrix_latest(self):
        old = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - dependency: python
          versions: ["3.12.1"]
        - dependency: r
          versions: ["4.5.0"]
"""
        new = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - dependency: python
          versions: ["3.12.1"]
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert selection.images["connect-content"].include_matrix_latest

    def test_matrix_dependency_constraint_change_sets_include_matrix_latest(self):
        old = """
images:
  - name: connect-content
    matrix:
      dependencyConstraints:
        - dependency: python
          constraint: ">=3.12,<3.14"
"""
        new = """
images:
  - name: connect-content
    matrix:
      dependencyConstraints:
        - dependency: python
          constraint: ">=3.12,<3.15"
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert selection.images["connect-content"].include_matrix_latest

    def test_matrix_other_field_change_sets_include_matrix_latest(self):
        old = """
images:
  - name: connect-content
    matrix:
      namePattern: "R{r}-py{python}"
      dependencies:
        - dependency: python
          versions: ["3.12.1"]
"""
        new = """
images:
  - name: connect-content
    matrix:
      namePattern: "r{r}-python{python}"
      dependencies:
        - dependency: python
          versions: ["3.12.1"]
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert not selection.full
        assert selection.images["connect-content"].include_matrix_latest

    def test_malformed_image_entry_fails_safe_to_full(self):
        old = """
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
"""
        new = """
images:
  - just-a-string-not-a-dict
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert selection.full

    def test_version_entry_with_non_string_name_fails_safe_to_full(self):
        old = """
images:
  - name: workbench
    versions:
      - name: "2026.06.0"
        latest: true
"""
        new = """
images:
  - name: workbench
    versions:
      - name: 4.0
        latest: true
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert selection.full

    def test_matrix_dependency_entry_missing_dependency_key_fails_safe_to_full(self):
        old = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - dependency: python
          versions: ["3.12.1"]
"""
        new = """
images:
  - name: connect-content
    matrix:
      dependencies:
        - versions: ["3.12.1", "3.13.0"]
"""
        selection = classify_bakery_yaml_diff(old, new)

        assert selection.full


class TestClassifyChangesBakeryYamlIntegration:
    """classify_changes must merge an already-computed bakery_yaml_selection
    when given one, and keep today's unconditional full-fail-safe when it
    isn't given one."""

    def test_bakery_yaml_change_without_selection_still_fails_safe(self, changeset_config):
        selection = classify_changes(changeset_config, ["bakery.yaml"])
        assert selection.full

    def test_bakery_yaml_change_with_selection_merges_it_in(self, changeset_config):
        current_text = changeset_config.config_file.read_text()
        old_text = current_text  # identical -> diff finds no changed images.
        bakery_yaml_selection = classify_bakery_yaml_diff(old_text, current_text)

        selection = classify_changes(changeset_config, ["bakery.yaml"], bakery_yaml_selection=bakery_yaml_selection)

        assert selection == bakery_yaml_selection

    def test_workflows_change_still_always_fails_safe_even_with_a_selection(self, changeset_config):
        bakery_yaml_selection = classify_bakery_yaml_diff("images: []\n", "images: []\n")

        selection = classify_changes(
            changeset_config, [".github/workflows/ci.yml"], bakery_yaml_selection=bakery_yaml_selection
        )

        assert selection.full

    def test_bakery_yaml_selection_merges_with_other_changed_files_for_the_same_image(self, changeset_config):
        """One version comes from a file-path change, the other from
        bakery_yaml_selection -- both must survive the merge regardless of
        which order the changed files are processed in."""
        bakery_yaml_selection = MatrixSelection(images={"app": ImageChangeSet(versions={"1.0.0"})})

        selection = classify_changes(
            changeset_config,
            ["app/2.0.0/Containerfile.ubuntu2404.std", "bakery.yaml"],
            bakery_yaml_selection=bakery_yaml_selection,
        )

        assert selection.images["app"].versions == {"1.0.0", "2.0.0"}
