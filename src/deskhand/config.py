"""Paths and settings. Every value can be overridden with a DESKHAND_* environment variable."""

import os
from dataclasses import dataclass, field
from pathlib import Path


def _path(var: str, default: Path) -> Path:
    return Path(os.environ.get(var, default)).expanduser()


@dataclass
class Settings:
    root: Path = field(default_factory=lambda: _path("DESKHAND_ROOT", Path(__file__).resolve().parents[2]))
    max_steps: int = 8  # model turns allowed per request
    max_tokens: int = 3072  # per model turn; documents are written inside one tool call
    tools_per_turn: int = 8  # small models choose better from a short list
    history_tokens: int = 12_000
    tool_result_chars: int = 7_000

    def __post_init__(self):
        self.model = _path("DESKHAND_MODEL", self.root / "base_model_4bit")
        adapter = os.environ.get("DESKHAND_ADAPTER", self._default_adapter())
        self.adapter = Path(adapter).expanduser() if adapter not in ("", "none") else None
        self.state_dir = _path("DESKHAND_STATE", self.root / "state")
        self.workspace = _path("DESKHAND_WORKSPACE", Path.home() / "Documents" / "Deskhand")
        self.contacts_file = _path("DESKHAND_CONTACTS", self.root / "contacts.json")
        self.mcp_file = _path("DESKHAND_MCP", self.root / "mcp.json")
        self.env_file = self.root / ".env"
        # Folders the agent may read documents from. Writes only ever go to the workspace.
        self.read_roots = [self.workspace] + [Path.home() / d for d in ("Documents", "Desktop", "Downloads")]

    def _default_adapter(self) -> str:
        """adapter.active names the adapter promoted by the evals; otherwise use the original."""
        marker = self.root / "adapter.active"
        if marker.exists():
            return str(self.root / marker.read_text().strip())
        path = self.root / "adapters"
        return str(path) if (path / "adapters.safetensors").exists() else "none"


settings = Settings()
