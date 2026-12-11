import logging
import os
from pathlib import Path
from typing import Annotated, Any

import python_on_whales
from pydantic import BaseModel, Field, field_serializer

from posit_bakery.config.image.build_os import TargetPlatform, DEFAULT_PLATFORMS
from posit_bakery.image.image_target import ImageTarget
from posit_bakery.settings import SETTINGS


class BakeGroup(BaseModel):
    """Represents a group of targets in a Docker Bake plan."""

    targets: Annotated[list[str], Field(default_factory=list, description="List of target UIDs in this group.")]


class BakeTarget(BaseModel):
    """Represents a target for building a Docker image in a Docker Bake plan."""

    image_name: Annotated[
        str, Field(exclude=True, description="Name of the image.", examples=["package-manager", "workbench"])
    ]
    image_version: Annotated[str, Field(exclude=True, description="Version of the image.", examples=["1.0.0"])]
    image_variant: Annotated[
        str | None,
        Field(default=None, exclude=True, description="Variant of the image.", examples=["Standard", "Minimal"]),
    ]
    image_os: Annotated[
        str | None,
        Field(
            default=None,
            exclude=True,
            description="Operating system of the image.",
            examples=["Ubuntu 24.04", "Rocky 11"],
        ),
    ]

    context: Annotated[
        Path | str,
        Field(
            default=".",
            description="Path to the build context path relative to the plan's context path. Typically this is the "
            "current working directory or '.'.",
        ),
    ]
    dockerfile: Annotated[Path | str, Field(description="Path to the Containerfile relative to the context.")]
    labels: Annotated[dict[str, str], Field(description="Labels to apply to the image.")]
    tags: Annotated[list[str], Field(description="Tags to apply to the image.")]
    args: Annotated[dict[str, str], Field(default_factory=dict, description="Build arguments for the image build.")]
    target: Annotated[
        str | None,
        Field(default=None, description="Target build stage for the Docker --target flag."),
    ]
    platforms: Annotated[
        list[TargetPlatform],
        Field(default=DEFAULT_PLATFORMS, description="Target platforms to build the image for."),
    ]
    cache_from: Annotated[
        list | None,
        Field(
            default_factory=list,
            description="Cache sources for the image build.",
            exclude_if=lambda v: len(v) == 0,
            serialization_alias="cache-from",
        ),
    ]
    cache_to: Annotated[
        list,
        Field(
            default_factory=list,
            description="Cache destinations for the image build.",
            exclude_if=lambda v: len(v) == 0,
            serialization_alias="cache-to",
        ),
    ]
    output: Annotated[
        list[dict],
        Field(
            default_factory=list,
            description="Output configuration for the image build.",
            exclude_if=lambda v: len(v) == 0,
        ),
    ]
    secret: Annotated[
        list[dict],
        Field(
            default_factory=list,
            description="Build secrets for the image build, each formatted as "
            "`{'type': 'env', 'id': <id>, 'env': <envVar>}`.",
            exclude_if=lambda v: len(v) == 0,
        ),
    ]

    @field_serializer("dockerfile", "context", when_used="json")
    @staticmethod
    def serialize_path(value: Path | str) -> str:
        """Serialize Path or str to a string for JSON output.

        :param value: The Path or str to serialize.

        :return: The string representation of the path.
        """
        return str(value)

    @classmethod
    def from_image_target(
        cls, image_target: ImageTarget, platforms: list[str] | None = None, push: bool = False
    ) -> "BakeTarget":
        """Create a BakeTarget from an ImageTarget.

        :param image_target: The ImageTarget to create a BakeTarget from.
        :param platforms: Optional platform override (e.g., from CLI --platform flag). When provided, this takes
            precedence over the image target's OS platform configuration for cache tag generation.
        :param push: If True, include cache-to in the target to push cache layers to the registry.
        """
        kwargs = {"tags": image_target.tags.as_strings()}
        effective_platforms = image_target.effective_platforms(platforms)
        cache_platform = effective_platforms[0] if len(effective_platforms) == 1 else None
        cache_name = image_target.cache_name(platform=cache_platform)
        if cache_name is not None:
            kwargs["cache_from"] = [{"type": "registry", "ref": cache_name}]
            if push:
                kwargs["cache_to"] = [
                    {
                        "type": "registry",
                        "ref": cache_name,
                        "mode": "max",
                        "compression": "zstd",
                        "oci-mediatypes": "true",
                    }
                ]

        if image_target.temp_name is not None:
            kwargs["tags"] = [image_target.temp_name]

        secrets = [s.as_bake_json() for s in image_target.resolved_build_secrets]
        if secrets:
            kwargs["secret"] = secrets

        return cls(
            image_name=image_target.image_name,
            image_version=image_target.image_version.name,
            image_variant=image_target.image_variant.name if image_target.image_variant else None,
            image_os=image_target.image_os.name if image_target.image_os else None,
            dockerfile=image_target.containerfile,
            labels=image_target.labels,
            args=image_target.build_args,
            target=image_target.build_target,
            platforms=effective_platforms,
            **kwargs,
        )


class BakePlan(BaseModel):
    """Represents a JSON bake plan for building Docker images using Docker Bake."""

    context: Annotated[Path, Field(exclude=True, description="Absolute path to the build context directory.")]
    group: Annotated[dict[str, BakeGroup], Field(description="Groups of targets for the bake plan.")]
    target: Annotated[dict[str, BakeTarget], Field(description="Targets in the bake plan.")]

    @property
    def bake_file(self) -> Path:
        """Return the path to the bake file in the context directory."""
        return (self.context / ".bakery-bake.json").resolve()

    @staticmethod
    def update_groups(
        groups: dict[str, BakeGroup], uid: str, image_name: str, image_variant: str
    ) -> dict[str, BakeGroup]:
        """Update the default, image name, and image variant groups with the given UID.

        :param groups: The current groups of targets.
        :param uid: The unique identifier for the target.
        :param image_name: The name of the image.
        :param image_variant: The variant of the image.

        :return: The updated groups with the new target added.
        """
        groups["default"].targets.append(uid)

        if image_name not in groups:
            groups[image_name] = BakeGroup(targets=[])
        groups[image_name].targets.append(uid)

        if image_variant is not None:
            if image_variant not in groups:
                groups[image_variant] = BakeGroup(targets=[])
            groups[image_variant].targets.append(uid)

        return groups

    @classmethod
    def from_image_targets(
        cls, context: Path, image_targets: list[ImageTarget], platforms: list[str] | None = None, push: bool = False
    ) -> "BakePlan":
        """Create a BakePlan from a list of ImageTarget objects.

        :param context: The absolute path to the build context directory.
        :param image_targets: A list of ImageTarget objects to include in the bake plan.
        :param platforms: Optional platform override (e.g., from CLI --platform flag). When provided, this takes
            precedence over each image target's OS platform configuration for cache tag generation.
        :param push: If True, include cache-to in bake targets to push cache layers to the registry.

        :return: A BakePlan object containing the context, groups, and targets.
        """
        groups: dict[str, BakeGroup] = {
            "default": BakeGroup(targets=[]),
        }
        targets: dict[str, BakeTarget] = {}

        for image_target in image_targets:
            bake_target = BakeTarget.from_image_target(image_target=image_target, platforms=platforms, push=push)
            groups = cls.update_groups(
                groups=groups,
                uid=image_target.uid,
                image_name=bake_target.image_name,
                image_variant=bake_target.image_variant,
            )

            targets[image_target.uid] = bake_target

        return cls(context=context, group=groups, target=targets)

    def write(self):
        """Write the bake plan to a file in the context directory."""
        with open(self.bake_file, "w") as f:
            f.write(self.model_dump_json(indent=2, exclude_none=True, by_alias=True))

    def remove(self):
        """Delete the bake plan file if it exists."""
        self.bake_file.unlink(missing_ok=True)

    @staticmethod
    def _set_opts_dict_to_str(set_opts: dict[str, Any]) -> dict[str, str]:
        """Convert a dictionary of set options to a comma-delimited, key=value string format for Docker Buildx Bake.

        :param set_opts: A dictionary of set options to convert.

        :return: A dictionary of set options with string values.
        """
        for opt, data in set_opts.items():
            if isinstance(data, list):
                set_opts[opt] = ",".join(data)
            elif isinstance(data, dict):
                set_opts[opt] = ",".join(f"{k}={v}" for k, v in data.items())
            else:
                set_opts[opt] = str(data)

        return set_opts

    def build(
        self,
        load: bool = True,
        push: bool = False,
        pull: bool = False,
        cache: bool = True,
        cache_from: str | None = None,
        cache_to: str | None = None,
        platforms: list[str] | None = None,
        set_opts: dict[str, Any] | None = None,
        clean_bakefile: bool = True,
        metadata_file: Path | None = None,
    ):
        """Run the bake plan to build all targets.

        :param metadata_file: Optional path to write JSON build metadata to. Passed through to
            `docker buildx bake --metadata-file`, which writes one entry per bake target, keyed
            by the same target name used in the bake plan (i.e. the image target UID).
        """
        original_cwd = os.getcwd()
        os.chdir(self.context)

        self.write()

        _set = {}
        if platforms:
            # Per target: a global override would broaden targets that cover fewer platforms.
            for name, target in self.target.items():
                narrowed = [p for p in target.platforms if p in platforms]
                if narrowed:
                    _set[f"{name}.platform"] = ",".join(narrowed)
        if cache_from:
            _set["*.cache-from"] = cache_from
        if cache_to:
            _set["*.cache-to"] = cache_to
        if set_opts:
            _set.update(set_opts)
        _set = self._set_opts_dict_to_str(_set)

        python_on_whales.docker.buildx.bake(
            files=[self.bake_file.name],
            load=load,
            push=push,
            pull=pull,
            cache=cache,
            set=_set,
            metadata_file=metadata_file,
            progress=False if SETTINGS.log_level >= logging.ERROR else "auto",
        )
        if clean_bakefile:
            self.remove()

        os.chdir(original_cwd)
