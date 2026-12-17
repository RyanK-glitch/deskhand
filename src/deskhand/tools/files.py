"""File access rules, plus finding and opening files.

Writes go only to the workspace folder. Reads are limited to a few document folders and never
include hidden files, so keys, tokens and .env files stay out of reach.
"""

import re
import subprocess
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field

from ..config import settings
from ..registry import ToolError, tool

READABLE = {".docx", ".xlsx", ".pptx", ".pdf", ".txt", ".md", ".csv"}
OPENABLE = READABLE | {".png", ".jpg", ".jpeg", ".ics"}
KINDS = {"document": {".docx", ".pdf", ".txt", ".md"}, "spreadsheet": {".xlsx", ".csv"},
         "presentation": {".pptx"}, "any": READABLE}


def new_file(name: str, suffix: str) -> Path:
    """A fresh path in the workspace. Never an existing one, so creating a file cannot overwrite."""
    stem = Path(name.replace("\\", "/")).name
    stem = stem[: -len(suffix)] if stem.lower().endswith(suffix) else stem
    stem = re.sub(r"[^\w\- .()&,]", "", stem).strip(" .")[:80] or "Untitled"
    settings.workspace.mkdir(parents=True, exist_ok=True)
    path, n = settings.workspace / f"{stem}{suffix}", 2
    while path.exists():
        path, n = settings.workspace / f"{stem} ({n}){suffix}", n + 1
    return path


def _allowed(path: Path) -> bool:
    for root in settings.read_roots:
        root = root.resolve()
        if path.is_relative_to(root):
            return not any(part.startswith(".") for part in path.relative_to(root).parts)
    return False


def find_file(name: str, suffixes: set[str] = READABLE, writable: bool = False) -> Path:
    """Resolve what the model calls a file: a full path, or just a name in an allowed folder."""
    given = Path(name).expanduser()
    roots = [settings.workspace] if writable else settings.read_roots
    candidates = [given] if given.is_absolute() else [r / given for r in roots]
    for c in candidates:
        path = c.resolve()  # resolve first so a symlink cannot point outside
        if not path.is_file():
            continue
        if not _allowed(path) or (writable and not path.is_relative_to(settings.workspace.resolve())):
            raise ToolError(f"'{name}' is outside the folders I may {'change' if writable else 'read'}")
        if path.suffix.lower() not in suffixes:
            raise ToolError(f"unsupported file type '{path.suffix}', expected one of {sorted(suffixes)}")
        return path
    hints = [p.name for p in recent_files(40) if given.stem.lower()[:5] in p.name.lower()][:5]
    raise ToolError(f"file not found: '{name}'" + (f". Similar: {', '.join(hints)}" if hints else ""))


def recent_files(limit: int = 20) -> list[Path]:
    if not settings.workspace.exists():
        return []
    files = [p for p in settings.workspace.iterdir() if p.suffix.lower() in OPENABLE and not p.name.startswith((".", "~"))]
    return sorted(files, key=lambda p: p.stat().st_mtime, reverse=True)[:limit]


@tool(toolset="files", private=True,
      keywords="find locate look for file document folder where is my downloads desktop pdf spreadsheet saved")
def search_files(query: Annotated[str, Field(description="Words in the file name or its contents", min_length=1)],
                 kind: Literal["any", "document", "spreadsheet", "presentation"] = "any"):
    """Find files on this Mac by name or content. Returns paths to use with read_document."""
    words, hits = query.lower().split(), {}
    for p in recent_files(200):
        if all(w in p.name.lower() for w in words):
            hits[p] = None
    for root in settings.read_roots[1:]:
        # A leading dash would be parsed as an option, and quotes would end the search term.
        term = re.sub(r"[\"'\\*()]", " ", query).strip().lstrip("-")
        if not root.exists() or not term:
            continue
        try:
            out = subprocess.run(["mdfind", "-onlyin", str(root), term], capture_output=True, text=True, timeout=10)
        except (subprocess.TimeoutExpired, FileNotFoundError):
            continue
        hits.update(dict.fromkeys(Path(x) for x in out.stdout.splitlines()[:300]))
    found = [p for p in hits if p.suffix.lower() in KINDS[kind] and p.is_file() and _allowed(p.resolve())]
    found.sort(key=lambda p: (not any(w in p.name.lower() for w in words), -p.stat().st_mtime))
    return {"files": [{"name": p.name, "path": str(p)} for p in found[:10]], "total": len(found)}


@tool(effect="create", toolset="files", keywords="open show launch display file in word excel powerpoint preview")
def open_file(path: Annotated[str, Field(description="File name or path")]):
    """Open an existing document in its default app."""
    target = find_file(path, OPENABLE)
    launch(target)
    return {"status": "opened", "path": str(target)}


def launch(path: Path) -> None:
    subprocess.run(["open", str(path)], check=False, timeout=15)
