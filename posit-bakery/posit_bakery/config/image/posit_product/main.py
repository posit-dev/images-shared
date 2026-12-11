from collections import OrderedDict
from typing import Annotated, Callable
from urllib.parse import quote

import requests
from pydantic import BaseModel, Field, computed_field, HttpUrl

from posit_bakery.config.image.build_os import BuildOS, TargetPlatform
from posit_bakery.config.image.posit_product import frozen, resolvers
from posit_bakery.config.image.posit_product.const import (
    CALVER_REGEX_PATTERN,
    ProductEnum,
    ReleaseChannelEnum,
    PACKAGE_MANAGER_DAILY_URL,
    PACKAGE_MANAGER_PREVIEW_URL,
    CONNECT_DAILY_URL,
    DOWNLOADS_JSON_URL,
)
from posit_bakery.config.image.posit_product.errors import ArtifactNotAvailableError, VersionSubstitutionError
from posit_bakery.config.shared import OSFamilyEnum
from posit_bakery.util import cached_session


class ReleaseChannelResult(BaseModel):
    """Represents a resulting artifact found in a release channel. This provides an easy validation for data we get."""

    version: Annotated[str, Field(pattern=CALVER_REGEX_PATTERN)]
    download_url: HttpUrl
    channel_latest: bool = True

    @computed_field
    @property
    def architecture_generalized_download_url(self) -> str:
        """Generalizes the architecture in the download URL to amd64/x86_64."""
        return str(self.download_url).replace("amd64", "$TARGETARCH").replace("x86_64", "$TARGETARCH")


class ReleaseChannelPath:
    """Represents a path to a release channel and a map of resolvers to extract data from the fetched data."""

    def __init__(
        self,
        channel_url: str,
        resolver_map: dict[str, resolvers.AbstractResolver | str],
        version_templatable: bool = False,
        version_url_encoding: Callable[[str], str] | None = None,
    ):
        self.channel_url = channel_url
        self.resolver_map = resolver_map
        self.version_templatable = version_templatable
        # Encoder for this product's version strings in download URLs.
        # Default: percent-encode (RFC 3986). Correct for Connect, where "+"
        # and "%2B" are the same character. Workbench writes "-" instead of
        # "+", so it passes its own encoder.
        self.version_url_encoding = version_url_encoding or (lambda v: quote(v, safe=""))

    def get(self, metadata: dict, version_override: str | None = None) -> ReleaseChannelResult:
        """Fetches data from the channel URL and resolves the data using the given resolvers."""
        channel_url = self.channel_url.format_map(metadata)

        if version_override is not None and self.version_templatable:
            # PPM: build artifact URL from template, then probe it and check channel head.
            result: dict = {"version": version_override}
            url_safe_result = {f"url_safe_{k}": quote(str(v), safe="") for k, v in result.items()}
            for key, resolver in self.resolver_map.items():
                if key == "version":
                    continue
                if isinstance(resolver, str):
                    result[key] = resolver.format(**metadata, **result, **url_safe_result)

            session = cached_session()

            # Determine channel_latest by comparing override against the current channel version.
            channel_latest = False
            current_response = session.get(channel_url)
            current_response.raise_for_status()
            try:
                current_data = current_response.json()
            except requests.exceptions.JSONDecodeError:
                current_data = current_response.text
            # PPM channel endpoints return a plain-text version string, not JSON.
            # channel_latest stays False if the response is JSON (no known products do this).
            if isinstance(current_data, str):
                channel_latest = version_override.strip() == current_data.strip()

            # HEAD probe to confirm the artifact exists.
            artifact_url = str(result.get("download_url", ""))
            if artifact_url:
                head_response = session.head(artifact_url, allow_redirects=True)
                if not head_response.ok:
                    raise ArtifactNotAvailableError(
                        f"Artifact not available at {artifact_url!r}: HTTP {head_response.status_code}"
                    )

            return ReleaseChannelResult(**result, channel_latest=channel_latest)

        session = cached_session()
        response = session.get(channel_url)
        response.raise_for_status()
        try:
            data = response.json()
        except requests.exceptions.JSONDecodeError:
            data = response.text

        result = {k: "" for k in self.resolver_map.keys()}
        for key, resolver in self.resolver_map.items():
            if isinstance(resolver, str):
                # Provide URL-safe versions of all result values for use in URL templates
                url_safe_result = {f"url_safe_{k}": quote(str(v), safe="") for k, v in result.items()}
                result[key] = resolver.format(**metadata, **result, **url_safe_result)
            elif isinstance(resolver, resolvers.AbstractResolver):
                resolver.set_metadata(metadata)
                result[key] = resolver.resolve(data)

        # Not a public field on ReleaseChannelResult; used below to correct the CDN
        # directory segment, then discarded so it never reaches the model constructor.
        manifest_stream = result.pop("primary_version", None) or None

        if version_override is not None:
            # Manifest-based products (Connect, Workbench): substitute the version token in
            # the manifest URL and probe the resulting artifact URL.
            manifest_version: str = result.get("version", "")
            url_str: str = result.get("download_url", "")

            # Connect nests artifacts under a release-stream directory (e.g. "2026.09") that
            # is a separate literal from the version token substituted below. When the override
            # targets a different stream than the manifest head, that directory must be
            # corrected too, or the version-token substitution alone leaves it stale.
            override_stream_match = CALVER_REGEX_PATTERN.match(version_override)
            if manifest_stream and override_stream_match:
                override_stream = f"{override_stream_match.group(1)}.{override_stream_match.group(2)}"
                if override_stream != manifest_stream:
                    url_str = url_str.replace(f"/{manifest_stream}/", f"/{override_stream}/", 1)

            # Use this product's own encoding. Do not guess it from the
            # manifest head. A head with no "+" (for example, a plain
            # "2026.09.0" release) gives no signal either way.
            # cdn.posit.co rejects a literal "+" in the path. It needs
            # "%2B" for the same file.
            needle = self.version_url_encoding(manifest_version)
            replacement = self.version_url_encoding(version_override)
            substituted_url = url_str.replace(needle, replacement) if needle and needle in url_str else None

            if substituted_url is None:
                raise VersionSubstitutionError(
                    f"Cannot substitute version {version_override!r} into URL {url_str!r}: "
                    f"manifest version {manifest_version!r} (encoded as {needle!r}) not found in URL."
                )

            result["download_url"] = substituted_url
            result["version"] = version_override

            channel_latest = version_override.strip() == manifest_version.strip()

            head_response = session.head(substituted_url, allow_redirects=True)
            if not head_response.ok:
                raise ArtifactNotAvailableError(
                    f"Artifact not available at {substituted_url!r}: HTTP {head_response.status_code}"
                )

            return ReleaseChannelResult(**result, channel_latest=channel_latest)

        return ReleaseChannelResult(**result)


def _connect_daily_resolver(field: str) -> resolvers.ChainedResolver:
    """Resolve a field from the matching Connect Daily platform package."""
    return resolvers.ChainedResolver(
        [
            resolvers.StringMapPathResolver(["packages"]),
            resolvers.ArrayPropertyResolver("platform", "{connect_daily_os_name}/{arch_identifier}"),
            resolvers.StringMapPathResolver([field]),
        ]
    )


def _package_manager_resolver_map() -> OrderedDict[str, resolvers.AbstractResolver | str]:
    """Return Package Manager's ordered version and download URL resolvers."""
    return OrderedDict(
        [
            ("version", resolvers.TextResolver()),
            (
                "download_url",
                "https://cdn.posit.co/package-manager/{os.packageSuffix}/{arch_identifier}/"
                "rstudio-pm{os.packageVersionSeparator}{url_safe_version}{os.packageArchSeparator}"
                "{arch_identifier}.{os.packageSuffix}",
            ),
        ]
    )


def _workbench_version_url_encoding(version: str) -> str:
    """Workbench artifact URLs use '-' where the build version has '+'."""
    return version.replace("+", "-")


class WorkbenchBranchPath(ReleaseChannelPath):
    def __init__(self):
        super().__init__("https://dailies.rstudio.com/rstudio/{release_branch}/index.json", {})

    def get(self, metadata: dict, version_override: str | None = None) -> ReleaseChannelResult:
        product = metadata["workbench_product_key"]
        platform = metadata["workbench_platform_key"]
        branch = metadata["release_branch"]
        context = f"branch {branch!r}, product {product!r}, platform {platform!r}"
        session = cached_session()

        def artifact(response) -> ReleaseChannelResult | None:
            response.raise_for_status()
            entry = response.json().get("products", {}).get(product, {}).get("platforms", {}).get(platform)
            if not entry:
                return None
            return ReleaseChannelResult(version=entry.get("version"), download_url=entry.get("link"))

        head = artifact(session.get(self.channel_url.format(release_branch=quote(branch, safe=""))))
        if version_override is None:
            if head is None:
                raise ValueError(f"No Workbench artifact for {context}")
            return head

        if head is not None and head.version == version_override:
            latest = True
            url = str(head.download_url)
        else:
            latest = False
            build = quote(version_override, safe="+")
            response = session.get(f"https://dailies.rstudio.com/api/v1/build/{build}/index.json")
            exact = None if response.status_code == 404 else artifact(response)
            if exact is not None and exact.version == version_override:
                url = str(exact.download_url)
            elif head is not None and (needle := _workbench_version_url_encoding(head.version)) in str(
                head.download_url
            ):
                url = str(head.download_url).replace(needle, _workbench_version_url_encoding(version_override))
            else:
                raise VersionSubstitutionError(
                    f"Cannot resolve pinned Workbench version {version_override!r}: {context}"
                )

        result = ReleaseChannelResult(version=version_override, download_url=HttpUrl(url), channel_latest=latest)
        probe = session.head(url, allow_redirects=True)
        if not probe.ok:
            raise ArtifactNotAvailableError(
                f"Workbench version {version_override!r} unavailable for {context}: HTTP {probe.status_code} at {url!r}"
            )
        return result


# This map connects products to their respective release channels. Each release channel has a ReleaseChannelPath object
# that defines one URL to fetch data from and a map of resolvers that can be used to extract a specified property
# from the fetched data as it is expected to be formatted.
product_release_channel_url_map = {
    ProductEnum.CONNECT: {
        ReleaseChannelEnum.RELEASE: ReleaseChannelPath(
            DOWNLOADS_JSON_URL,
            {
                "version": resolvers.StringMapPathResolver(["connect", "installer", "{download_json_os}", "version"]),
                "download_url": resolvers.StringMapPathResolver(["connect", "installer", "{download_json_os}", "url"]),
            },
        ),
        ReleaseChannelEnum.DAILY: ReleaseChannelPath(
            CONNECT_DAILY_URL,
            {
                "version": _connect_daily_resolver("version"),
                "download_url": _connect_daily_resolver("url"),
                "primary_version": _connect_daily_resolver("primary_version"),
            },
        ),
    },
    ProductEnum.PACKAGE_MANAGER: {
        ReleaseChannelEnum.RELEASE: ReleaseChannelPath(
            DOWNLOADS_JSON_URL,
            {
                "version": resolvers.StringMapPathResolver(["rspm", "installer", "{download_json_os}", "version"]),
                "download_url": resolvers.StringMapPathResolver(["rspm", "installer", "{download_json_os}", "url"]),
            },
        ),
        ReleaseChannelEnum.PREVIEW: ReleaseChannelPath(
            PACKAGE_MANAGER_PREVIEW_URL,
            _package_manager_resolver_map(),
            version_templatable=True,
        ),
        ReleaseChannelEnum.DAILY: ReleaseChannelPath(
            PACKAGE_MANAGER_DAILY_URL,
            _package_manager_resolver_map(),
            version_templatable=True,
        ),
    },
    ProductEnum.WORKBENCH: {
        ReleaseChannelEnum.PREVIEW: WorkbenchBranchPath(),
        ReleaseChannelEnum.DAILY: WorkbenchBranchPath(),
        ReleaseChannelEnum.RELEASE: ReleaseChannelPath(
            DOWNLOADS_JSON_URL,
            {
                "version": resolvers.StringMapPathResolver(
                    ["rstudio", "pro", "stable", "server", "installer", "{download_json_os}", "version"]
                ),
                "download_url": resolvers.StringMapPathResolver(
                    ["rstudio", "pro", "stable", "server", "installer", "{download_json_os}", "url"]
                ),
            },
        ),
    },
    ProductEnum.WORKBENCH_SESSION: {
        ReleaseChannelEnum.PREVIEW: WorkbenchBranchPath(),
        ReleaseChannelEnum.DAILY: WorkbenchBranchPath(),
        ReleaseChannelEnum.RELEASE: ReleaseChannelPath(
            DOWNLOADS_JSON_URL,
            {
                "version": resolvers.StringMapPathResolver(
                    ["rstudio", "pro", "stable", "session", "installer", "{download_json_os}", "version"]
                ),
                "download_url": resolvers.StringMapPathResolver(
                    ["rstudio", "pro", "stable", "session", "installer", "{download_json_os}", "url"]
                ),
            },
        ),
    },
}


def _parse_download_json_os_identifier(_os: BuildOS, product: ProductEnum) -> str:
    """We have little standardization on how OSes are named product to product. This function will attempt to
    resolve to the correct one based on the given product and OS.
    """
    debian_to_ubuntu_codename = {
        "bookworm": "noble",
        "bullseye": "jammy",
        "buster": "focal",
    }
    if _os.family == OSFamilyEnum.DEBIAN_LIKE:
        if product == ProductEnum.PACKAGE_MANAGER and (
            (_os.name.lower() == "ubuntu" and int(_os.majorVersion) > 22)
            or (_os.name.lower() == "debian" and int(_os.majorVersion) > 11)
        ):
            return "ubuntu64"
        elif _os.name.lower() == "ubuntu":
            return _os.codename or "multi"
        elif _os.name.lower() == "debian":
            return debian_to_ubuntu_codename.get(_os.codename or "", "multi")
    elif _os.family == OSFamilyEnum.SUSE_LIKE:
        return "opensuse" + _os.version
    elif _os.family == OSFamilyEnum.REDHAT_LIKE:
        if product == ProductEnum.CONNECT:
            if _os.version == "8":
                return "redhat8"
            elif _os.version == "9":
                return "rhel9"
        elif product == ProductEnum.PACKAGE_MANAGER:
            if _os.version == "7":
                return "rhel7_64"
            elif _os.version == "8":
                return "fedora28"
            elif _os.version == "9":
                return "rhel9"
        elif product == ProductEnum.WORKBENCH or product == ProductEnum.WORKBENCH_SESSION:
            return "rhel" + _os.version

    # Return multi if we can't resolve to a specific OS, this does work for some products
    return "multi"


def _make_resolver_metadata(_os: BuildOS, product: ProductEnum):
    """Generates a set of metadata used in string formatting with the given OS and Product."""
    # FIXME: This does not take into account RHEL-based OS notations (x86_64 or aarch64). These may need to be set at
    #        buildtime using bash expressions.

    arch_identifier = "amd64"
    if _os.family == OSFamilyEnum.REDHAT_LIKE:
        arch_identifier = "x86_64"

    meta = {
        "os": _os,
        "download_json_os": _parse_download_json_os_identifier(_os, product),
        "arch_identifier": arch_identifier,
    }

    if product == ProductEnum.CONNECT:
        connect_daily_os_name = _os.name.lower() + _os.majorVersion
        if _os.family == OSFamilyEnum.REDHAT_LIKE:
            if _os.majorVersion == "8":
                connect_daily_os_name = "el8"
            if _os.majorVersion == "9":
                connect_daily_os_name = "el9"
        if _os.family == OSFamilyEnum.DEBIAN_LIKE and _os.name.lower() == "debian":
            connect_daily_os_name = "ubuntu" + str(int(_os.majorVersion) * 2)
        meta["connect_daily_os_name"] = connect_daily_os_name

    if product in (ProductEnum.WORKBENCH, ProductEnum.WORKBENCH_SESSION):
        # Keys used by the release index API build manifest.
        dev_arch = "x86_64" if _os.family in (OSFamilyEnum.REDHAT_LIKE, OSFamilyEnum.SUSE_LIKE) else "amd64"
        meta["workbench_product_key"] = "session" if product == ProductEnum.WORKBENCH_SESSION else "workbench"
        # Session Init ships one multi-distro tarball per architecture; the builder OS does not select it.
        if product == ProductEnum.WORKBENCH_SESSION:
            meta["workbench_platform_key"] = "multi-x86_64"
        else:
            meta["workbench_platform_key"] = f"{meta['download_json_os']}-{dev_arch}"

    return meta


def get_product_artifact_by_channel(
    product: ProductEnum,
    channel: ReleaseChannelEnum,
    os: BuildOS,
    version_override: str | None = None,
    release_branch: str = "latest",
    platform: TargetPlatform = TargetPlatform.LINUX_AMD64,
) -> ReleaseChannelResult:
    """Fetches the version and download URL for a given product, release channel, and OS.

    Honors a frozen plan (see ``frozen``): replays it when BAKERY_FROZEN_ARTIFACTS is set, and records the outcome
    when a matrix sidecar is being written.
    """
    if product not in product_release_channel_url_map:
        raise ValueError(f"Product {product} is not supported.")
    if channel not in product_release_channel_url_map[product]:
        raise ValueError(f"Channel {channel} is not supported for product {product}.")
    key = frozen.make_key(product, channel, os, version_override, release_branch, platform)
    table = frozen.replay_table()
    if table is not None:
        entry = frozen.replay(table, key)
        frozen.record(key, entry.get("result"), entry.get("error"))
        if "error" in entry:
            raise ValueError(entry["error"])
        return ReleaseChannelResult.model_validate(entry["result"])
    try:
        result = _resolve_product_artifact(product, channel, os, version_override, release_branch, platform)
    except (ValueError, requests.RequestException) as e:
        frozen.record(key, error=str(e))
        raise
    frozen.record(key, result.model_dump(mode="json", exclude={"architecture_generalized_download_url"}))
    return result


def _resolve_product_artifact(
    product: ProductEnum,
    channel: ReleaseChannelEnum,
    os: BuildOS,
    version_override: str | None,
    release_branch: str,
    platform: TargetPlatform,
) -> ReleaseChannelResult:

    metadata = _make_resolver_metadata(os, product)
    metadata["release_branch"] = release_branch
    if "workbench_platform_key" in metadata and platform == TargetPlatform.LINUX_ARM64:
        metadata["workbench_platform_key"] = metadata["workbench_platform_key"].rsplit("-", 1)[0] + "-arm64"

    return product_release_channel_url_map[product][channel].get(metadata, version_override)
