"""Separates the model's visible text from its tool calls, while text is still streaming."""

import json
import re

OPEN, CLOSE = "<tool_call>", "</tool_call>"
_NAME = re.compile(r'"name"\s*:\s*"([^"]+)"')


class StreamParser:
    def __init__(self):
        self.raw, self._shown = "", 0

    def feed(self, chunk: str) -> str:
        """Add model output and return the text that is now safe to show."""
        self.raw += chunk
        cut = self.raw.find(OPEN)
        if cut < 0:
            cut = len(self.raw)
            for n in range(min(len(OPEN) - 1, cut), 0, -1):  # hold back a half-written tag
                if self.raw.endswith(OPEN[:n]):
                    cut -= n
                    break
        new, self._shown = self.raw[self._shown : cut], max(self._shown, cut)
        return new

    def drafting(self) -> str | None:
        """The tool being written right now, if any."""
        if self.raw.count(OPEN) <= self.raw.count(CLOSE):
            return None
        m = _NAME.search(self.raw.rsplit(OPEN, 1)[1])
        return m[1] if m else ""

    def finish(self) -> tuple[str, list[dict]]:
        """Return (visible text, calls). A call that is not valid JSON comes back with an 'error'."""
        text, *blocks = self.raw.split(OPEN)
        calls = []
        for block in blocks:
            body, closed, _ = block.partition(CLOSE)
            try:
                obj = json.loads(body, strict=False)
                call = {"name": str(obj["name"]), "arguments": obj.get("arguments") or {}}
                if not isinstance(call["arguments"], dict):
                    raise TypeError("arguments must be an object")
                calls.append(call)
            except (json.JSONDecodeError, KeyError, TypeError):
                name = _NAME.search(body)
                why = "the call was cut off because it was too long; use less content" if not closed else \
                    "the call was not valid JSON; send it again"
                calls.append({"name": name[1] if name else "unknown", "arguments": {}, "error": why})
        return text.strip(), calls
