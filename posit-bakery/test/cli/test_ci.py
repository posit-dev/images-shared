import json
import logging
import re
import subprocess
from unittest.mock import MagicMock

import pytest
from pytest_bdd import scenarios, then, parsers, given

from posit_bakery.cli.ci import _resolve_changed_files, _resolve_base_bakery_yaml
from posit_bakery.config.config import version_matches
from posit_bakery.config.image.version import ImageVersion


scenarios(
    "cli/ci/matrix.feature",
    "cli/ci/merge.feature",
)


@then(parsers.parse("the matrix matches testdata {testdata_file}"))
def check_matrix_output(bakery_command, ci_testdata, testdata_file):
    testdata_file = ci_testdata / testdata_file
    expected_matrix = json.loads(testdata_file.read_text().strip())
    actual_matrix = json.loads(bakery_command.result.stdout.strip())
    assert actual_matrix == expected_matrix


@given(parsers.parse("with changed files in {filename}:"))
def write_changed_files_to_context(bakery_command, filename, datatable):
    changed_file_path = bakery_command.context / filename
    lines = [row[0] for row in datatable]
    changed_file_path.write_text("\n".join(lines) + "\n")
    bakery_command.add_args(["--changed-files-from", str(changed_file_path)])


@given(parsers.parse("with testdata {testdata_path} copied to context"))
def copy_ci_testdata_to_context(bakery_command, ci_testdata, testdata_path):
    testdata_source = ci_testdata / testdata_path
    if testdata_source.is_dir():
        for item in testdata_source.glob("**/*"):
            if item.is_file():
                relative_path = item.relative_to(testdata_source)
                target_path = bakery_command.context / relative_path
                target_path.parent.mkdir(parents=True, exist_ok=True)
                target_path.write_bytes(item.read_bytes())
    else:
        target_path = bakery_command.context / testdata_source.name
        target_path.write_bytes(testdata_source.read_bytes())


@given("with image target merge method patched", target_fixture="ci_patched_merge_method_calls")
def patch_image_target_merge_method(mocker):
    calls = []

    # Track calls to OrasIndexCreateWorkflow and OrasIndexCopyWorkflow
    class MockOrasIndexCreateWorkflow:
        def __init__(self, oras_bin, image_target, annotations, plain_http=False):
            self.image_target = image_target
            self.oras_bin = oras_bin
            self.annotations = annotations
            self.plain_http = plain_http

        def run(self, dry_run=False, runner=None):
            sources = self.image_target.get_merge_sources()
            calls.append((sources, dry_run))
            result = MagicMock()
            result.success = True
            result.temp_ref = f"temp-ref-{self.image_target.uid}"
            return result

    class MockOrasIndexCopyWorkflow:
        def __init__(self, oras_bin, image_target):
            self.image_target = image_target
            self.oras_bin = oras_bin

        def run(self, source, dry_run=False):
            result = MagicMock()
            result.success = True
            return result

    class MockOrasIndexVerifyWorkflow:
        def __init__(self, oras_bin, image_target):
            self.image_target = image_target
            self.oras_bin = oras_bin

        def run(self, expected_digest, source=None, dry_run=False):
            result = MagicMock()
            result.success = True
            result.verified = self.image_target.tags.as_strings()
            return result

    class MockOrasWaitForSourcesWorkflow:
        def __init__(self, oras_bin, sources, **kwargs):
            self.oras_bin = oras_bin
            self.sources = sources

        def run(self, dry_run=False, **kwargs):
            result = MagicMock()
            result.success = True
            result.ready = list(self.sources)
            result.missing = []
            result.waited_seconds = 0.0
            return result

    # Patch the imports inside the publish function
    mocker.patch(
        "posit_bakery.plugins.builtin.imagetools.oras.OrasWaitForSourcesWorkflow",
        MockOrasWaitForSourcesWorkflow,
    )
    mocker.patch(
        "posit_bakery.plugins.builtin.imagetools.oras.OrasIndexCreateWorkflow",
        MockOrasIndexCreateWorkflow,
    )
    mocker.patch(
        "posit_bakery.plugins.builtin.imagetools.oras.OrasIndexCopyWorkflow",
        MockOrasIndexCopyWorkflow,
    )
    mocker.patch(
        "posit_bakery.plugins.builtin.imagetools.oras.fetch_manifest_digest",
        return_value="sha256:expected",
    )
    mocker.patch("posit_bakery.image.image_target.ImageTarget.get_merge_platforms", return_value={"linux/amd64"})
    mocker.patch("posit_bakery.plugins.builtin.imagetools.oras.fetch_manifest_platforms", return_value={"linux/amd64"})
    mocker.patch(
        "posit_bakery.plugins.builtin.imagetools.oras.OrasIndexVerifyWorkflow",
        MockOrasIndexVerifyWorkflow,
    )
    mocker.patch(
        "posit_bakery.plugins.builtin.imagetools.oras.find_oras_bin",
        return_value="/mock/oras",
    )
    return calls


@then("the files read include:")
def check_log_files_read(command_logs, datatable):
    for row in datatable:
        assert re.search(f"Reading targets from .*{row[0]}", command_logs.text)


@then(parsers.parse("{num_targets} targets are found in the metadata"))
def check_log_metadata_targets(command_logs, num_targets):
    assert f"Found {num_targets} targets" in command_logs.text


@then(parsers.parse("{num_verified:d} destination tags are verified"))
def check_log_verified_targets(command_logs, num_verified):
    assert command_logs.text.count("Verified '") == num_verified


@then("the merge calls include:")
def check_log_merge_calls(bakery_command, datatable, ci_patched_merge_method_calls):
    calls = [call[0] for call in ci_patched_merge_method_calls]
    expected_calls = []
    for row in datatable:
        call = []
        for col in row:
            col = col.strip()
            if col:
                call.append(col)
        expected_calls.append(call)

    for expected in expected_calls:
        assert expected in calls


def test_resolve_changed_files_warns_when_base_ref_also_given(tmp_path, caplog):
    """--changed-files-from overrides --base-ref; the override must not be silent.

    When both are supplied, --changed-files-from wins (its paths are used verbatim,
    no git is run), and a warning announces that --base-ref is ignored.
    """
    changes = tmp_path / "changed.txt"
    changes.write_text("app/template/Containerfile\n")

    with caplog.at_level(logging.WARNING, logger="posit_bakery.cli.ci"):
        result = _resolve_changed_files(
            base_ref="origin/main",
            changed_files_from=str(changes),
            rebase_root=tmp_path,
        )

    assert result == ["app/template/Containerfile"]
    assert any("--base-ref" in record.message and "ignored" in record.message.lower() for record in caplog.records), (
        f"expected a warning that --base-ref is ignored, got: {[r.message for r in caplog.records]}"
    )


def test_resolve_changed_files_falls_back_to_full_build_on_git_diff_error(tmp_path, mocker, caplog):
    """A git-diff failure (bad ref, unrelated histories, etc.) must fall back to a
    full build instead of crashing bakery ci matrix.

    This is what makes --base-ref safe to use on push events: on a branch's
    first-ever push, github.event.before is the all-zero SHA, which does not diff
    cleanly. classify_changes already fails safe to a full build for unrecognized
    paths; this extends the same philosophy to a broken base-ref.
    """
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    mocker.patch(
        "posit_bakery.config.changeset.git_changed_files",
        side_effect=subprocess.CalledProcessError(128, ["git", "diff", "--merge-base"]),
    )

    with caplog.at_level(logging.WARNING, logger="posit_bakery.cli.ci"):
        result = _resolve_changed_files(
            base_ref="0000000000000000000000000000000000000000",
            changed_files_from=None,
            rebase_root=tmp_path,
        )

    assert result is None
    assert any("falling back to a full build" in record.message.lower() for record in caplog.records), (
        f"expected a fallback warning, got: {[r.message for r in caplog.records]}"
    )


def test_resolve_changed_files_does_not_swallow_unrelated_errors(tmp_path, mocker):
    """Only subprocess.CalledProcessError is a recognized 'base_ref didn't diff
    cleanly' failure. Any other exception must propagate uncaught, proving the
    except clause above is exactly as narrow as intended and doesn't quietly
    mask unrelated bugs.
    """
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)

    mocker.patch(
        "posit_bakery.config.changeset.git_changed_files",
        side_effect=RuntimeError("unrelated bug, not a git-diff failure"),
    )

    with pytest.raises(RuntimeError, match="unrelated bug"):
        _resolve_changed_files(
            base_ref="some-ref",
            changed_files_from=None,
            rebase_root=tmp_path,
        )


def test_resolve_base_bakery_yaml_returns_none_without_base_ref(tmp_path):
    result = _resolve_base_bakery_yaml(None, ["bakery.yaml"], tmp_path / "bakery.yaml")
    assert result is None


def test_resolve_base_bakery_yaml_returns_none_when_bakery_yaml_not_changed(tmp_path):
    result = _resolve_base_bakery_yaml("HEAD~1", ["some/other/file.txt"], tmp_path / "bakery.yaml")
    assert result is None


def test_resolve_base_bakery_yaml_returns_content_on_success(tmp_path):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=tmp_path, check=True, capture_output=True)
    config_file = tmp_path / "bakery.yaml"
    config_file.write_text("images: []\n")
    subprocess.run(["git", "add", "bakery.yaml"], cwd=tmp_path, check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial"], cwd=tmp_path, check=True, capture_output=True)

    result = _resolve_base_bakery_yaml("HEAD", ["bakery.yaml"], config_file)

    assert result == "images: []\n"


def test_resolve_base_bakery_yaml_falls_back_to_none_on_git_error(tmp_path, caplog):
    subprocess.run(["git", "init"], cwd=tmp_path, check=True, capture_output=True)
    config_file = tmp_path / "bakery.yaml"
    config_file.write_text("images: []\n")
    # No commit exists, so "HEAD" doesn't resolve -> git show fails.

    with caplog.at_level(logging.WARNING, logger="posit_bakery.cli.ci"):
        result = _resolve_base_bakery_yaml("HEAD", ["bakery.yaml"], config_file)

    assert result is None
    assert any("bakery.yaml" in record.message.lower() for record in caplog.records), (
        f"expected a fallback warning, got: {[r.message for r in caplog.records]}"
    )


def test_resolve_base_bakery_yaml_falls_back_to_none_when_not_a_git_checkout(tmp_path, caplog):
    """config_file's directory may not be a git checkout at all -- a plausible
    future case for --changed-files-from callers, which exists precisely for
    callers without git available. _git_repo_root then raises
    CalledProcessError before git_show_file is ever called; that must be
    caught here too, not just around git_show_file itself.
    """
    config_file = tmp_path / "bakery.yaml"
    config_file.write_text("images: []\n")
    # No `git init` -> tmp_path is not a git checkout at all.

    with caplog.at_level(logging.WARNING, logger="posit_bakery.cli.ci"):
        result = _resolve_base_bakery_yaml("HEAD", ["bakery.yaml"], config_file)

    assert result is None
    assert any("bakery.yaml" in record.message.lower() for record in caplog.records), (
        f"expected a fallback warning, got: {[r.message for r in caplog.records]}"
    )


class TestChangeAwareFlagIntersection:
    """Change-aware mode must still honor --dev-versions / --matrix-versions.

    The change set narrows the per-caller selection; it must not override the
    flags. Otherwise the production, development, and content PR jobs all build
    the same set instead of their disjoint slices.
    """

    def _run(self, resource_path, changed_files_path, *extra_args):
        from typer.testing import CliRunner
        from posit_bakery.cli.main import app as bakery_app

        runner = CliRunner()
        result = runner.invoke(
            bakery_app,
            [
                "ci",
                "matrix",
                "--quiet",
                "--context",
                str(resource_path / "changeset"),
                "--changed-files-from",
                str(changed_files_path),
                *extra_args,
            ],
            catch_exceptions=True,
            env={"TERM": "dumb", "NO_COLOR": "true"},
        )
        assert result.exit_code == 0, f"Command failed: {result.output}"
        return json.loads(result.stdout.strip())

    def test_matrix_only_skips_non_matrix_image(self, resource_path, tmp_path):
        """A release-dir change under --matrix-versions only must skip the non-matrix
        image entirely, instead of building it as if the flag were absent."""
        changed = tmp_path / "changed.txt"
        changed.write_text("app/1.0.0/Containerfile.ubuntu2404.std\n")

        matrix = self._run(resource_path, changed, "--matrix-versions", "only")

        assert matrix == [], f"expected the non-matrix image to be skipped, got: {matrix}"

    def test_template_change_excluded_under_dev_versions_exclude(self, mocker, resource_path, tmp_path):
        """A template-only change under --dev-versions exclude must build nothing: no
        release version was touched and dev versions are excluded. (The development
        job, with --dev-versions only, is what builds the dev versions.)"""
        fake_dev = ImageVersion(
            name="2026.01.0-dev+1-gABC",
            isDevelopmentVersion=True,
            subpath="dev",
            path=tmp_path,
        )
        mocker.patch(
            "posit_bakery.config.image.image.Image.load_dev_versions",
            lambda self_image: self_image.versions.append(fake_dev),
        )

        changed = tmp_path / "changed.txt"
        changed.write_text("app/template/Containerfile.ubuntu2404.jinja2\n")

        matrix = self._run(resource_path, changed, "--dev-versions", "exclude")

        assert matrix == [], f"expected an empty matrix under --dev-versions exclude, got: {matrix}"


class TestBakeryYamlSemanticDiffEndToEnd:
    """bakery ci matrix --base-ref, exercised against a real git repo, must
    narrow a bakery.yaml-only version addition instead of building everything."""

    def test_version_added_to_bakery_yaml_narrows_the_matrix(self, resource_path, tmp_path):
        import shutil

        context = tmp_path / "changeset"
        shutil.copytree(resource_path / "changeset", context)

        subprocess.run(["git", "init"], cwd=context, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=context, check=True, capture_output=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=context, check=True, capture_output=True)
        subprocess.run(["git", "add", "-A"], cwd=context, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "before"], cwd=context, check=True, capture_output=True)
        before_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=context, check=True, capture_output=True, text=True
        ).stdout.strip()

        bakery_yaml = context / "bakery.yaml"
        content = bakery_yaml.read_text()
        content = content.replace(
            """      - name: 2.0.0
        subpath: "2.0.0"
        latest: true
        os:
          - name: Ubuntu 24.04
            primary: true""",
            """      - name: 3.0.0
        subpath: "3.0.0"
        latest: true
        os:
          - name: Ubuntu 24.04
            primary: true
      - name: 2.0.0
        subpath: "2.0.0"
        os:
          - name: Ubuntu 24.04
            primary: true""",
        )
        bakery_yaml.write_text(content)
        subprocess.run(["git", "add", "-A"], cwd=context, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "after"], cwd=context, check=True, capture_output=True)

        from typer.testing import CliRunner
        from posit_bakery.cli.main import app as bakery_app

        runner = CliRunner()
        result = runner.invoke(
            bakery_app,
            [
                "ci",
                "matrix",
                "--quiet",
                "--context",
                str(context),
                "--base-ref",
                before_sha,
                "--dev-versions",
                "exclude",
            ],
            catch_exceptions=True,
            env={"TERM": "dumb", "NO_COLOR": "true"},
        )
        assert result.exit_code == 0, f"Command failed: {result.output}"
        matrix = json.loads(result.stdout.strip())
        app_versions = {entry["version"] for entry in matrix if entry["image"] == "app"}

        assert app_versions == {"3.0.0"}, (
            f"expected only the added version, got {app_versions} -- full matrix: {matrix}"
        )

    def test_changed_files_from_overrides_base_ref_for_yaml_diff_too(self, resource_path, tmp_path):
        """--changed-files-from must override --base-ref for the bakery.yaml semantic
        diff, not just the changed-file list.

        Same before/after repo as test_version_added_to_bakery_yaml_narrows_the_matrix,
        where --base-ref alone narrows to the added version. Supplying
        --changed-files-from alongside a valid --base-ref must still fall back to the
        full matrix: using base_ref here despite the override would give a caller with
        no reliable history for base_ref (the case --changed-files-from exists for) an
        inconsistent result.
        """
        import shutil

        context = tmp_path / "changeset"
        shutil.copytree(resource_path / "changeset", context)

        subprocess.run(["git", "init"], cwd=context, check=True, capture_output=True)
        subprocess.run(
            ["git", "config", "user.email", "test@example.com"], cwd=context, check=True, capture_output=True
        )
        subprocess.run(["git", "config", "user.name", "Test"], cwd=context, check=True, capture_output=True)
        subprocess.run(["git", "add", "-A"], cwd=context, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "before"], cwd=context, check=True, capture_output=True)
        before_sha = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=context, check=True, capture_output=True, text=True
        ).stdout.strip()

        bakery_yaml = context / "bakery.yaml"
        content = bakery_yaml.read_text()
        content = content.replace(
            """      - name: 2.0.0
        subpath: "2.0.0"
        latest: true
        os:
          - name: Ubuntu 24.04
            primary: true""",
            """      - name: 3.0.0
        subpath: "3.0.0"
        latest: true
        os:
          - name: Ubuntu 24.04
            primary: true
      - name: 2.0.0
        subpath: "2.0.0"
        os:
          - name: Ubuntu 24.04
            primary: true""",
        )
        bakery_yaml.write_text(content)
        subprocess.run(["git", "add", "-A"], cwd=context, check=True, capture_output=True)
        subprocess.run(["git", "commit", "-m", "after"], cwd=context, check=True, capture_output=True)

        changed_files = tmp_path / "changed-files.txt"
        changed_files.write_text("bakery.yaml\n")

        from typer.testing import CliRunner
        from posit_bakery.cli.main import app as bakery_app

        runner = CliRunner()
        result = runner.invoke(
            bakery_app,
            [
                "ci",
                "matrix",
                "--quiet",
                "--context",
                str(context),
                "--base-ref",
                before_sha,
                "--changed-files-from",
                str(changed_files),
                "--dev-versions",
                "exclude",
            ],
            catch_exceptions=True,
            env={"TERM": "dumb", "NO_COLOR": "true"},
        )
        assert result.exit_code == 0, f"Command failed: {result.output}"
        matrix = json.loads(result.stdout.strip())
        app_versions = {entry["version"] for entry in matrix if entry["image"] == "app"}

        assert app_versions == {"1.0.0", "2.0.0", "3.0.0"}, (
            f"expected the full matrix (base_ref must be ignored), got {app_versions} -- full matrix: {matrix}"
        )


class TestVersionMatches:
    @pytest.mark.parametrize(
        "ver_name,filter_version",
        [
            ("2026.03.1", "2026.03.1"),
            ("2026.05.0-dev+15-gSHA", "2026.05.0-dev+15-gSHA"),
            ("2026.05.0-dev+15-gSHA", "2026.05"),
            ("2026.05.0-dev+15-gSHA", "2026.05.0"),
            ("2026.05.0-dev+15-gSHA", "2026"),
            ("2026.03.1", "2026"),
            ("2026.03.1", "2026.03"),
            ("2026.05.0-dev+15-gSHA", "2026.05.0-dev"),
            ("R4.5.3-python3.14.3", "R4.5.3-python3.14.3"),
            ("R4.5.3-python3.14.3", "R4.5.3"),
            # Build metadata (+...) is intentionally ignored per semver §10, so two
            # dev versions that differ only in +build match the same --image-version
            # filter. This is why --image-version cannot disambiguate same-build dev
            # versions across channels (Bug 3); effective_dev_channel does that.
            ("2026.06.0+240.pro3", "2026.06.0+240.pro1"),
            ("2026.06.0+240.daily", "2026.06.0+240.preview"),
        ],
    )
    def test_matches(self, ver_name, filter_version):
        assert version_matches(ver_name, filter_version)

    @pytest.mark.parametrize(
        "ver_name,filter_version",
        [
            ("2026.05.0-dev+15-gSHA", "2026.03"),
            ("2026.05.0-dev+15-gSHA", "2026.05.1"),
            ("2026.05.0-dev+15-gSHA", "2026.0"),
            ("2026.05.0-dev+15-gSHA", "20"),
            ("2026.05.0-dev+15-gSHA", "9999.99"),
            ("2026.03.1", "2026.03.1.0"),
            ("2026.05.0-dev+15-gSHA", "2026.05.0-rc"),
            ("2026.05.0", "2026.05.0-dev"),
            ("R4.5.3-python3.14.3", "R4.5.3-python3.13.0"),
        ],
    )
    def test_no_match(self, ver_name, filter_version):
        assert not version_matches(ver_name, filter_version)
