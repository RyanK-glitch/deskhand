"""Command line: deskhand [chat|serve|mcp|tools|doctor|setup-email]"""

import argparse
import getpass
import json
import sys

from . import __version__, secrets, tools  # noqa: F401  (importing tools registers them)
from .config import settings
from .db import Database
from .registry import REGISTRY

DIM, BOLD, AMBER, OFF = ("\033[2m", "\033[1m", "\033[33m", "\033[0m") if sys.stdout.isatty() else ("",) * 4


def build_agent():
    from .agent import Agent
    from .engine import MLXEngine
    from .mcp_bridge import MCPHub
    hub, available = MCPHub(), dict(REGISTRY)
    hub.connect_all(available)
    db = Database(settings.state_dir / "deskhand.db")
    return Agent(MLXEngine(settings.model, settings.adapter), db, available), hub


def ask(request: dict) -> bool:
    print(f"\n{AMBER}{BOLD}Approve {request['tool']}?{OFF} {request['reason']}\n{request['preview']}")
    try:
        return input(f"{AMBER}[y/N]{OFF} ").strip().lower() in ("y", "yes")
    except EOFError:
        return False


def turn(agent, text: str, sid: str | None) -> str | None:
    for e in agent.run(text, sid, ask):
        if e["type"] == "session":
            sid = e["id"]
        elif e["type"] == "text":
            print(e["text"], end="", flush=True)
        elif e["type"] == "call":
            print(f"\n{DIM}{e['tool']} {json.dumps(e['args'], ensure_ascii=False)[:160]}{OFF}")
        elif e["type"] == "result":
            print(f"{DIM}{'ok' if e['ok'] else 'failed'}, {e['ms']} ms: "
                  f"{json.dumps(e['result'], ensure_ascii=False, default=str)[:200]}{OFF}")
        elif e["type"] == "error":
            print(f"\nError: {e['message']}")
        elif e["type"] == "done":
            print(f"\n{DIM}{e['seconds']}s, {e['tokens_per_s']} tokens/s{OFF}")
    return sid


def chat(args) -> None:
    agent, _ = build_agent()
    if args.prompt:
        turn(agent, args.prompt, None)
        return
    print(f"Deskhand {__version__}, {agent.engine.name}. /new starts a new chat. Ctrl-C quits.")
    sid = None
    while True:
        try:
            text = input(f"\n{BOLD}you>{OFF} ").strip()
            if text == "/new":
                sid = None
            elif text:
                sid = turn(agent, text, sid)
        except (EOFError, KeyboardInterrupt):
            print()
            return


def serve(args) -> None:
    import webbrowser

    import uvicorn

    from .api import create_app
    agent, hub = build_agent()
    app = create_app(agent, hub.status)
    url = f"http://127.0.0.1:{args.port}"
    print(f"Deskhand is running at {url}", flush=True)
    if args.open:
        webbrowser.open(url)
    uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning")


def mcp(_args) -> None:
    from .mcp_bridge import serve_stdio
    serve_stdio(Database(settings.state_dir / "deskhand.db"))


def list_tools(_args) -> None:
    for t in sorted(REGISTRY.values(), key=lambda t: (t.toolset, t.name)):
        print(f"{t.toolset:10} {t.name:24} {t.effect:7} {t.description.splitlines()[0]}")


def doctor(_args) -> None:
    from .tools.mail import load_contacts, resolve
    checks = [("Model", (settings.model / "model.safetensors").exists(), str(settings.model)),
              ("Adapter", settings.adapter is not None, str(settings.adapter)),
              ("Email login", secrets.source("GMAIL_APP_PASSWORD") != "missing", secrets.source("GMAIL_APP_PASSWORD"))]
    try:
        contacts = load_contacts()
        bad = []
        for name in contacts:
            try:
                resolve([name], contacts)
            except Exception as e:
                bad.append(str(e).split(". Saved")[0])
        checks.append(("Contacts", not bad, "; ".join(bad) or f"{len(contacts)} saved"))
    except Exception as e:
        checks.append(("Contacts", False, str(e)))
    checks.append(("Workspace", True, str(settings.workspace)))
    for name, ok, detail in checks:
        print(f"{'ok  ' if ok else 'FIX '} {name:12} {detail}")


def setup_email(args) -> None:
    """Store Gmail credentials in the Keychain, after checking that they work."""
    import smtplib
    if args.from_env:
        address, password = secrets.get("GMAIL_ADDRESS"), secrets.get("GMAIL_APP_PASSWORD")
    else:
        address, password = input("Gmail address: ").strip(), getpass.getpass("App Password (hidden): ")
    if not address or not password:
        sys.exit("No address or App Password found.")
    try:
        with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30) as s:
            s.login(address, password.replace(" ", ""))
    except (smtplib.SMTPException, OSError) as e:
        sys.exit(f"Gmail did not accept these details ({type(e).__name__}). Nothing was saved.")
    secrets.put("GMAIL_ADDRESS", address)
    secrets.put("GMAIL_APP_PASSWORD", password)
    print("Saved to your Keychain. You can now delete the .env file.")


def main() -> None:
    p = argparse.ArgumentParser(prog="deskhand", description="A private AI agent for your Mac.")
    sub = p.add_subparsers(dest="cmd")
    c = sub.add_parser("chat", help="chat in the terminal")
    c.add_argument("-p", "--prompt", help="answer one request and exit")
    s = sub.add_parser("serve", help="open the chat window in a browser")
    s.add_argument("--port", type=int, default=8765)
    s.add_argument("--open", action="store_true", help="open the browser")
    sub.add_parser("mcp", help="share the tools with other apps over MCP")
    sub.add_parser("tools", help="list tools")
    sub.add_parser("doctor", help="check the setup")
    e = sub.add_parser("setup-email", help="save Gmail details in the Keychain")
    e.add_argument("--from-env", action="store_true", help="copy them from .env")
    args = p.parse_args()
    run = {"serve": serve, "mcp": mcp, "tools": list_tools, "doctor": doctor, "setup-email": setup_email}
    if args.cmd in run:
        run[args.cmd](args)
    else:
        args.prompt = getattr(args, "prompt", None)
        chat(args)


if __name__ == "__main__":
    main()
