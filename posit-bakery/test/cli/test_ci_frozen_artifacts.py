"""Frozen artifact handoff: matrix sidecar, replay in later jobs, grouping, and conflicting channel builds."""

import json
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from posit_bakery.cli.main import app
from posit_bakery.config import BakeryConfig
from posit_bakery.config.image.build_os import TargetPlatform
from posit_bakery.config.image.posit_product import frozen
from posit_bakery.config.image.posit_product.frozen import FrozenArtifactError
from posit_bakery.config.image.posit_product.main import ReleaseChannelResult
from posit_bakery.config.settings import BakerySettings
from posit_bakery.const import DevVersionInclusionEnum
from posit_bakery.error import BakeryError
from posit_bakery.image.bake.bake import BakePlan
from posit_bakery.targets.selection import select_targets

runner = CliRunner()
AMD, ARM = TargetPlatform.LINUX_AMD64, TargetPlatform.LINUX_ARM64
V10, V9 = "2026.12.0+298.pro10", "2026.12.0+298.pro9"

YAML = """
repository: {url: github.com/posit-dev/images-shared, vendor: Posit, maintainer: {name: a, email: a@posit.co}}
registries: [{host: docker.io, namespace: posit}]
images:
  - name: workbench
    versions: [{name: 1.0.0, latest: true, os: [{name: Ubuntu 24.04, primary: true}]}]
    devVersions:
      - sourceType: channel
        product: workbench
        channel: daily
        os:
          - {name: Ubuntu 24.04, primary: true, platforms: [linux/amd64, linux/arm64]}
          - {name: RHEL 9, platforms: [linux/amd64, linux/arm64]}
      - sourceType: channel
        product: workbench
        channel: preview
        os:
          - {name: Ubuntu 24.04, primary: true, platforms: [linux/amd64, linux/arm64]}
          - {name: RHEL 9, platforms: [linux/amd64, linux/arm64]}
"""


@pytest.fixture
def project(tmp_path):
    (tmp_path / "bakery.yaml").write_text(YAML)
    tpl = tmp_path / "workbench" / "template"
    tpl.mkdir(parents=True)
    for ext in ("ubuntu2404", "rhel9"):
        (tpl / f"Containerfile.{ext}.jinja2").write_text(
            "FROM scratch\n{% if Image.ArtifactURLsFile is defined %}# {{ Image.ArtifactURLsFile }}{% endif %}\n"
        )
    (tmp_path / "workbench" / "1.0.0").mkdir()
    (tmp_path / "workbench" / "1.0.0" / "Containerfile.ubuntu2404").write_text("FROM scratch\n")
    return tmp_path


class Index:
    """A mutable stand-in for the branch index: {(os major, platform): (version, url)} per channel."""

    def __init__(self):
        self.calls = 0
        self.data = {
            ("24", AMD): (V10, "https://dl/noble/amd64.deb"),
            ("24", ARM): (V10, "https://dl/noble/arm64.deb"),
            ("9", AMD): (V10, "https://dl/rhel9/x86_64.rpm"),
            ("9", ARM): (V9, "https://dl/rhel9/aarch64.rpm"),
        }
        self.preview = None  # override for the preview channel

    def __call__(self, product, channel, build_os, version_override, release_branch, platform):
        self.calls += 1
        data = self.preview if self.preview is not None and channel.value == "preview" else self.data
        key = (build_os.majorVersion, platform)
        if key not in data:
            raise ValueError(f"no {key}")
        version, url = data[key]
        return ReleaseChannelResult(version=version, download_url=url)


@pytest.fixture
def index():
    idx = Index()
    with patch("posit_bakery.config.image.posit_product.main._resolve_product_artifact", idx):
        yield idx


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    monkeypatch.delenv(frozen.ENV_VAR, raising=False)
    frozen.stop_recording()


def matrix(project, *args, env=None):
    res = runner.invoke(
        app,
        [
            "ci",
            "matrix",
            "--quiet",
            "--dev-versions",
            "only",
            "--dev-channel",
            "daily",
            "--context",
            str(project),
            *args,
        ],
        env=env,
    )
    assert res.exit_code == 0, res.output
    return json.loads(res.stdout)


def targets(project, channel="daily"):
    settings = BakerySettings(dev_versions=DevVersionInclusionEnum.ONLY, dev_channel=channel)
    return select_targets(BakeryConfig.from_context(project, settings), settings)


def test_legacy_matrix_output_unchanged_and_no_sidecar(project, index):
    rows = matrix(project)
    assert {(r["version"], r["platform"]) for r in rows if r["image"] == "workbench"} == {
        (V10, "linux/amd64"),
        (V10, "linux/arm64"),
        (V9, "linux/arm64"),
    }
    assert all(set(r) == {"image", "version", "dev", "latest", "platform"} for r in rows)


def test_sidecar_written_and_stdout_identical(project, index, tmp_path):
    side = tmp_path / "frozen.json"
    assert matrix(project, "--frozen-artifacts-file", str(side)) == matrix(project)
    payload = json.loads(side.read_text())
    assert payload["version"] == 1 and len(payload["product_artifacts"]) == 8  # daily and preview, per OS and platform


def test_qemu_matrix_has_one_row_per_version(project, index):
    rows = matrix(project, "--exclude", "platform")
    assert sorted(r["version"] for r in rows) == sorted([V10, V9])  # no duplicate platform rows


def test_replay_survives_moved_head_and_groups_targets(project, index, tmp_path, monkeypatch):
    side = tmp_path / "frozen.json"
    rows = matrix(project, "--frozen-artifacts-file", str(side))
    index.data = {("24", AMD): ("2027.01.0+1.pro1", "https://dl/moved.deb")}  # the branch head moved
    monkeypatch.setenv(frozen.ENV_VAR, side.read_text())
    index.calls = 0

    assert matrix(project) == rows  # same rows as at matrix time
    ts = targets(project)
    assert index.calls == 0  # nothing refetched
    plan = BakePlan.from_image_targets(project, ts)
    by_version = {t.image_version.name: [] for t in ts}
    for t in ts:
        by_version[t.image_version.name].append((t.image_os.name, t.image_os.platforms))
    # Ubuntu: both architectures in one target; RHEL 9: separate versioned targets.
    assert ("Ubuntu 24.04", [AMD, ARM]) in by_version[V10]
    assert ("RHEL 9", [AMD]) in by_version[V10] and by_version[V9] == [("RHEL 9", [ARM])]
    assert sorted(len(t.platforms) for t in plan.target.values()) == [1, 1, 2]
    # RHEL groups withhold the moving channel tag; Ubuntu keeps it.
    assert {t.image_os.name: t.image_os.channelTagConflict for t in ts} == {"Ubuntu 24.04": False, "RHEL 9": True}
    # One rendered Containerfile and lookup per group, pointing at the frozen URLs.
    ubuntu = next(t for t in ts if t.image_os.name == "Ubuntu 24.04")
    lookup = (project / ubuntu.image_version.artifact_urls_file(ubuntu.image_os)).read_text()
    assert lookup == "amd64\thttps://dl/noble/amd64.deb\narm64\thttps://dl/noble/arm64.deb\n"


def test_without_freeze_moved_head_changes_plan(project, index):
    index.data = {("24", AMD): ("2027.01.0+1.pro1", "https://dl/moved.deb")}
    assert {r["version"] for r in matrix(project)} == {"2027.01.0+1.pro1"}


def test_unplanned_source_fails_closed(project, index, tmp_path, monkeypatch):
    side = tmp_path / "frozen.json"
    matrix(project, "--frozen-artifacts-file", str(side))
    payload = json.loads(side.read_text())
    payload["product_artifacts"] = payload["product_artifacts"][:1]
    monkeypatch.setenv(frozen.ENV_VAR, json.dumps(payload))
    with pytest.raises(FrozenArtifactError, match="did not plan"):
        targets(project)


def test_frozen_missing_platform_stays_missing(project, index, tmp_path, monkeypatch):
    del index.data[("9", ARM)]  # unavailable at matrix time; later published
    side = tmp_path / "frozen.json"
    matrix(project, "--frozen-artifacts-file", str(side))
    index.data[("9", ARM)] = (V9, "https://dl/rhel9/aarch64.rpm")
    monkeypatch.setenv(frozen.ENV_VAR, side.read_text())
    assert {(t.image_os.name, tuple(t.image_os.platforms)) for t in targets(project)} == {
        ("Ubuntu 24.04", (AMD, ARM)),
        ("RHEL 9", (AMD,)),
    }


@pytest.mark.parametrize(
    "raw",
    ["not json", '{"version": 2, "product_artifacts": []}', '{"version": 1}'],
)
def test_invalid_payload_rejected(project, index, monkeypatch, raw):
    monkeypatch.setenv(frozen.ENV_VAR, raw)
    with pytest.raises(FrozenArtifactError, match="Invalid"):
        targets(project)


def test_conflicting_entries_rejected(monkeypatch):
    key = {"k": 1}
    entries = [{"key": key, "result": {"a": 1}}, {"key": key, "result": {"a": 2}}]
    monkeypatch.setenv(frozen.ENV_VAR, json.dumps({"version": 1, "product_artifacts": entries}))
    with pytest.raises(FrozenArtifactError, match="conflicting"):
        frozen.replay_table()


def test_conflicting_channel_versions_fail_before_build(project, index):
    index.preview = {("24", AMD): (V10, "https://dl/preview/noble-amd64.deb"), ("24", ARM): (V10, "https://dl/p/a.deb")}
    settings = BakerySettings(dev_versions=DevVersionInclusionEnum.ONLY)
    with pytest.raises(BakeryError, match="Conflicting dev builds"):
        select_targets(BakeryConfig.from_context(project, settings), settings)
    assert targets(project, "daily") and targets(project, "preview")  # one channel at a time is fine


def test_same_inputs_collapse_across_channels(project, index):
    index.preview = dict(index.data)
    settings = BakerySettings(dev_versions=DevVersionInclusionEnum.ONLY)
    ts = select_targets(BakeryConfig.from_context(project, settings), settings)
    assert {t.image_os.name for t in ts if t.image_version.name == V10} == {"Ubuntu 24.04", "RHEL 9"}
