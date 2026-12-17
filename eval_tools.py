"""Evaluate tool-calling accuracy on data/valid.jsonl.

Usage:
  .venv/bin/python eval_tools.py                     # base model + ./adapters
  .venv/bin/python eval_tools.py --no-adapter        # base model only (baseline)
  .venv/bin/python eval_tools.py --limit 50 --show 5 # quick run, print 5 mistakes
"""
import argparse, json, re
from collections import Counter, defaultdict

from mlx_lm import generate, load

p = argparse.ArgumentParser()
p.add_argument("--model", default="./base_model_4bit")
p.add_argument("--adapter", default="./adapters")
p.add_argument("--no-adapter", action="store_true")
p.add_argument("--data", default="./data/valid.jsonl")
p.add_argument("--limit", type=int, default=0)
p.add_argument("--max-tokens", type=int, default=512)
p.add_argument("--show", type=int, default=10, help="print this many failures")
args = p.parse_args()

model, tok = load(args.model, adapter_path=None if args.no_adapter else args.adapter)
rows = [json.loads(l) for l in open(args.data)]
if args.limit:
    rows = rows[: args.limit]

CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)


def parse_calls(text):
    """Return (list of (name, args) or None if any block is malformed JSON, remaining text)."""
    calls = []
    for blob in CALL_RE.findall(text):
        try:
            obj = json.loads(blob)
            calls.append((obj["name"], obj.get("arguments", {})))
        except (json.JSONDecodeError, KeyError, TypeError):
            return None, text
    rest = CALL_RE.sub("", text).split("</think>")[-1].strip()
    return calls, rest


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
    prior_tool = any(m["role"] == "tool" for m in ex["messages"][:-1])
    if not ref:
        return "text answer" + (" (after tool result)" if prior_tool else " (no call)")
    base = "parallel calls" if len(ref) > 1 else "single call"
    return base + (" (chained)" if prior_tool else "")


stats = defaultdict(Counter)
failures = []
for i, ex in enumerate(rows):
    prompt = tok.apply_chat_template(
        ex["messages"][:-1], tools=ex["tools"], add_generation_prompt=True,
        enable_thinking=False, tokenize=False,
    )
    out = generate(model, tok, prompt=prompt, max_tokens=args.max_tokens)
    ref_calls = [(c["function"]["name"], c["function"]["arguments"])
                 for c in ex["messages"][-1].get("tool_calls") or []]
    pred_calls, _ = parse_calls(out)
    k = kind(ex)
    s = stats[k]
    s["n"] += 1
    if pred_calls is None:
        s["bad_json"] += 1
        ok_decision = ok_names = ok_exact = False
    else:
        ok_decision = bool(pred_calls) == bool(ref_calls)
        ok_names = sorted(n for n, _ in pred_calls) == sorted(n for n, _ in ref_calls)
        ok_exact = canon(pred_calls) == canon(ref_calls)
    s["decision"] += ok_decision
    s["tool_names"] += ok_names
    s["exact_args"] += ok_exact
    if not ok_exact:
        failures.append((i, k, ex["messages"][-2]["content"] if ex["messages"][-2]["role"] == "user" else "(after tool result)",
                         ref_calls, out))
    print(f"\r{i + 1}/{len(rows)}", end="", flush=True)

print("\n")
hdr = f"{'case':38} {'n':>4} {'call/no-call':>13} {'right tool':>11} {'exact args':>11} {'bad JSON':>9}"
print(hdr); print("-" * len(hdr))
tot = Counter()
for k in sorted(stats):
    s = stats[k]; tot.update(s)
    print(f"{k:38} {s['n']:4} {s['decision']/s['n']:13.1%} {s['tool_names']/s['n']:11.1%} "
          f"{s['exact_args']/s['n']:11.1%} {s['bad_json']:9}")
print("-" * len(hdr))
print(f"{'ALL':38} {tot['n']:4} {tot['decision']/tot['n']:13.1%} {tot['tool_names']/tot['n']:11.1%} "
      f"{tot['exact_args']/tot['n']:11.1%} {tot['bad_json']:9}")
print("\n'exact args' is only meaningful for call rows; for text-answer rows it means 'correctly made no call'.")

for i, k, user, ref, out in failures[: args.show]:
    print(f"\n--- #{i} [{k}] ---\nUSER: {user[:300]}\nEXPECTED: {json.dumps(ref, ensure_ascii=False)}\nGOT: {out.strip()[:600]}")
