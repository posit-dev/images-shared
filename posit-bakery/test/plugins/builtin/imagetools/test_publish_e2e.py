"""End-to-end test of publish Stage 1 (index-create -> SOCI convert) against a real local registry.

Uses the real oras and soci binaries, so a tool upgrade that changes their behavior fails CI before
it reaches production builds. For example, oras 1.4.0 reordered the entries in the OCI layout's
index.json and SOCI then converted only one platform (#908).
"""

import gzip
import hashlib
import io
import json
import os
import shutil
import subprocess
import tarfile
from pathlib import Path
from unittest.mock import MagicMock

import pytest

from posit_bakery.image.image_target import ImageTarget
from posit_bakery.plugins.builtin.imagetools.imagetools import _run_publish_stage1
from posit_bakery.plugins.builtin.imagetools.options import SociOptions
from test.helpers import RegistryContainer

SOCI_INDEX_ARTIFACT_TYPE = "application/vnd.amazon.soci.index.v2+json"
PLATFORMS = ["amd64", "arm64"]

pytestmark = [
    pytest.mark.e2e,
    pytest.mark.slow,
    pytest.mark.container,
    # Never skip in CI: this test exists to catch oras/soci regressions there.
    pytest.mark.skipif(
        not os.environ.get("CI") and not (shutil.which("oras") and shutil.which("soci") and shutil.which("docker")),
        reason="requires oras, soci and docker on PATH",
    ),
]


def _push_image(tmp_path: Path, registry: str, arch: str) -> str:
    """Push a minimal single-platform OCI image for ``linux/<arch>`` and return its digest ref."""
    work = tmp_path / arch
    work.mkdir()

    tar_buf = io.BytesIO()
    with tarfile.open(fileobj=tar_buf, mode="w") as tar:
        data = f"hello from {arch}\n".encode()
        info = tarfile.TarInfo(name=f"hello-{arch}.txt")
        info.size = len(data)
        tar.addfile(info, io.BytesIO(data))
    layer_tar = tar_buf.getvalue()
    (work / "layer.tar.gz").write_bytes(gzip.compress(layer_tar, mtime=0))

    config = {
        "architecture": arch,
        "os": "linux",
        "rootfs": {"type": "layers", "diff_ids": [f"sha256:{hashlib.sha256(layer_tar).hexdigest()}"]},
        "config": {},
    }
    (work / "config.json").write_text(json.dumps(config))

    ref = f"{registry}/test-image/tmp:{arch}"
    subprocess.run(
        [
            "oras",
            "push",
            ref,
            "--config",
            "config.json:application/vnd.oci.image.config.v1+json",
            "layer.tar.gz:application/vnd.oci.image.layer.v1.tar+gzip",
        ],
        cwd=work,
        check=True,
        capture_output=True,
    )
    digest = subprocess.run(["oras", "resolve", ref], check=True, capture_output=True, text=True).stdout.strip()
    return f"{registry}/test-image/tmp@{digest}"


def _target(registry: str, sources: list[str]) -> MagicMock:
    t = MagicMock(spec=ImageTarget)
    t.uid = "test-image-1-0-0-std-ubuntu-24-04"
    t.image_name = "test-image"
    t.temp_registry = registry
    t.settings = MagicMock()
    t.settings.temp_registry = registry
    t.labels = {"org.opencontainers.image.title": "Test Image"}
    t.get_merge_sources.return_value = sources
    t.get_merge_platforms.return_value = {f"linux/{a}" for a in PLATFORMS}
    t.image_version = MagicMock()
    t.image_version.parent.options = []
    t.image_variant = MagicMock()
    # min_layer_size=0: the test layers are far below soci's default minimum, so nothing would be indexed.
    t.image_variant.options = [SociOptions.model_validate({"enabled": True, "min_layer_size": 0})]
    return t


def test_publish_stage1_soci_keeps_all_platforms(tmp_path):
    with RegistryContainer() as registry:
        sources = [_push_image(tmp_path, registry.url, arch) for arch in PLATFORMS]
        target = _target(registry.url, sources)

        result = _run_publish_stage1(target, "oras", "soci", dry_run=False)

        assert result.success, f"{result.failed_phase}: {result.error}"
        assert result.temp_ref is not None and result.temp_ref.endswith("-soci")

        index = json.loads(
            subprocess.run(
                ["oras", "manifest", "fetch", result.temp_ref], check=True, capture_output=True, text=True
            ).stdout
        )
        images = [m for m in index["manifests"] if not m.get("artifactType")]
        soci_indexes = [m for m in index["manifests"] if m.get("artifactType") == SOCI_INDEX_ARTIFACT_TYPE]

        assert sorted(m["platform"]["architecture"] for m in images) == PLATFORMS
        assert sorted(m["platform"]["architecture"] for m in soci_indexes) == PLATFORMS
        assert index.get("annotations", {}).get("org.opencontainers.image.title") == "Test Image"
