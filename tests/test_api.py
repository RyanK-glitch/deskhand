import asyncio
import json
import threading

import pytest
from fastapi.testclient import TestClient

from deskhand import api
from deskhand.agent import Agent
from deskhand.db import Database
from deskhand.engine import ScriptedEngine
from deskhand.mcp_bridge import MCPHub, build_server
from deskhand.policy import approval_reason
from deskhand.registry import Context

from .test_agent import tc


@pytest.fixture
def make():
    def build(outputs):
        app = api.create_app(Agent(ScriptedEngine(outputs), Database(":memory:")), token="t0k")
        return TestClient(app, base_url="http://127.0.0.1", headers={"X-Deskhand-Token": "t0k"})
    return build


def events(response):
    return [json.loads(line[6:]) for line in response.text.splitlines() if line.startswith("data: ")]


def test_chat_and_history(make):
    c = make(["Hello there"])
    ev = events(c.post("/api/chat", json={"text": "hi"}))
    sid = next(e["id"] for e in ev if e["type"] == "session")
    assert [m["content"] for m in c.get(f"/api/sessions/{sid}").json()] == ["hi", "Hello there"]
    c.delete(f"/api/sessions/{sid}")
    assert c.get(f"/api/sessions/{sid}").status_code == 404 and c.get("/api/sessions").json() == []


def test_outsiders_are_refused(make):
    c = make([])
    assert c.get("/api/status", headers={"X-Deskhand-Token": "wrong"}).status_code == 401
    assert c.get("/api/status", headers={"X-Deskhand-Token": ""}).status_code == 401
    assert c.get("/", headers={"Host": "evil.test"}).status_code == 403
    assert "frame-ancestors 'none'" in c.get("/").headers["content-security-policy"]


def test_approval_over_http(make, monkeypatch):
    """The stream pauses on an approval until a second request answers it."""
    c, seen = make([tc("send_email", to=["ann"], subject="s", body="b"), "ok"]), []
    original = api.Run.approve

    def approve(self, request):
        threading.Timer(0.05, lambda: seen.append(c.post("/api/approve", json={
            "run_id": self.id, "call_id": request["id"], "allow": False}).status_code)).start()
        return original(self, request)

    monkeypatch.setattr(api.Run, "approve", approve)
    ev = events(c.post("/api/chat", json={"text": "email ann"}))
    assert next(e for e in ev if e["type"] == "approval_result")["decision"] == "declined" and seen == [200]


def test_upload(make, ws):
    c = make([])
    assert c.put("/api/files/a.csv", content=b"x\n1\n").json() == {"name": "a.csv"}
    assert c.put("/api/files/a.csv", content=b"y\n").json() == {"name": "a (2).csv"}
    assert c.put("/api/files/a.sh", content=b"x").status_code == 415
    assert (ws / "a.csv").read_bytes() == b"x\n1\n"
    assert {f["name"] for f in c.get("/api/files").json()} == {"a.csv", "a (2).csv"}


def test_mcp_server_shares_only_safe_tools(ctx):
    from mcp import Client

    async def go():
        async with Client(build_server(ctx.db)) as client:
            names = {t.name for t in (await client.list_tools()).tools}
            good = await client.call_tool("calculate", {"expression": "6*7"})
            bad = await client.call_tool("send_email", {"to": ["ann"], "subject": "", "body": ""})
            return names, good, bad

    names, good, bad = asyncio.run(go())
    assert "create_word_document" in names and not names & {"send_email", "remember", "fetch_webpage"}
    assert json.loads(good.content[0].text)["result"] == 42 and bad.is_error


def test_mcp_client_tools_need_approval(ctx):
    hub, tools = MCPHub(), {}
    hub.connect("demo", build_server(ctx.db), tools, auto={"calculate"})
    assert hub.status["demo"].endswith("tools")
    assert json.loads(tools["demo_calculate"].run({"expression": "1+1"}, Context())["text"])["result"] == 2
    assert approval_reason(tools["demo_create_task"], {}, Context())
    assert approval_reason(tools["demo_calculate"], {}, Context()) is None
