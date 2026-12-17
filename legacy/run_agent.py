"""Run the fine-tuned model as a tool-calling agent.

The model decides which tool to call; this script executes the real Python
function, sends the result back, and loops until the model gives a text answer.

Usage:
  .venv/bin/python run_agent.py                         # interactive chat
  .venv/bin/python run_agent.py -p "What's 18% of 2450?"  # one-shot
  .venv/bin/python run_agent.py --no-adapter            # compare with base model
"""
import argparse, ast, json, math, operator, os, re, smtplib, urllib.parse, urllib.request
from datetime import datetime
from email.message import EmailMessage
from email.utils import make_msgid
from zoneinfo import ZoneInfo

from mlx_lm import generate, load

CATALOG = json.load(open("tools_catalog.json"))


# ---------------------------------------------------------------- tool implementations
# Replace the stubs with real APIs as needed. Each function takes the model's
# arguments as keyword args and returns something JSON-serializable.

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul,
        ast.Div: operator.truediv, ast.Pow: operator.pow, ast.Mod: operator.mod,
        ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"sqrt": math.sqrt, "log": math.log, "log10": math.log10, "sin": math.sin,
          "cos": math.cos, "tan": math.tan, "abs": abs, "round": round, "pi": math.pi, "e": math.e}


def _safe_eval(node):
    if isinstance(node, ast.Expression):
        return _safe_eval(node.body)
    if isinstance(node, ast.Constant) and isinstance(node.value, (int, float)):
        return node.value
    if isinstance(node, ast.BinOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.left), _safe_eval(node.right))
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_safe_eval(node.operand))
    if isinstance(node, ast.Name) and node.id in _FUNCS:
        return _FUNCS[node.id]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
        return _FUNCS[node.func.id](*[_safe_eval(a) for a in node.args])
    raise ValueError("unsupported expression")


def calculate(expression):
    return {"expression": expression, "result": _safe_eval(ast.parse(expression, mode="eval"))}


def get_current_time(timezone):
    now = datetime.now(ZoneInfo(timezone))
    return {"timezone": timezone, "datetime": now.strftime("%Y-%m-%dT%H:%M:%S"),
            "weekday": now.strftime("%A"), "utc_offset": now.strftime("%z")}


_UNITS = {  # factor to a base unit per dimension
    "m": ("len", 1), "km": ("len", 1000), "cm": ("len", 0.01), "mm": ("len", 0.001),
    "mi": ("len", 1609.344), "ft": ("len", 0.3048), "in": ("len", 0.0254), "yd": ("len", 0.9144),
    "kg": ("mass", 1), "g": ("mass", 0.001), "lb": ("mass", 0.45359237), "oz": ("mass", 0.028349523125),
    "l": ("vol", 1), "ml": ("vol", 0.001), "gal": ("vol", 3.785411784), "imp_gal": ("vol", 4.54609),
    "cup": ("vol", 0.2365882365), "fl oz": ("vol", 0.0295735295625),
    "km/h": ("speed", 1), "mph": ("speed", 1.609344), "m/s": ("speed", 3.6), "knots": ("speed", 1.852),
    "m2": ("area", 1), "ft2": ("area", 0.09290304),
}


def unit_convert(value, from_unit, to_unit):
    f, t = from_unit.lower(), to_unit.lower()
    temps = {"c", "f", "k"}
    if f in temps and t in temps:
        c = {"c": value, "f": (value - 32) * 5 / 9, "k": value - 273.15}[f]
        out = {"c": c, "f": c * 9 / 5 + 32, "k": c + 273.15}[t]
    else:
        (df, ff), (dt, ft) = _UNITS[f], _UNITS[t]
        if df != dt:
            raise ValueError(f"cannot convert {from_unit} to {to_unit}")
        out = value * ff / ft
    return {"value": value, "from_unit": from_unit, "to_unit": to_unit, "result": round(out, 4)}


def _get_json(url):
    with urllib.request.urlopen(url, timeout=10) as r:
        return json.load(r)


_WMO = {0: "clear", 1: "mainly clear", 2: "partly cloudy", 3: "overcast", 45: "fog", 48: "fog",
        51: "light drizzle", 53: "drizzle", 55: "heavy drizzle", 61: "light rain", 63: "rain",
        65: "heavy rain", 71: "light snow", 73: "snow", 75: "heavy snow", 80: "rain showers",
        81: "rain showers", 82: "violent rain showers", 95: "thunderstorm"}


def get_current_weather(location, unit="celsius"):
    """Real data from Open-Meteo (free, no API key)."""
    name = location.split(",")[0].strip()
    geo = _get_json("https://geocoding-api.open-meteo.com/v1/search?count=1&name=" + urllib.parse.quote(name))
    if not geo.get("results"):
        return {"error": f"location not found: {location}"}
    g = geo["results"][0]
    q = urllib.parse.urlencode({
        "latitude": g["latitude"], "longitude": g["longitude"],
        "current": "temperature_2m,relative_humidity_2m,wind_speed_10m,weather_code",
        "temperature_unit": unit})
    cur = _get_json("https://api.open-meteo.com/v1/forecast?" + q)["current"]
    return {"location": f"{g['name']}, {g.get('country', '')}", "temperature": cur["temperature_2m"],
            "unit": unit, "condition": _WMO.get(cur["weather_code"], "unknown"),
            "humidity": cur["relative_humidity_2m"], "wind_kph": cur["wind_speed_10m"]}


def _load_dotenv(path=".env"):
    """Minimal .env reader so credentials stay out of the code."""
    if not os.path.exists(path):
        return
    for line in open(path):
        line = line.strip()
        if line and not line.startswith("#") and "=" in line:
            k, v = line.split("=", 1)
            os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


CONTACTS_FILE = "contacts.json"
_EMAIL_RE = re.compile(r"[^@\s]+@[^@\s]+\.[^@\s]+")


def load_contacts():
    """contacts.json: {"name": "addr@x.com", "group": ["name", "addr@y.com", ...]}"""
    if not os.path.exists(CONTACTS_FILE):
        return {}
    return {k.lower(): v for k, v in json.load(open(CONTACTS_FILE)).items()}


def resolve_recipients(items, contacts, _seen=None):
    """Turn names/groups/addresses into a de-duplicated list of addresses."""
    _seen = _seen if _seen is not None else set()
    out, unknown = [], []
    for item in items:
        item = item.strip()
        key = item.lower()
        if _EMAIL_RE.fullmatch(item):
            out.append(item)
        elif key in contacts and key not in _seen:
            _seen.add(key)
            v = contacts[key]
            sub, unk = resolve_recipients([v] if isinstance(v, str) else v, contacts, _seen)
            out += sub; unknown += unk
        else:
            unknown.append(item)
    return list(dict.fromkeys(out)), unknown


def send_email(to, subject, body, cc=None):
    """Send real email through Gmail SMTP using an App Password.

    Needs GMAIL_ADDRESS and GMAIL_APP_PASSWORD (in the environment or ./.env).
    Asks for confirmation in the terminal before every send.
    """
    _load_dotenv()
    sender, password = os.environ.get("GMAIL_ADDRESS"), os.environ.get("GMAIL_APP_PASSWORD")
    if not sender or not password:
        return {"error": "GMAIL_ADDRESS / GMAIL_APP_PASSWORD not set"}
    contacts = load_contacts()
    to, bad_to = resolve_recipients([to] if isinstance(to, str) else list(to), contacts)
    cc, bad_cc = resolve_recipients([cc] if isinstance(cc, str) else list(cc or []), contacts)
    if bad_to or bad_cc:
        return {"error": f"unknown contact or invalid address: {', '.join(bad_to + bad_cc)}",
                "known_contacts": sorted(contacts)}
    if not to:
        return {"error": "no recipients"}

    print(f"\n  ---- email draft ----\n  From:    {sender}\n  To:      {', '.join(to)}")
    if cc:
        print(f"  Cc:      {', '.join(cc)}")
    print(f"  Subject: {subject}\n\n  {body}\n  ---------------------")
    try:
        ok = input("  Send this email? [y/N] ").strip().lower() == "y"
    except EOFError:
        ok = False
    if not ok:
        return {"status": "cancelled", "reason": "user declined to send"}

    msg = EmailMessage()
    msg["From"], msg["To"], msg["Subject"] = sender, ", ".join(to), subject
    if cc:
        msg["Cc"] = ", ".join(cc)
    msg["Message-ID"] = make_msgid()
    msg.set_content(body)
    with smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=20) as s:
        s.login(sender, password.replace(" ", ""))
        s.send_message(msg)
    return {"status": "sent", "message_id": msg["Message-ID"], "to": to, "cc": cc}


def set_reminder(message, remind_at):  # stub
    return {"status": "scheduled", "reminder_id": "rem_local_001", "remind_at": remind_at}


TOOL_FUNCS = {f.__name__: f for f in
            [calculate, get_current_time, unit_convert, get_current_weather, send_email, set_reminder]}

# ---------------------------------------------------------------- agent loop

CALL_RE = re.compile(r"<tool_call>\s*(.*?)\s*</tool_call>", re.S)


def parse(text):
    text = text.split("</think>")[-1]
    calls = []
    for blob in CALL_RE.findall(text):
        try:
            obj = json.loads(blob)
            calls.append({"name": obj["name"], "arguments": obj.get("arguments", {})})
        except (json.JSONDecodeError, KeyError):
            calls.append({"name": None, "raw": blob})
    return calls, CALL_RE.sub("", text).strip()


def run_tool(call):
    fn = TOOL_FUNCS.get(call["name"])
    if fn is None:
        return {"error": f"unknown tool or malformed call: {call.get('name') or call.get('raw')}"}
    try:
        return fn(**call["arguments"])
    except Exception as e:  # report errors back to the model instead of crashing
        return {"error": f"{type(e).__name__}: {e}"}


def system_prompt():
    now = datetime.now()
    prompt = (f"You are a helpful assistant with access to tools. Call a tool only when needed; "
              f"otherwise answer directly. Current date and time: {now:%A, %Y-%m-%d %H:%M}.")
    contacts = load_contacts()
    if contacts:
        people = [f"{k} <{v}>" for k, v in contacts.items() if isinstance(v, str)]
        groups = [f"{k} ({len(v)} people)" for k, v in contacts.items() if not isinstance(v, str)]
        prompt += ("\nSaved contacts (you may pass these names directly as email recipients): "
                   + "; ".join(people + groups) + ".")
    return prompt


def agent_turn(model, tok, messages, tools, max_steps=5, verbose=True):
    for _ in range(max_steps):
        prompt = tok.apply_chat_template(messages, tools=tools, add_generation_prompt=True,
                                         enable_thinking=False, tokenize=False)
        out = generate(model, tok, prompt=prompt, max_tokens=768)
        calls, text = parse(out)
        if not calls:
            messages.append({"role": "assistant", "content": text})
            return text
        messages.append({"role": "assistant", "content": text, "tool_calls": [
            {"type": "function", "function": {"name": c["name"] or "invalid", "arguments": c.get("arguments", {})}}
            for c in calls]})
        for c in calls:  # parallel calls: run each, one tool message per call
            result = run_tool(c)
            if verbose:
                print(f"  -> {c.get('name')}({json.dumps(c.get('arguments', {}), ensure_ascii=False)})")
                print(f"  <- {json.dumps(result, ensure_ascii=False)[:300]}")
            messages.append({"role": "tool", "content": json.dumps(result, ensure_ascii=False)})
    return "(stopped: too many tool steps)"


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="./base_model_4bit")
    ap.add_argument("--adapter", default="./adapters")
    ap.add_argument("--no-adapter", action="store_true")
    ap.add_argument("-p", "--prompt", help="run a single prompt and exit")
    args = ap.parse_args()

    model, tok = load(args.model, adapter_path=None if args.no_adapter else args.adapter)
    tools = [CATALOG[name] for name in TOOL_FUNCS]  # only offer tools we can execute
    messages = [{"role": "system", "content": system_prompt()}]

    if args.prompt:
        messages.append({"role": "user", "content": args.prompt})
        print(agent_turn(model, tok, messages, tools))
        return
    print(f"Tools: {', '.join(TOOL_FUNCS)}. Ctrl-C to quit, '/reset' to clear history.")
    while True:
        try:
            user = input("\nyou> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if user == "/reset":
            messages = messages[:1]; continue
        if user:
            messages.append({"role": "user", "content": user})
            print("bot>", agent_turn(model, tok, messages, tools))


if __name__ == "__main__":
    main()
