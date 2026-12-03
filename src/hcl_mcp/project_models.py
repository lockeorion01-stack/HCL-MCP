"""Bounded inputs for offline native HCL canvas generation."""

from __future__ import annotations

from typing import Annotated, Literal

from pydantic import Field, field_validator, model_validator

from hcl_mcp.models import Identifier, Model

Coordinate = Annotated[float, Field(ge=-100000, le=100000)]
ProjectVersion = Literal["3.0.1", "5.10.4"]
Sha256 = Annotated[str, Field(pattern=r"^[a-f0-9]{64}$")]
NativePort = Annotated[str, Field(pattern=r"^[A-Za-z][A-Za-z0-9_-]*(?:/\d+)+$", max_length=60)]


class CanvasDevice(Model):
    id: Identifier
    name: Identifier
    model: str = Field(min_length=1, max_length=80)
    x: Coordinate | None = None
    y: Coordinate | None = None

    @model_validator(mode="after")
    def coordinates(self):
        if (self.x is None) != (self.y is None):
            raise ValueError("Provide both x and y, or neither for automatic layout")
        return self


class CanvasEnd(Model):
    device: Identifier
    port: NativePort | None = Field(
        default=None,
        description="Optional native canvas port. Omit to allocate a compatible unused data port during preview.",
    )


class CanvasLink(Model):
    a: CanvasEnd
    b: CanvasEnd


class CanvasNote(Model):
    text: str = Field(min_length=1, max_length=300)
    x: Coordinate
    y: Coordinate

    @field_validator("text")
    @classmethod
    def printable(cls, value):
        if any(ord(c) < 32 or ord(c) == 127 for c in value):
            raise ValueError("Canvas text must be a single printable line")
        return value


class ProjectCatalog(Model):
    target_version: ProjectVersion = "3.0.1"


class ProjectRequest(ProjectCatalog):
    name: str = Field(min_length=1, max_length=120)
    directory_name: Identifier = Field(description="New directory and .net basename; no overwrite")
    output_parent: str = Field(
        min_length=1, max_length=2000, description="Existing authorized directory"
    )
    devices: list[CanvasDevice] = Field(min_length=1, max_length=64)
    links: list[CanvasLink] = Field(default_factory=list, max_length=256)
    notes: list[CanvasNote] = Field(default_factory=list, max_length=100)
    layout: Literal["grid", "circle"] = "grid"

    @field_validator("name")
    @classmethod
    def printable(cls, value):
        return CanvasNote.printable(value)

    @field_validator("directory_name")
    @classmethod
    def portable_filename(cls, value):
        if value.upper() in {
            "CON",
            "PRN",
            "AUX",
            "NUL",
            *[f"{p}{n}" for p in ("COM", "LPT") for n in range(1, 10)],
        }:
            raise ValueError("Reserved Windows filename")
        return value

    @model_validator(mode="after")
    def topology(self):
        devices = {d.id: d for d in self.devices}
        if len(devices) != len(self.devices) or len(
            {d.name.casefold() for d in self.devices}
        ) != len(devices):
            raise ValueError("Device IDs and case-insensitive names must be unique")
        used = set()
        for link in self.links:
            if link.a.device == link.b.device:
                raise ValueError("Self links are unsupported")
            for end in (link.a, link.b):
                if end.device not in devices:
                    raise ValueError("Link references an unknown device")
                if end.port is None:
                    continue
                key = (end.device, end.port)
                if key in used:
                    raise ValueError("Native port is already connected")
                used.add(key)
        return self


class ProjectGenerate(ProjectRequest):
    request_digest: str = Field(
        pattern=r"^[a-f0-9]{64}$", description="Exact digest from hcl_preview_project"
    )


class ProjectFileCheck(Model):
    project_file: str = Field(
        min_length=1, max_length=2000, description="Absolute .net file in a project root"
    )
    expected_version: ProjectVersion | None = None
    expected_sha256: Sha256 | None = Field(
        default=None, description="SHA-256 of the reviewed .net bytes"
    )
    expected_topology_digest: Sha256 | None = Field(
        default=None, description="Digest of devices, positions and native endpoints from preview"
    )
