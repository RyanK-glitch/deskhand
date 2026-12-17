"""Local web API and chat window.

It listens on this Mac only. Other websites open in a browser are kept out by two checks: the Host
header must be local, which stops DNS rebinding, and each call needs a token found only in our page.
"""

import json
import queue
import secrets as pysecrets
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Header, HTTPException, Request
from fastapi.responses import HTMLResponse, StreamingResponse
from pydantic import BaseModel, Field

from . import secrets
from .agent import Agent
from .config import settings
from .tools.files import OPENABLE, find_file, launch, new_file, recent_files
from .tools.mail import load_contacts

WEB = Path(__file__).parent / "web"
MAX_UPLOAD = 25_000_000


class ChatIn(BaseModel):
    text: str = Field(min_length=1, max_length=20_000)
    session_id: str | None = None


class ApproveIn(BaseModel):
    run_id: str
    call_id: str
    allow: bool


class Run:
    """One request in progress. Approvals arrive on a different HTTP call than the event stream."""

    def __init__(self):
        self.id, self.stop, self.answers = pysecrets.token_hex(8), threading.Event(), {}
        self.lock = threading.Condition()

    def approve(self, request: dict) -> bool:
        with self.lock:
            while request["id"] not in self.answers:
                if self.stop.is_set() or not self.lock.wait(timeout=600):
                    return False
            return self.answers.pop(request["id"])

    def answer(self, call_id: str, allow: bool) -> None:
        with self.lock:
            self.answers[call_id] = allow
            self.lock.notify_all()

    def cancel(self) -> None:
        with self.lock:
            self.stop.set()
            self.lock.notify_all()


def create_app(agent: Agent, mcp_status: dict | None = None, token: str | None = None) -> FastAPI:
    token, runs, busy = token or pysecrets.token_urlsafe(24), {}, threading.Lock()

    @asynccontextmanager
    async def lifespan(_app):
        yield
        for run in list(runs.values()):
            run.cancel()

    app = FastAPI(title="Deskhand", docs_url=None, redoc_url=None, openapi_url=None, lifespan=lifespan)
    app.state.token = token

    @app.middleware("http")
    async def local_only(request: Request, call_next):
        host = request.headers.get("host", "").rsplit(":", 1)[0]
        if host not in ("127.0.0.1", "localhost"):
            return HTMLResponse("Forbidden", 403)
        response = await call_next(request)
        response.headers["Content-Security-Policy"] = (
            "default-src 'none'; script-src 'self' 'unsafe-inline'; style-src 'unsafe-inline'; "
            "connect-src 'self'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'")
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        return response

    def auth(x_deskhand_token: Annotated[str, Header()] = ""):
        if not pysecrets.compare_digest(x_deskhand_token.encode(), token.encode()):
            raise HTTPException(401, "missing or wrong token")

    guard = [Depends(auth)]

    @app.get("/", response_class=HTMLResponse)
    def index():
        return (WEB / "index.html").read_text().replace("__TOKEN__", token)

    @app.get("/api/status", dependencies=guard)
    def status():
        engine, sets = agent.engine, {}
        for t in agent.tools.values():
            sets.setdefault(t.toolset, []).append(
                {"name": t.name, "description": t.description.split("\n")[0], "effect": t.effect})
        try:
            contacts = len(load_contacts())
        except Exception:
            contacts = 0
        ready = getattr(engine, "ready", None)
        return {"model": engine.name, "ready": ready is None or ready.is_set(), "error": getattr(engine, "error", None),
                "toolsets": sets, "mcp": mcp_status or {}, "contacts": contacts,
                "email": secrets.source("GMAIL_APP_PASSWORD"), "workspace": str(settings.workspace)}

    @app.post("/api/chat", dependencies=guard)
    def chat(body: ChatIn):
        if not busy.acquire(blocking=False):
            raise HTTPException(409, "Deskhand is still working on your last request.")
        run, events = Run(), queue.Queue()
        runs[run.id] = run

        def work():
            try:
                for event in agent.run(body.text, body.session_id, run.approve, run.stop):
                    events.put(event)
            finally:
                runs.pop(run.id, None)
                busy.release()
                events.put(None)

        threading.Thread(target=work, daemon=True).start()

        def stream():
            yield _sse({"type": "run", "id": run.id})
            finished = False
            try:
                while True:
                    try:
                        event = events.get(timeout=15)
                    except queue.Empty:
                        yield ": waiting\n\n"
                        continue
                    if event is None:
                        finished = True
                        return
                    yield _sse(event)
            finally:
                if not finished:  # the window was closed, so nobody can approve anything
                    run.cancel()

        return StreamingResponse(stream(), media_type="text/event-stream")

    @app.post("/api/approve", dependencies=guard)
    def approve(body: ApproveIn):
        if body.run_id not in runs:
            raise HTTPException(404, "That request has already finished.")
        runs[body.run_id].answer(body.call_id, body.allow)
        return {"ok": True}

    @app.post("/api/stop/{run_id}", dependencies=guard)
    def stop(run_id: str):
        if run_id in runs:
            runs[run_id].cancel()
        return {"ok": True}

    @app.get("/api/sessions", dependencies=guard)
    def sessions():
        return agent.db.sessions()

    @app.get("/api/sessions/{sid}", dependencies=guard)
    def session(sid: str):
        if agent.db.session_state(sid) is None:
            raise HTTPException(404, "That chat no longer exists.")
        return agent.db.messages(sid)

    @app.delete("/api/sessions/{sid}", dependencies=guard)
    def delete_session(sid: str):
        agent.db.delete_session(sid)
        return {"ok": True}

    @app.get("/api/files", dependencies=guard)
    def files():
        return [{"name": p.name, "kind": p.suffix[1:].lower(), "modified": p.stat().st_mtime} for p in recent_files()]

    @app.post("/api/files/{name}/open", dependencies=guard)
    def open_existing(name: str):
        try:
            launch(find_file(name, OPENABLE, writable=True))
        except Exception as e:
            raise HTTPException(404, str(e)) from None
        return {"ok": True}

    @app.put("/api/files/{name}", dependencies=guard)
    async def upload(name: str, request: Request):
        suffix = Path(name).suffix.lower()
        if suffix not in OPENABLE:
            raise HTTPException(415, f"Deskhand cannot read {suffix or 'this kind of'} files.")
        data = b""
        async for chunk in request.stream():
            data += chunk
            if len(data) > MAX_UPLOAD:
                raise HTTPException(413, "That file is larger than 25 MB.")
        path = new_file(name, suffix)
        path.write_bytes(data)
        return {"name": path.name}

    @app.get("/api/activity", dependencies=guard)
    def activity():
        return agent.db.q("SELECT at, tool, args, decision, ok, ms, summary FROM audit ORDER BY id DESC LIMIT 100")

    return app


def _sse(event: dict) -> str:
    return f"data: {json.dumps(event, ensure_ascii=False, default=str)}\n\n"
