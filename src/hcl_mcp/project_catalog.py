"""Versioned scene-port profiles from native examples and installation observations."""

from copy import deepcopy

from hcl_mcp.project_models import ProjectCatalog

SOURCE = "https://github.com/furoute/H3C-Networking-Virtual/tree/12dd667692a4b98fbab8eea0f112c9b9b53467bc"
LEGACY_MODELS = {
    "S6850": {
        "slot0": "S5800 384",
        "ports": [
            "GE_0/1",
            "GE_0/2",
            "GE_0/3",
            "GE_0/4",
            "XGE_0/49",
            "XGE_0/50",
            "XGE_0/51",
            "XGE_0/52",
            "FGE_0/53",
            "FGE_0/54",
        ],
    },
    "S5820V2-54QS-GE": {"slot0": "S5800 384", "ports": ["GE_0/1", "GE_0/2", "GE_0/3"]},
    "VSR-88": {"slot0": "MSR36 1024", "ports": ["GE_0/0", "GE_0/1", "GE_0/2"]},
    "PC": {"slot0": "PC 250", "ports": ["GE_0/1"]},
    "F1060": {
        "slot0": "F1060 4096",
        "ports": ["GE_0/0", "GE_0/20", "GE_0/21", "GE_0/22", "GE_0/23"],
    },
}
TARGET_MODELS = {
    **deepcopy(LEGACY_MODELS),
    "MSR36-20": {"slot0": "MSR36 1024"},
    "Server": {"slot0": "Server 250", "ports": ["GE_0/1"]},
}
for _model in ("MSR36-20", "VSR-88"):
    TARGET_MODELS[_model]["ports"] = [f"GE_0/{n}" for n in (0, 1, 2, 7, 8, 9, 10)] + [
        f"Ser_0/{n}" for n in range(3, 7)
    ]
for _model in ("S6850", "S5820V2-54QS-GE"):
    TARGET_MODELS[_model]["ports"] = (
        ["M-GE_0/0"]
        + [f"GE_0/{n}" for n in range(1, 49)]
        + [f"XGE_0/{n}" for n in range(49, 53)]
        + [f"FGE_0/{n}" for n in (53, 54)]
    )
TARGET_MODELS["F1060"]["ports"] = [f"GE_0/{n}" for n in range(24)]
PROFILES = {
    "3.0.1": {
        "catalog_version": "observed-1",
        "models": LEGACY_MODELS,
        "format_source": SOURCE,
        "project_directories": (),
    },
    "5.10.4": {
        "catalog_version": "installation-5.10.4-1",
        "models": TARGET_MODELS,
        "format_source": "HCL 5.10.4 saved skeleton and installed deviceInfo.ini, session c4190319 (2026-12-03)",
        "project_directories": ("DeviceConfig", "ConfigDisk", "SerialFile"),
    },
}
NOTICE = (
    "Offline native .net generation and file-structure validation. "
    "HCL GUI opening, installed images, device startup and traffic require target-host acceptance."
)


def profile(version):
    return PROFILES[ProjectCatalog(target_version=version).target_version]


def catalog(target_version="3.0.1"):
    selected = profile(target_version)
    return {
        "target_version": target_version,
        "supported_versions": list(PROFILES),
        "format": "hcl-net-" + target_version,
        "catalog_version": selected["catalog_version"],
        "models": [
            {"model": name, **deepcopy(fields)} for name, fields in selected["models"].items()
        ],
        "ports_scope": "observed_subset_only"
        if target_version == "3.0.1"
        else "installed_board_ports",
        "port_namespace": "native_scene",
        "slot_defaults_scope": "generation_defaults",
        "format_source": selected["format_source"],
        "hcl_runtime_verified": False,
        "notice": NOTICE,
    }
