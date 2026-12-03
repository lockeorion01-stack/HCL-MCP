"""Read-only environment profiles and an explicit software-only lifecycle driver."""

from __future__ import annotations

import os
import platform
import re
from copy import deepcopy
from pathlib import Path
from typing import Literal

from pydantic import Field, field_validator

from hcl_mcp.backends import DemoBackend
from hcl_mcp.comware import parse_ospf_peers, parse_routing_table
from hcl_mcp.errors import DomainError
from hcl_mcp.lab_project import tree_digest
from hcl_mcp.models import Identifier, Model
from hcl_mcp.storage import digest, now


class RuntimeProfile(Model):
    id: Identifier
    revision: str = Field(default="1", min_length=1, max_length=40)
    driver: Literal["test", "hcl"]
    run_root: Path
    template_path: Path | None = None
    template_digest: str | None = Field(default=None, pattern=r"^[a-f0-9]{64}$")
    hcl_executable: Path | None = None
    hypervisor_executable: Path | None = None
    image_paths: list[Path] = Field(default_factory=list, max_length=16)
    session_mode: Literal["logged_in", "headless"] = "logged_in"

    @field_validator("run_root", "template_path", "hcl_executable", "hypervisor_executable")
    @classmethod
    def absolute_path(cls, value):
        if value is not None and not value.is_absolute():
            raise ValueError("Runtime paths must be absolute")
        return value

    @field_validator("image_paths")
    @classmethod
    def absolute_images(cls, values):
        if any(not path.is_absolute() for path in values):
            raise ValueError("Image paths must be absolute")
        return values

    @property
    def content_digest(self):
        return digest(self.model_dump(mode="json"))


def validate_profile(settings, profile):
    root = settings.allowed_path(profile.run_root)
    if not root.is_dir():
        raise DomainError(
            "RUNTIME_ROOT_INVALID", "Run root must be an existing authorized directory"
        )
    if profile.template_path:
        source = settings.allowed_path(profile.template_path)
        if root.is_relative_to(source) or source.is_relative_to(root):
            raise DomainError(
                "TEMPLATE_INVALID", "Template and run directories must not contain one another"
            )
        actual = tree_digest(source)
        if profile.template_digest and profile.template_digest != actual:
            raise DomainError("TEMPLATE_STALE", "Registered template changed")
        profile.template_digest = actual
    return profile


def inspect_runtime(profile=None):
    def asset(path):
        if path is None:
            return {"path": None, "exists": False}
        return {
            "path": str(path),
            "exists": path.is_file(),
            "bytes": path.stat().st_size if path.is_file() else None,
            "file_version": _file_version(path) if path.is_file() else None,
        }

    candidates = []
    for base in dict.fromkeys(
        filter(None, (os.environ.get("ProgramFiles"), os.environ.get("ProgramFiles(x86)")))
    ):
        for suffix in ("H3C/HCL/HCL.exe", "H3C/H3C Cloud Lab/HCL.exe"):
            path = Path(base) / suffix
            if path.is_file():
                candidates.append(str(path))
    test = profile is not None and profile.driver == "test"
    return {
        "observed_at": now(),
        "windows": platform.system() == "Windows",
        "os": platform.platform(),
        "hcl_candidates": candidates,
        "profile": profile.model_dump(mode="json") if profile else None,
        "hcl_executable": asset(profile.hcl_executable if profile else None),
        "hypervisor_executable": asset(profile.hypervisor_executable if profile else None),
        "images": [asset(path) for path in profile.image_paths] if profile else [],
        "execution_scope": "test" if test else "live",
        "software_test_driver": "supported" if test else "not_selected",
        "native_lifecycle": "unverified",
        "ready": test,
        "hcl_runtime_verified": False,
        "gaps": []
        if test
        else ["Native HCL lifecycle and image compatibility require real-host evidence"],
    }


def _file_version(path):
    """Read Windows file metadata without executing an untrusted application."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes

    class FixedInfo(ctypes.Structure):
        _fields_ = [
            (name, wintypes.DWORD)
            for name in (
                "signature",
                "structure_version",
                "file_ms",
                "file_ls",
                "product_ms",
                "product_ls",
                "flags_mask",
                "flags",
                "os",
                "type",
                "subtype",
                "date_ms",
                "date_ls",
            )
        ]

    library = ctypes.WinDLL("version", use_last_error=True)
    library.GetFileVersionInfoSizeW.argtypes = [wintypes.LPCWSTR, ctypes.POINTER(wintypes.DWORD)]
    library.GetFileVersionInfoSizeW.restype = wintypes.DWORD
    library.GetFileVersionInfoW.argtypes = [
        wintypes.LPCWSTR,
        wintypes.DWORD,
        wintypes.DWORD,
        ctypes.c_void_p,
    ]
    library.GetFileVersionInfoW.restype = wintypes.BOOL
    library.VerQueryValueW.argtypes = [
        ctypes.c_void_p,
        wintypes.LPCWSTR,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(wintypes.UINT),
    ]
    library.VerQueryValueW.restype = wintypes.BOOL
    ignored = wintypes.DWORD()
    size = library.GetFileVersionInfoSizeW(str(path), ctypes.byref(ignored))
    if not size or size > 1024 * 1024:
        return None
    buffer = ctypes.create_string_buffer(size)
    if not library.GetFileVersionInfoW(str(path), 0, size, buffer):
        return None
    pointer, length = ctypes.c_void_p(), wintypes.UINT()
    if not library.VerQueryValueW(
        buffer, "\\", ctypes.byref(pointer), ctypes.byref(length)
    ) or length.value < ctypes.sizeof(FixedInfo):
        return None
    info = ctypes.cast(pointer, ctypes.POINTER(FixedInfo)).contents
    if info.signature != 0xFEEF04BD:
        return None
    return ".".join(
        map(
            str,
            (info.file_ms >> 16, info.file_ms & 65535, info.file_ls >> 16, info.file_ls & 65535),
        )
    )


class FixtureBackend(DemoBackend):
    """Synthetic observation replay for orchestration tests, never network proof."""

    def __init__(self, store, observations):
        super().__init__(store)
        self.observations = deepcopy(observations)

    def ospf_peers(self, lab, device):
        output = self.observations[device.id]["ospf"]
        return {
            **parse_ospf_peers(output),
            "output": output,
            "execution_scope": "test",
            "live_verified": False,
        }

    def routing_table(self, lab, device):
        output = self.observations[device.id]["routes"]
        return {
            **parse_routing_table(output),
            "output": output,
            "execution_scope": "test",
            "live_verified": False,
        }

    def probe(self, lab, device, probe):
        output = self.observations[device.id]["ping"]
        match = re.search(r"([\d.]+)% packet loss", output)
        status = "unknown" if not match else ("passed" if float(match[1]) == 0 else "failed")
        return {
            "kind": "traffic",
            "status": status,
            "required": probe.required,
            "target": str(probe.target),
            "source_device": device.id,
            "output": output,
            "execution_scope": "test",
            "live_verified": False,
        }


class TestRuntimeDriver:
    def __init__(self, store, run_id, profile, scenario):
        if profile.driver != "test":
            raise DomainError("LIFECYCLE_UNVERIFIED", "Real HCL lifecycle driver is not enabled")
        self.store, self.run_id = store, run_id
        self.profile, self.scenario = profile, scenario

    def observe(self):
        try:
            return self.store.get("runtime_state", self.run_id)
        except DomainError as exc:
            if exc.code != "NOT_FOUND":
                raise
            return {
                "run_id": self.run_id,
                "opened": False,
                "running": False,
                "execution_scope": "test",
                "hcl_runtime_verified": False,
            }

    def open_project(self, project):
        if tree_digest(Path(project["project_path"])) != project["project_digest"]:
            raise DomainError("PROJECT_STALE", "Working project changed")
        state = self.observe()
        state.update(opened=True, project_path=project["project_path"], profile_id=self.profile.id)
        self.store.put("runtime_state", self.run_id, state, replace=True)
        return state

    def start_devices(self):
        state = self.observe()
        if not state["opened"]:
            raise DomainError("PROJECT_NOT_OPEN", "Open the test bundle first")
        state["running"] = True
        self.store.put("runtime_state", self.run_id, state, replace=True)
        return state

    def stop_devices(self):
        state = self.observe()
        state.update(running=False, opened=False)
        self.store.put("runtime_state", self.run_id, state, replace=True)
        return state

    def cold_reopen(self, lab, project):
        self.stop_devices()
        for device in lab.devices:
            key = f"{lab.id}:{device.id}"
            state = self.store.get("demo_state", key)
            if state["startup"] is None:
                raise DomainError("MISSING_STARTUP", "No saved test configuration")
            state["running"] = deepcopy(state["startup"])
            self.store.put("demo_state", key, state, lab.id, replace=True)
        self.open_project(project)
        return self.start_devices()

    def backend(self):
        return FixtureBackend(self.store, self.scenario.observations)
