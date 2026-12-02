from __future__ import annotations

import json
import math
import os
from dataclasses import dataclass
from pathlib import Path

from hcl_mcp.errors import DomainError
from hcl_mcp.storage import private_directory


@dataclass(frozen=True)
class Settings:
    home: Path
    roots: tuple[Path, ...] = ()
    device_timeout: float = 45

    def __post_init__(self):
        if not math.isfinite(self.device_timeout) or not 5 <= self.device_timeout <= 180:
            raise DomainError("INVALID_SETTINGS", "device_timeout must be 5..180 seconds")

    @classmethod
    def load(cls, home=None):
        default = Path(os.environ.get("LOCALAPPDATA", Path.home() / ".local/share")) / "HclMcp"
        root = Path(home or os.environ.get("HCL_MCP_HOME", default)).resolve()
        path = root / "settings.json"
        if not path.is_file():
            raise DomainError("NOT_INITIALIZED", "Run hcl-mcp init --root <lab-directory> first")
        data = json.loads(path.read_text(encoding="utf-8"))
        return cls(
            root,
            tuple(Path(p).resolve() for p in data["roots"]),
            float(data.get("device_timeout", 45)),
        )

    def initialize(self):
        private_directory(self.home)
        (self.home / "settings.json").write_text(
            json.dumps(
                {
                    "roots": [str(p.resolve()) for p in self.roots],
                    "device_timeout": self.device_timeout,
                },
                indent=2,
            ),
            encoding="utf-8",
        )

    def allowed_path(self, raw):
        path = Path(raw).resolve(strict=True)
        if not any(path.is_relative_to(root) for root in self.roots):
            raise DomainError("PATH_DENIED", "Path is outside locally configured project roots")
        # resolve() also resolves Windows junctions. All uses work with this canonical path.
        return path
