"""Tests for ImageToolsPlugin's per-target publish Stage 1 helper (wait + create + soci)."""

import json
import textwrap
from unittest.mock import MagicMock, patch

import pytest

from posit_bakery.error import BakeryToolRuntimeError
from posit_bakery.plugins.builtin.imagetools.imagetools import _run_publish_stage1
from posit_bakery.plugins.builtin.imagetools.oras import fetch_manifest_platforms

pytestmark = [pytest.mark.unit]


def _target(uid="uid1", merge_sources=None, temp_registry="ghcr.io/posit-dev"):
    t = MagicMock()
    t.uid = uid
    t.get_merge_sources.return_value = merge_sources if merge_sources is not None else ["ghcr.io/x@sha256:a"]
    t.settings.temp_registry = temp_registry
    t.get_merge_platforms.return_value = {"linux/amd64", "linux/arm64"}
    t.labels = {}
    # No real SociOptions configured anywhere -> get_soci_options_for_target resolves to
    # a disabled default without needing to iterate real option lists.
    t.image_version.parent.options = []
    t.image_variant = None
    return t


def _wait_ok(sources):
    return MagicMock(success=True, ready=sources, missing=[], waited_seconds=0.1, error=None)


def _wait_fail(sources):
    return MagicMock(success=False, ready=[], missing=sources, waited_seconds=600.0, error="still unreadable")


@pytest.fixture(autouse=True)
def _matching_platforms():
    with patch(
        "posit_bakery.plugins.builtin.imagetools.oras.fetch_manifest_platforms",
        return_value={"linux/amd64", "linux/arm64"},
    ) as m:
        yield m


class TestRunPublishStage1:
    def test_skips_target_with_no_merge_sources(self):
        target = _target(merge_sources=[])
        result = _run_publish_stage1(target, "oras", "soci", dry_run=False)
        assert result.skipped is True
        assert result.skip_reason == "no merge sources"

    def test_fails_when_temp_registry_not_configured(self):
        target = _target(temp_registry=None)
        result = _run_publish_stage1(target, "oras", "soci", dry_run=False)
        assert result.success is False
        assert result.failed_phase == "create"

    def test_success_without_soci(self):
        target = _target()
        with (
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasWaitForSourcesWorkflow",
                return_value=MagicMock(run=MagicMock(return_value=_wait_ok(target.get_merge_sources()))),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasIndexCreateWorkflow",
                return_value=MagicMock(
                    run=MagicMock(return_value=MagicMock(success=True, temp_ref="ghcr.io/x/tmp:created"))
                ),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.fetch_manifest_digest",
                return_value="sha256:expected",
            ),
        ):
            result = _run_publish_stage1(target, "oras", "soci", dry_run=False)

        assert result.success is True
        assert result.skipped is False
        assert result.temp_ref == "ghcr.io/x/tmp:created"
        assert result.expected_digest == "sha256:expected"

    def test_wait_failure_marks_target_failed(self):
        target = _target()
        with patch(
            "posit_bakery.plugins.builtin.imagetools.oras.OrasWaitForSourcesWorkflow",
            return_value=MagicMock(run=MagicMock(return_value=_wait_fail(target.get_merge_sources()))),
        ):
            result = _run_publish_stage1(target, "oras", "soci", dry_run=False)

        assert result.success is False
        assert result.failed_phase == "wait"

    def test_non_transient_wait_error_marks_target_failed_not_raised(self):
        target = _target()
        error = BakeryToolRuntimeError(
            message="oras command failed",
            tool_name="oras",
            cmd=["oras", "manifest", "fetch"],
            stdout=b"",
            stderr=b"unauthorized: authentication required",
        )
        with patch(
            "posit_bakery.plugins.builtin.imagetools.oras.OrasWaitForSourcesWorkflow",
            return_value=MagicMock(run=MagicMock(side_effect=error)),
        ):
            result = _run_publish_stage1(target, "oras", "soci", dry_run=False)

        assert result.success is False
        assert result.failed_phase == "wait"

    def test_create_failure_marks_target_failed(self):
        target = _target()
        with (
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasWaitForSourcesWorkflow",
                return_value=MagicMock(run=MagicMock(return_value=_wait_ok(target.get_merge_sources()))),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasIndexCreateWorkflow",
                return_value=MagicMock(
                    run=MagicMock(return_value=MagicMock(success=False, temp_ref=None, error="boom"))
                ),
            ),
        ):
            result = _run_publish_stage1(target, "oras", "soci", dry_run=False)

        assert result.success is False
        assert result.failed_phase == "create"
        assert result.error == "boom"

    def test_soci_enabled_success_overwrites_temp_ref(self):
        target = _target()
        from posit_bakery.plugins.builtin.imagetools.options import SociOptions

        target.image_version.parent.options = [SociOptions(enabled=True)]
        with (
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasWaitForSourcesWorkflow",
                return_value=MagicMock(run=MagicMock(return_value=_wait_ok(target.get_merge_sources()))),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasIndexCreateWorkflow",
                return_value=MagicMock(
                    run=MagicMock(return_value=MagicMock(success=True, temp_ref="ghcr.io/x/tmp:created"))
                ),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.soci.SociConvertWorkflow",
                return_value=MagicMock(
                    run=MagicMock(return_value=MagicMock(success=True, destination_ref="ghcr.io/x/tmp:created-soci"))
                ),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.fetch_manifest_digest",
                return_value="sha256:expected",
            ),
        ):
            result = _run_publish_stage1(target, "oras", "soci", dry_run=False)

        assert result.success is True
        assert result.temp_ref == "ghcr.io/x/tmp:created-soci"
        assert result.expected_digest == "sha256:expected"

    def test_soci_failure_marks_target_failed(self):
        target = _target()
        from posit_bakery.plugins.builtin.imagetools.options import SociOptions

        target.image_version.parent.options = [SociOptions(enabled=True)]
        with (
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasWaitForSourcesWorkflow",
                return_value=MagicMock(run=MagicMock(return_value=_wait_ok(target.get_merge_sources()))),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasIndexCreateWorkflow",
                return_value=MagicMock(
                    run=MagicMock(return_value=MagicMock(success=True, temp_ref="ghcr.io/x/tmp:created"))
                ),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.soci.SociConvertWorkflow",
                return_value=MagicMock(
                    run=MagicMock(return_value=MagicMock(success=False, destination_ref=None, error="soci boom"))
                ),
            ),
        ):
            result = _run_publish_stage1(target, "oras", "soci", dry_run=False)

        assert result.success is False
        assert result.failed_phase == "soci"
        assert result.error == "soci boom"

    def test_passes_runner_through_to_wait_and_create(self):
        target = _target()
        fake_runner = MagicMock()
        with (
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasWaitForSourcesWorkflow",
                return_value=MagicMock(run=MagicMock(return_value=_wait_ok(target.get_merge_sources()))),
            ) as wait_ctor,
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasIndexCreateWorkflow",
                return_value=MagicMock(
                    run=MagicMock(return_value=MagicMock(success=True, temp_ref="ghcr.io/x/tmp:created"))
                ),
            ) as create_ctor,
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.fetch_manifest_digest",
                return_value="sha256:expected",
            ) as resolve_digest,
        ):
            _run_publish_stage1(target, "oras", "soci", dry_run=False, runner=fake_runner)

        wait_ctor.return_value.run.assert_called_once_with(dry_run=False, runner=fake_runner)
        create_ctor.return_value.run.assert_called_once_with(dry_run=False, runner=fake_runner)
        resolve_digest.assert_called_once_with("oras", "ghcr.io/x/tmp:created", runner=fake_runner)


class TestPlatformCheck:
    def _run(self, target, actual, *, soci=False):
        from posit_bakery.plugins.builtin.imagetools.options import SociOptions

        if soci:
            target.image_version.parent.options = [SociOptions(enabled=True)]
        with (
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasWaitForSourcesWorkflow",
                return_value=MagicMock(run=MagicMock(return_value=_wait_ok(target.get_merge_sources()))),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasIndexCreateWorkflow",
                return_value=MagicMock(
                    run=MagicMock(return_value=MagicMock(success=True, temp_ref="ghcr.io/x/tmp:created"))
                ),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.soci.SociConvertWorkflow",
                return_value=MagicMock(
                    run=MagicMock(return_value=MagicMock(success=True, destination_ref="ghcr.io/x/tmp:soci"))
                ),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.fetch_manifest_platforms", return_value=actual
            ) as fetch,
            patch("posit_bakery.plugins.builtin.imagetools.oras.fetch_manifest_digest", return_value="sha256:e"),
        ):
            return _run_publish_stage1(target, "oras", "soci", dry_run=False), fetch

    def test_missing_platform_fails_before_digest_resolve(self):
        result, _ = self._run(_target(), {"linux/amd64"})
        assert result.success is False
        assert result.failed_phase == "platforms"
        assert "linux/arm64" in result.error and "['linux/amd64']" in result.error
        assert result.expected_digest is None

    def test_checks_final_soci_ref(self):
        result, fetch = self._run(_target(), {"linux/amd64", "linux/arm64"}, soci=True)
        assert result.success is True
        assert fetch.call_args.args[1] == "ghcr.io/x/tmp:soci"

    def test_dry_run_skips_check(self):
        target = _target()
        with (
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasWaitForSourcesWorkflow",
                return_value=MagicMock(run=MagicMock(return_value=_wait_ok([]))),
            ),
            patch(
                "posit_bakery.plugins.builtin.imagetools.oras.OrasIndexCreateWorkflow",
                return_value=MagicMock(run=MagicMock(return_value=MagicMock(success=True, temp_ref="t"))),
            ),
            patch("posit_bakery.plugins.builtin.imagetools.oras.fetch_manifest_platforms") as fetch,
        ):
            result = _run_publish_stage1(target, "oras", "soci", dry_run=True)
        assert result.success is True
        fetch.assert_not_called()


class TestFetchManifestPlatforms:
    def test_ignores_soci_attestation_and_unknown_entries(self):
        index = textwrap.dedent(
            """\
            {"manifests": [
              {"platform": {"os": "linux", "architecture": "amd64"}},
              {"platform": {"os": "linux", "architecture": "arm64", "variant": "v8"}},
              {"artifactType": "application/vnd.amazon.soci.index.v2+json",
               "platform": {"os": "linux", "architecture": "amd64"}},
              {"platform": {"os": "unknown", "architecture": "unknown"},
               "annotations": {"vnd.docker.reference.type": "attestation-manifest"}},
              {"platform": {"os": "unknown", "architecture": "unknown"}}
            ]}
            """
        )
        assert json.loads(index)
        with patch("posit_bakery.plugins.builtin.imagetools.oras.OrasManifestFetch") as cls:
            cls.return_value.run.return_value = MagicMock(stdout=index.encode())
            assert fetch_manifest_platforms("oras", "ref") == {"linux/amd64", "linux/arm64"}

    def test_single_manifest_yields_no_platforms(self):
        with patch("posit_bakery.plugins.builtin.imagetools.oras.OrasManifestFetch") as cls:
            cls.return_value.run.return_value = MagicMock(stdout=b'{"config": {}}')
            assert fetch_manifest_platforms("oras", "ref") == set()
