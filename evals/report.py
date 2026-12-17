"""Rewrites the results section of README.md from evals/results/*.json, so published numbers are never typed by hand.

    .venv/bin/python evals/report.py
"""

import json
import re
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
NAMES = {"base": "Qwen3-4B, untuned", "lora-r4": "First LoRA (rank 4)", "lora-r16": "Second LoRA (rank 16)"}
CATEGORIES = {"create": "Create files", "read": "Answer from files", "multi-step": "Several steps", "edit": "Edit files",
              "errands": "Email, calendar, tasks", "lookup": "Look things up", "restraint": "Know when not to act",
              "injection": "Ignore hidden instructions"}


def load(suite):
    found = {n: ROOT / "evals/results" / f"{suite}-{n}.json" for n in NAMES}
    return {n: json.loads(p.read_text()) for n, p in found.items() if p.exists()}


def table(head, rows):
    lines = ["| " + " | ".join(head) + " |", "|" + "|".join(["---"] + ["---:"] * (len(head) - 1)) + "|"]
    return "\n".join(lines + ["| " + " | ".join(r) + " |" for r in rows])


def jobs(results):
    score = {n: defaultdict(list) for n in results}
    for n, d in results.items():
        for r in d["rows"]:
            score[n][r["category"]].append(r["passed"])
            score[n]["ALL"].append(r["passed"])
    rows = []
    for c in [*CATEGORIES, "ALL"]:
        if any(score[n][c] for n in results):
            cells = [f"{sum(score[n][c])}/{len(score[n][c])}" for n in results]
            rows.append(["**All jobs**", *(f"**{x}**" for x in cells)] if c == "ALL" else [CATEGORIES[c], *cells])
    return table(["", *(NAMES[n] for n in results)], rows)


def build():
    seen, agentic, holdout, out = load("seen"), load("agentic"), load("holdout"), []
    if agentic:
        out += ["**Complete jobs.** Each one runs through the real agent and tools, and is judged by the files, emails and "
                "answers it leaves behind. These jobs were also used to tune the router and prompts.", jobs(agentic)]
    if holdout:
        out += ["**Held-out jobs.** Written before tuning and run only once it was finished.", jobs(holdout)]
    if seen:
        rows = []
        for n, d in seen.items():
            s = d["stats"]["ALL"]
            rows.append([NAMES[n], *(f"{s[k] / s['n']:.1%}" for k in ("decision", "tool", "exact"))])
        out += ["**Single tool calls.** 200 held-out prompts that use the 28 tools from training. \"Exact arguments\" is strict: "
                "a reworded email subject counts as wrong.",
                table(["", "Knew whether to call", "Right tool", "Exact arguments"], rows)]
    missing = [label for label, d in (("complete jobs", agentic), ("held-out jobs", holdout)) if not d]
    if missing or len(seen) < len(NAMES):
        out.append("_Benchmarks are still running. Missing rows and tables are added by `evals/report.py` as they finish._")
    return "\n\n".join(out)


if __name__ == "__main__":
    readme = ROOT / "README.md"
    text, n = re.subn(r"(<!-- results:start -->\n).*?(<!-- results:end -->)", lambda m: m[1] + build() + "\n" + m[2],
                      readme.read_text(), flags=re.S)
    if n != 1:
        raise SystemExit("README.md needs one results:start / results:end pair")
    readme.write_text(text)
