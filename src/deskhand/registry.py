"""Tool registry: a decorated Python function becomes a typed, validated, risk-labelled tool."""

import inspect
from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Any, Literal

from pydantic import ConfigDict, ValidationError, create_model

Effect = Literal["read", "create", "act"]


class ToolError(Exception):
    """An expected failure. The message is shown to the model so it can recover."""


@dataclass
class Context:
    """What a tool can see about the running session."""

    db: Any = None
    session_id: str | None = None
    known_urls: set[str] = field(default_factory=set)  # URLs the user typed or a search returned
    saw_untrusted: bool = False  # web pages, documents: text that may carry hidden instructions
    saw_private: bool = False  # the user's own files, calendar, contacts


@dataclass
class Tool:
    name: str
    description: str
    parameters: dict
    run: Callable[[dict, Context], Any]
    effect: Effect = "read"  # read: look only. create: new file or entry. act: send, change, or delete
    toolset: str = "core"
    keywords: str = ""  # extra words for the router
    untrusted: bool = False  # output comes from outside
    private: bool = False  # output contains personal data
    egress: bool = False  # arguments leave this Mac
    persists: bool = False  # output influences future sessions
    preview: Callable[[dict, Context], str] | None = None  # human-readable approval text
    check: Callable[[dict, Context], str | None] | None = None  # extra reason to ask first

    @property
    def schema(self) -> dict:
        return {"type": "function", "function": {
            "name": self.name, "description": self.description, "parameters": self.parameters}}


REGISTRY: dict[str, Tool] = {}


def _simplify(node: Any, defs: dict) -> Any:
    """Flatten pydantic's JSON schema into the plain style the model was trained on."""
    if isinstance(node, list):
        return [_simplify(x, defs) for x in node]
    if not isinstance(node, dict):
        return node
    if "$ref" in node:
        return _simplify(defs[node["$ref"].split("/")[-1]], defs)
    node = {k: v for k, v in node.items() if k not in ("title", "default", "additionalProperties")}
    if "anyOf" in node:
        options = [o for o in node.pop("anyOf") if o.get("type") != "null"]
        if len(options) == 1:
            node = {**options[0], **node}
        elif all(set(o) == {"type"} for o in options):
            node["type"] = [o["type"] for o in options]
        else:
            node["anyOf"] = options
    out = {}
    for k, v in node.items():
        # Property names are data, so a parameter called "title" must survive the filter above.
        out[k] = {p: _simplify(s, defs) for p, s in v.items()} if k == "properties" else _simplify(v, defs)
    return out


def tool(*, effect: Effect = "read", toolset: str = "core", keywords: str = "", **flags):
    def wrap(fn):
        fields = {}
        for name, p in inspect.signature(fn).parameters.items():
            if name != "ctx":
                fields[name] = (p.annotation, ... if p.default is p.empty else p.default)
        model = create_model(fn.__name__, __config__=ConfigDict(extra="forbid"), **fields)
        raw = model.model_json_schema()
        parameters = _simplify({k: v for k, v in raw.items() if k != "$defs"}, raw.get("$defs", {}))
        parameters.setdefault("properties", {})
        wants_ctx = "ctx" in inspect.signature(fn).parameters

        def run(args: dict, ctx: Context):
            try:
                parsed = model.model_validate(args)
            except ValidationError as e:
                problems = "; ".join(f"{'.'.join(map(str, x['loc'])) or 'arguments'}: {x['msg']}"
                                     for x in e.errors()[:4])
                raise ToolError(f"invalid arguments: {problems}") from None
            kwargs = {k: getattr(parsed, k) for k in fields}
            return fn(**kwargs, **({"ctx": ctx} if wants_ctx else {}))

        REGISTRY[fn.__name__] = Tool(
            name=fn.__name__, description=inspect.cleandoc(fn.__doc__ or ""), parameters=parameters, run=run,
            effect=effect, toolset=toolset, keywords=keywords, **flags)
        return fn

    return wrap


