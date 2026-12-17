"""Decides when a tool call must wait for the user.

The model never decides this. A language model can be talked into things by text it reads, so the
rules below depend only on the tool's declared effect and on what the session has already seen.
"""

from .registry import Context, Tool


def approval_reason(tool: Tool, args: dict, ctx: Context) -> str | None:
    """Return why approval is needed, or None if the call may run straight away."""
    if tool.effect == "act":
        return "This sends, changes or deletes something."
    if tool.check and (reason := tool.check(args, ctx)):
        return reason
    if tool.egress and ctx.saw_private:
        return "This sends text off your Mac, and your private data has been read in this chat."
    if tool.persists and ctx.saw_untrusted:
        return "This would be remembered in future chats, and outside content has been read in this chat."
    return None


def record_exposure(tool: Tool, ctx: Context) -> None:
    ctx.saw_untrusted |= tool.untrusted
    ctx.saw_private |= tool.private
