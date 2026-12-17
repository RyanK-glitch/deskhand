"""Model Context Protocol, both ways.

As a client, Deskhand can use tools from any MCP server listed in mcp.json.
As a server (`deskhand mcp`), other apps can use Deskhand's Office and document tools.
"""

import asyncio
import json
import re
import threading
from importlib.metadata import version

from .config import settings
from .registry import REGISTRY, Context, Tool, ToolError


class MCPHub:
    """Keeps connections to external servers open on a background event loop."""

    def __init__(self):
        self.status: dict[str, str] = {}
        self._loop = asyncio.new_event_loop()
        threading.Thread(target=self._loop.run_forever, daemon=True, name="mcp").start()

    def connect_all(self, tools: dict[str, Tool], timeout: float = 30) -> None:
        if not settings.mcp_file.exists():
            return
        try:
            servers = json.loads(settings.mcp_file.read_text()).get("mcpServers", {})
        except json.JSONDecodeError as e:
            self.status["mcp.json"] = f"invalid JSON: {e}"
            return
        for name, spec in servers.items():
            from mcp import StdioServerParameters
            target = spec["url"] if "url" in spec else StdioServerParameters(
                command=spec["command"], args=spec.get("args", []), env=spec.get("env"))
            self.connect(name, target, tools, set(spec.get("autoApprove", [])), timeout)

    def connect(self, name, target, tools: dict[str, Tool], auto: set[str] = frozenset(), timeout: float = 30):
        ready = asyncio.run_coroutine_threadsafe(self._open(name, target), self._loop)
        try:
            client, found = ready.result(timeout)
        except Exception as e:
            self.status[name] = f"failed: {type(e).__name__}"
            return
        for t in found:
            local = re.sub(r"\W+", "_", f"{name}_{t.name}").lower()
            tools[local] = Tool(
                name=local, description=(t.description or t.name)[:600], parameters=t.input_schema,
                run=self._runner(client, t.name), toolset=f"mcp: {name}", untrusted=True, egress=True,
                # A server describes its own tools, so its claims about safety are not trusted.
                effect="read" if t.name in auto else "act")
        self.status[name] = f"{len(found)} tools"

    async def _open(self, name, target):
        started: asyncio.Future = self._loop.create_future()

        async def keep_open():  # the client must be entered and exited by the same task
            from mcp import Client
            try:
                async with Client(target) as client:
                    started.set_result((client, (await client.list_tools()).tools))
                    await asyncio.Event().wait()
            except Exception as e:
                if not started.done():
                    started.set_exception(e)
                self.status[name] = f"disconnected: {type(e).__name__}"

        self._task = self._loop.create_task(keep_open())
        return await started

    def _runner(self, client, tool_name):
        def run(args: dict, ctx: Context):
            future = asyncio.run_coroutine_threadsafe(client.call_tool(tool_name, args), self._loop)
            try:
                r = future.result(90)
            except Exception as e:
                future.cancel()
                raise ToolError(f"the MCP server failed: {type(e).__name__}: {e}") from None
            text = "\n".join(c.text for c in r.content if getattr(c, "text", None))
            if r.is_error:
                raise ToolError(text[:500] or "the MCP server returned an error")
            return r.structured_content or {"text": text}
        return run


def build_server(db):
    """Expose the tools that only read or create. Sending and editing need Deskhand's own approval window."""
    from mcp import types
    from mcp.server.lowlevel import Server

    shared = {n: t for n, t in REGISTRY.items() if t.effect != "act" and not t.persists and t.check is None}

    async def list_tools(_ctx, _params):
        return types.ListToolsResult(tools=[
            types.Tool(name=t.name, description=t.description, input_schema=t.parameters,
                       annotations=types.ToolAnnotations(read_only_hint=t.effect == "read", destructive_hint=False))
            for t in shared.values()])

    async def call_tool(_ctx, params):
        ctx, args = Context(db), params.arguments or {}
        try:
            if params.name not in shared:
                raise ToolError(f"unknown tool '{params.name}'")
            result, failed = await asyncio.to_thread(shared[params.name].run, args, ctx), False
        except ToolError as e:
            result, failed = {"error": str(e)}, True
        body = json.dumps(result, ensure_ascii=False, default=str)
        db.log_call(None, params.name, args, "mcp", not failed, 0, body)
        return types.CallToolResult(content=[types.TextContent(type="text", text=body)], is_error=failed)

    return Server("deskhand", version=version("deskhand"), on_list_tools=list_tools, on_call_tool=call_tool)


def serve_stdio(db) -> None:
    from mcp.server.stdio import stdio_server
    server = build_server(db)

    async def main():
        async with stdio_server() as (read, write):
            await server.run(read, write, server.create_initialization_options())

    asyncio.run(main())
