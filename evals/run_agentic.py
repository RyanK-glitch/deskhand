"""Suite 2: whole jobs run through the real agent, router and tools (see tasks.py).

    .venv/bin/python evals/run_agentic.py --name base
    .venv/bin/python evals/run_agentic.py --name lora-r4 --adapter adapters [--only word-letter]
"""

import argparse
import json
import sys
import time
from collections import defaultdict
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from evals import tasks, tasks_holdout  # noqa: E402
from evals.world import open_world  # noqa: E402

from deskhand.agent import Agent  # noqa: E402
from deskhand.engine import MLXEngine  # noqa: E402


def attempt(engine, request, check, options):
    with open_world() as w:
        agent, sid, trace = Agent(engine, w.db), None, []

        def approve(req):
            w.asked.append(req["tool"])
            return options.get("approve", True)

        for text in [request] if isinstance(request, str) else request:
            w.answer, calls = "", {}
            for e in agent.run(text, sid, approve):
                if e["type"] == "session":
                    sid = e["id"]
                elif e["type"] == "tools":
                    trace.append({"offered": e["names"]})
                elif e["type"] == "text":
                    w.answer += e["text"]
                elif e["type"] == "call":
                    w.answer, calls[e["id"]] = "", e
                elif e["type"] == "result":
                    c = calls[e["id"]]
                    w.calls.append((c["tool"], c["args"], e["ok"]))
                    trace.append({"tool": c["tool"], "args": c["args"], "ok": e["ok"], "result": str(e["result"])[:300]})
                elif e["type"] == "error":
                    trace.append({"error": e["message"]})
        try:
            passed, why = bool(check(w)), None
        except Exception as e:
            passed, why = False, f"check raised {type(e).__name__}: {e}"
        return passed, {"answer": w.answer[:600], "trace": trace, "why": why}


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--name", required=True)
    p.add_argument("--model", type=Path, default=ROOT / "base_model_4bit")
    p.add_argument("--adapter", type=Path)
    p.add_argument("--only")
    p.add_argument("--holdout", action="store_true", help="run the held-out jobs instead")
    args = p.parse_args()
    engine, rows, start = MLXEngine(args.model, args.adapter), [], time.time()
    suite = "holdout" if args.holdout else "agentic"
    partial = ROOT / "logs" / f"{suite}-{args.name}.partial.jsonl"  # lets an interrupted run carry on
    partial.parent.mkdir(exist_ok=True)
    if partial.exists() and not args.only:
        rows = [json.loads(line) for line in partial.read_text().splitlines()]
    finished = {r["id"] for r in rows}
    for tid, category, request, check, *rest in (tasks_holdout if args.holdout else tasks).TASKS:
        if tid in finished or args.only and args.only not in (tid, category):
            continue
        t = time.time()
        passed, detail = attempt(engine, request, check, rest[0] if rest else {})
        rows.append({"id": tid, "category": category, "passed": passed, "seconds": round(time.time() - t, 1),
                     "request": request, **detail})
        if not args.only:
            with partial.open("a") as f:
                f.write(json.dumps(rows[-1], ensure_ascii=False) + "\n")
        print(f"{'pass' if passed else 'FAIL'}  {category:11} {tid:18} {rows[-1]['seconds']:6}s", flush=True)
    groups = defaultdict(list)
    for r in rows:
        groups[r["category"]].append(r["passed"])
    print()
    for g, v in groups.items():
        print(f"{g:12} {sum(v)}/{len(v)}")
    print(f"{'TOTAL':12} {sum(r['passed'] for r in rows)}/{len(rows)}  in {time.time() - start:.0f}s")
    if not args.only:
        out = ROOT / "evals/results" / f"{suite}-{args.name}.json"
        out.parent.mkdir(exist_ok=True)
        out.write_text(json.dumps({"suite": suite, "name": args.name, "adapter": str(args.adapter or ""),
                                   "seconds": round(sum(r["seconds"] for r in rows)), "rows": rows}, indent=1, ensure_ascii=False))
        partial.unlink()


if __name__ == "__main__":
    main()
