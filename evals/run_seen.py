"""Suite 1: single-step tool calling on held-out prompts (data/valid.jsonl).

These prompts are new to the model but use the same 28 tools as training, so the
score measures in-distribution quality only. See run_unseen.py for new tools.

    .venv/bin/python evals/run_seen.py --name base
    .venv/bin/python evals/run_seen.py --name lora-r4 --adapter adapters
"""

import argparse
import json
import re
import time
from collections import Counter, defaultdict
from pathlib import Path

from mlx_lm import batch_generate, load

ROOT = Path(__file__).resolve().parents[1]
CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)


def parse_calls(text):
    calls = []
    for blob in CALL_RE.findall(text):
        try:
            obj = json.loads(blob)
            calls.append((obj["name"], obj.get("arguments", {})))
        except (json.JSONDecodeError, KeyError, TypeError):
            return None
    return calls


def norm(v):
    if isinstance(v, str):
        return v.strip().lower()
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return round(float(v), 2)
    if isinstance(v, list):
        return [norm(x) for x in v]
    if isinstance(v, dict):
        return {k: norm(x) for k, x in v.items()}
    return v


def canon(calls):
    return sorted(json.dumps([n, norm(a)], sort_keys=True) for n, a in calls)


def kind(ex):
    ref = ex["messages"][-1].get("tool_calls") or []
    after_tool = any(m["role"] == "tool" for m in ex["messages"][:-1])
    if not ref:
        return "answer after tool result" if after_tool else "no call needed"
    return ("parallel calls" if len(ref) > 1 else "single call") + (" (chained)" if after_tool else "")


def main():
    p = argparse.ArgumentParser()
    p.add_argument("--name", required=True)
    p.add_argument("--model", default=str(ROOT / "base_model_4bit"))
    p.add_argument("--adapter")
    p.add_argument("--batch", type=int, default=4)
    p.add_argument("--limit", type=int)
    args = p.parse_args()

    model, tok = load(args.model, adapter_path=args.adapter)
    rows = [json.loads(line) for line in open(ROOT / "data/valid.jsonl")][: args.limit]
    prompts = [
        tok.apply_chat_template(ex["messages"][:-1], tools=ex["tools"], add_generation_prompt=True,
                                enable_thinking=False, tokenize=True, return_dict=False)
        for ex in rows
    ]
    order = sorted(range(len(rows)), key=lambda i: len(prompts[i]))  # similar lengths batch well
    outputs, start = {}, time.time()
    for b in range(0, len(order), args.batch):
        ids = order[b : b + args.batch]
        for i, text in zip(ids, batch_generate(model, tok, [prompts[i] for i in ids], max_tokens=512).texts,
                           strict=True):
            outputs[i] = text
        print(f"{len(outputs)}/{len(rows)}  {time.time() - start:.0f}s", flush=True)

    stats, failures = defaultdict(Counter), []
    for i, ex in enumerate(rows):
        ref = [(c["function"]["name"], c["function"]["arguments"])
               for c in ex["messages"][-1].get("tool_calls") or []]
        pred = parse_calls(outputs[i])
        ok = {"decision": False, "tool": False, "exact": False}
        if pred is not None:
            ok["decision"] = bool(pred) == bool(ref)
            ok["tool"] = sorted(n for n, _ in pred) == sorted(n for n, _ in ref)
            ok["exact"] = canon(pred) == canon(ref)
        for k in (kind(ex), "ALL"):
            stats[k]["n"] += 1
            stats[k]["bad_json"] += pred is None
            for m, v in ok.items():
                stats[k][m] += v
        if not ok["exact"]:
            failures.append({"i": i, "kind": kind(ex), "last": ex["messages"][-2].get("content", "")[:300],
                             "expected": ref, "got": outputs[i][:600]})

    result = {"suite": "seen", "name": args.name, "adapter": args.adapter, "seconds": round(time.time() - start),
              "stats": {k: dict(v) for k, v in stats.items()}, "failures": failures}
    out = ROOT / "evals/results" / f"seen-{args.name}.json"
    out.parent.mkdir(exist_ok=True)
    out.write_text(json.dumps(result, indent=1, ensure_ascii=False))
    for k, s in sorted(stats.items()):
        print(f"{k:28} n={s['n']:<4} decision={s['decision'] / s['n']:.1%}  tool={s['tool'] / s['n']:.1%}  "
              f"exact={s['exact'] / s['n']:.1%}  bad_json={s['bad_json']}")


if __name__ == "__main__":
    main()
