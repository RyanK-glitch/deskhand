import json

import pytest

from deskhand import tools  # noqa: F401
from deskhand.config import settings
from deskhand.db import Database
from deskhand.registry import REGISTRY, Context
from deskhand.tools import files, mac, office


@pytest.fixture(autouse=True)
def sandbox(tmp_path, monkeypatch):
    """Every test gets its own workspace, and nothing can open an app or drive the Mac."""
    ws = tmp_path / "workspace"
    ws.mkdir()
    contacts = tmp_path / "contacts.json"
    contacts.write_text(json.dumps({"Ann": "ann@example.com", "bob": "bob@example.com", "team": ["ann", "bob"],
                                    "everyone": ["team", "zed@example.com"], "loop": ["loop"], "stale": ["gone"]}))
    monkeypatch.setattr(settings, "workspace", ws)
    monkeypatch.setattr(settings, "read_roots", [ws])
    monkeypatch.setattr(settings, "contacts_file", contacts)
    monkeypatch.setattr(settings, "env_file", tmp_path / ".env")
    opened = []
    for module in (files, office):
        monkeypatch.setattr(module, "launch", opened.append)
    monkeypatch.setattr(mac, "osascript", lambda *a, **k: pytest.fail("a test tried to control the Mac"))
    return opened


@pytest.fixture
def ws():
    return settings.workspace


@pytest.fixture
def ctx():
    return Context(Database(":memory:"))


@pytest.fixture
def call(ctx):
    return lambda name, **args: REGISTRY[name].run(args, ctx)
