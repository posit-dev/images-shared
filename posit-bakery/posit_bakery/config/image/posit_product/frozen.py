"""Freeze product artifact resolutions at matrix generation and replay them in every later job.

``bakery ci matrix --frozen-artifacts-file`` records every ``get_product_artifact_by_channel`` outcome (including
missing platforms). Jobs that set ``BAKERY_FROZEN_ARTIFACTS`` to that payload replay it instead of refetching, so a
branch head that moves mid-run cannot change versions, URLs, version groups or tags between jobs. With a payload
present, a lookup that was not frozen fails closed. Without one, behavior is unchanged (older Bakery ignores the
variable entirely).
"""

import functools
import json
import os

from posit_bakery.config.image.posit_product.const import ProductEnum, ReleaseChannelEnum

ENV_VAR = "BAKERY_FROZEN_ARTIFACTS"
SCHEMA_VERSION = 1


class FrozenArtifactError(Exception):
    """A frozen payload is invalid or lacks a planned source.

    Deliberately not a ValueError/RequestException: callers skip an OS on those, and a frozen plan must never
    silently shrink.
    """


# key JSON -> {"key": {...}, "result": {...}} | {"key": {...}, "error": "..."}
_recording: dict[str, dict] | None = None


def make_key(
    product: ProductEnum,
    channel: ReleaseChannelEnum,
    build_os,
    version_override: str | None,
    release_branch: str,
    platform,
) -> dict:
    return {
        "product": str(product.value),
        "channel": str(channel.value),
        "os": build_os.model_dump(mode="json"),
        "version_override": version_override,
        "release_branch": release_branch,
        "platform": str(platform.value),
    }


def _key_str(key: dict) -> str:
    return json.dumps(key, sort_keys=True)


@functools.lru_cache(maxsize=4)
def _parse(raw: str) -> dict[str, dict]:
    try:
        payload = json.loads(raw)
        if payload["version"] != SCHEMA_VERSION:
            raise FrozenArtifactError(f"unsupported schema version {payload['version']!r}")
        table: dict[str, dict] = {}
        for entry in payload["product_artifacts"]:
            if ("result" in entry) == ("error" in entry):
                raise FrozenArtifactError(f"entry needs exactly one of 'result' or 'error': {entry!r}")
            k = _key_str(entry["key"])
            if k in table and table[k] != entry:
                raise FrozenArtifactError(f"conflicting frozen entries for {k}")
            table[k] = entry
    except FrozenArtifactError as e:
        raise FrozenArtifactError(f"Invalid {ENV_VAR}: {e}") from None
    except (ValueError, KeyError, TypeError) as e:
        raise FrozenArtifactError(f"Invalid {ENV_VAR}: {type(e).__name__}: {e}") from None
    return table


def replay_table() -> dict[str, dict] | None:
    """The parsed frozen payload from the environment, or None when no plan was handed off."""
    raw = os.environ.get(ENV_VAR, "").strip()
    return _parse(raw) if raw else None


def replay(table: dict[str, dict], key: dict) -> dict:
    """Return the frozen entry for a key; raises FrozenArtifactError when the key was never planned."""
    entry = table.get(_key_str(key))
    if entry is None:
        raise FrozenArtifactError(
            f"No frozen artifact for {key['product']} {key['channel']} branch '{key['release_branch']}' "
            f"{key['os'].get('name')} {key['os'].get('version')} {key['platform']} "
            f"(version_override={key['version_override']!r}). The matrix job did not plan this source; "
            "refusing to resolve it again."
        )
    return entry


def start_recording() -> None:
    global _recording
    _recording = {}


def record(key: dict, result: dict | None = None, error: str | None = None) -> None:
    if _recording is None:
        return
    entry = {"key": key, "result": result} if error is None else {"key": key, "error": error}
    _recording[_key_str(key)] = entry


def recorded_payload() -> dict | None:
    """The recorded resolutions as a frozen payload, or None when nothing was resolved."""
    if not _recording:
        return None
    return {"version": SCHEMA_VERSION, "product_artifacts": [_recording[k] for k in sorted(_recording)]}


def stop_recording() -> None:
    global _recording
    _recording = None
