"""Picks the few tools worth showing the model for a request.

Thirty tool schemas cost about 5,000 prompt tokens and make a 4B model choose worse. BM25 over each
tool's name, description and keywords is instant, has no dependencies and is easy to debug.
"""

import math
import re
from collections import Counter

from .registry import Tool

STOP = set("a an the to of in on for and or with my me i you it is are be this that please can could would "
           "what whats how do does from as at by into about up some any all get make use want need".split())
FILE_NAME = re.compile(r"[\w-]+\.(docx|xlsx|pptx|pdf|csv|txt|md)\b", re.I)
DEFAULTS = ["web_search", "calculate", "search_files", "read_document"]


def _stem(w: str) -> str:
    for suffix in ("ings", "ing", "ies", "ers", "er", "ed", "es", "s"):
        if w.endswith(suffix) and len(w) - len(suffix) >= 3:
            w = w[: -len(suffix)] + ("y" if suffix == "ies" else "")
            break
    return w[:-1] if w.endswith("e") and len(w) > 3 else w


def tokens(text: str) -> list[str]:
    return [_stem(w) for w in re.findall(r"[a-z]+|[$€£%]", text.lower()) if w not in STOP]


class Router:
    def __init__(self, tools: dict[str, Tool]):
        self.tools = tools
        self.docs = {
            n: Counter(tokens(n.replace("_", " ")) * 3 + tokens(t.keywords) * 2 + tokens(t.description))
            for n, t in tools.items()
        }
        self.avg = sum(sum(d.values()) for d in self.docs.values()) / max(len(self.docs), 1)
        df = Counter(w for d in self.docs.values() for w in d)
        self.idf = {w: math.log(1 + (len(self.docs) - c + 0.5) / (c + 0.5)) for w, c in df.items()}

    def scores(self, text: str) -> dict[str, float]:
        words, out = set(tokens(text)), {}
        for name, doc in self.docs.items():
            length = 0.6 + 0.4 * sum(doc.values()) / self.avg
            s = sum(self.idf[w] * doc[w] * 2.2 / (doc[w] + 1.2 * length) for w in words if w in doc)
            if s:
                out[name] = s
        for kind in FILE_NAME.findall(text):  # naming a file nearly always means using what is in it
            sheet = kind.lower() in ("xlsx", "csv")
            for name in ("query_spreadsheet", "update_spreadsheet") if sheet else ("read_document",):
                if name in self.docs and not (name.startswith("update") and kind.lower() == "csv"):
                    out[name] = out.get(name, 0) + 6
        return out

    def select(self, user_messages: list[str], used: list[str] = (), k: int = 8) -> list[str]:
        """Recent messages count most; tools used lately stay available for follow-ups like 'send it'."""
        total: Counter = Counter()
        for age, msg in enumerate(reversed(user_messages[-3:])):
            for name, s in self.scores(msg).items():
                total[name] += s * (1.0, 0.35, 0.15)[age]
        for name in used:
            if name in self.tools:
                total[name] += 1.0
        picked = [n for n, _ in total.most_common(k)]
        for name in DEFAULTS:
            if len(picked) >= min(k, 4):
                break
            if name in self.tools and name not in picked:
                picked.append(name)
        return picked
