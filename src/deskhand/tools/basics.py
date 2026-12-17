"""Exact answers for things language models get wrong: arithmetic, units and time."""

import ast
import math
import operator
import re
from datetime import datetime
from typing import Annotated
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from pydantic import Field

from ..registry import ToolError, tool

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv,
        ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.USub: operator.neg, ast.UAdd: operator.pos}
_FUNCS = {"sqrt": math.sqrt, "log": math.log, "log10": math.log10, "sin": math.sin, "cos": math.cos,
          "tan": math.tan, "abs": abs, "round": round, "min": min, "max": max}
_CONSTS = {"pi": math.pi, "e": math.e}


def _eval(node):
    if isinstance(node, ast.Expression):
        return _eval(node.body)
    if isinstance(node, ast.Constant) and type(node.value) in (int, float):
        return node.value
    if isinstance(node, ast.BinOp):
        a, b = _eval(node.left), _eval(node.right)
        if isinstance(node.op, ast.Pow):
            if abs(b) > 1000 or abs(a) > 1e12:  # 9**9**9 would freeze the app
                raise ValueError("exponent too large")
            return a**b
        if type(node.op) in _OPS:
            return _OPS[type(node.op)](a, b)
    if isinstance(node, ast.UnaryOp) and type(node.op) in _OPS:
        return _OPS[type(node.op)](_eval(node.operand))
    if isinstance(node, ast.Name) and node.id in _CONSTS:
        return _CONSTS[node.id]
    if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in _FUNCS:
        return _FUNCS[node.func.id](*[_eval(a) for a in node.args])
    raise ValueError("only numbers, + - * / ** % and basic functions are supported")


def _plain(expression: str) -> str:
    """Accept the ways people and models write sums: '15% of 2,340', '20%', '2^3'."""
    text = expression.replace("^", "**").replace("×", "*").replace("÷", "/").replace("−", "-")
    if not re.search(r"[A-Za-z]\w*\s*\(", text):  # in max(1,200) the comma separates two numbers
        text = re.sub(r"(?<=\d),(?=\d{3}\b)", "", text)
    text = re.sub(r"(\d+(?:\.\d+)?)\s*%\s*of\b", r"(\1/100)*", text, flags=re.I)
    return re.sub(r"(\d+(?:\.\d+)?)\s*%(?!\s*[\w(.])", r"(\1/100)", text)


@tool(keywords="math percent percentage % tip sum multiply divide plus minus total average how much square root")
def calculate(expression: Annotated[str, Field(description="Expression, e.g. '(1250 * 0.07) / 12'",
                                               max_length=500)]):
    """Evaluate a math expression exactly."""
    try:
        result = _eval(ast.parse(_plain(expression).strip(), mode="eval"))
    except (ValueError, SyntaxError, ZeroDivisionError, OverflowError, TypeError) as e:
        raise ToolError(f"cannot evaluate: {e}") from None
    return {"expression": expression, "result": round(result, 10) if isinstance(result, float) else result}


@tool(keywords="clock timezone what time is it now in city")
def get_current_time(timezone: Annotated[str, Field(description="IANA timezone name, e.g. 'Asia/Tokyo'")]):
    """Get the current date and time in a timezone."""
    try:
        now = datetime.now(ZoneInfo(timezone))
    except (ZoneInfoNotFoundError, ValueError):
        raise ToolError(f"unknown timezone '{timezone}', use a name like 'Europe/Paris'") from None
    return {"timezone": timezone, "datetime": now.strftime("%Y-%m-%dT%H:%M:%S"),
            "weekday": now.strftime("%A"), "utc_offset": now.strftime("%z")}


_UNITS = {  # unit: (dimension, size in the base unit)
    "m": ("length", 1), "km": ("length", 1000), "cm": ("length", 0.01), "mm": ("length", 0.001),
    "mi": ("length", 1609.344), "ft": ("length", 0.3048), "in": ("length", 0.0254), "yd": ("length", 0.9144),
    "kg": ("mass", 1), "g": ("mass", 0.001), "mg": ("mass", 1e-6), "lb": ("mass", 0.45359237),
    "oz": ("mass", 0.028349523125), "t": ("mass", 1000),
    "l": ("volume", 1), "ml": ("volume", 0.001), "gal": ("volume", 3.785411784), "cup": ("volume", 0.2365882365),
    "imp_gal": ("volume", 4.54609), "fl oz": ("volume", 0.0295735295625), "tbsp": ("volume", 0.01478676478),
    "tsp": ("volume", 0.00492892159),
    "km/h": ("speed", 1), "mph": ("speed", 1.609344), "m/s": ("speed", 3.6), "knots": ("speed", 1.852),
    "m2": ("area", 1), "ft2": ("area", 0.09290304), "acre": ("area", 4046.8564224), "ha": ("area", 10000),
    "b": ("data", 1), "kb": ("data", 1e3), "mb": ("data", 1e6), "gb": ("data", 1e9), "tb": ("data", 1e12),
}
_ALIASES = {"miles": "mi", "mile": "mi", "kilometers": "km", "kilometres": "km", "meters": "m", "metres": "m",
            "feet": "ft", "foot": "ft", "inches": "in", "inch": "in", "pounds": "lb", "lbs": "lb", "ounces": "oz",
            "kilograms": "kg", "grams": "g", "liters": "l", "litres": "l", "gallons": "gal", "cups": "cup",
            "celsius": "c", "fahrenheit": "f", "kelvin": "k", "kph": "km/h", "acres": "acre"}


@tool(keywords="convert kilometers miles pounds kilograms celsius fahrenheit feet inches meters litres cups")
def unit_convert(value: float, from_unit: Annotated[str, Field(description="e.g. 'km', 'mi', 'kg', 'lb', 'c', 'f'")],
                 to_unit: str):
    """Convert a value between units of length, mass, volume, speed, area, data or temperature."""
    f, t = (_ALIASES.get(u.lower().strip("° "), u.lower().strip("° ")) for u in (from_unit, to_unit))
    if {f, t} <= {"c", "f", "k"}:
        c = {"c": value, "f": (value - 32) * 5 / 9, "k": value - 273.15}[f]
        out = {"c": c, "f": c * 9 / 5 + 32, "k": c + 273.15}[t]
    elif f in _UNITS and t in _UNITS and _UNITS[f][0] == _UNITS[t][0]:
        out = value * _UNITS[f][1] / _UNITS[t][1]
    else:
        raise ToolError(f"cannot convert '{from_unit}' to '{to_unit}'")
    return {"value": value, "from_unit": from_unit, "to_unit": to_unit, "result": round(out, 4)}
