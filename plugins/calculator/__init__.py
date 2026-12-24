"""calculator: exposes hcalc.py (hermes/toolkit, or the bundled copy) as the `calculator` tool."""

from __future__ import annotations

import importlib.util
import json
import os

# Engine: the shared toolkit copy when this PC has one (also used by the `hcalc` CLI), else the copy
# bundled next to this file, so the plugin works on a PC that only got the plugin folder.
_HERMES_HOME = os.environ.get("HERMES_HOME") or os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local"), "hermes")
_SHARED = os.path.join(_HERMES_HOME, "toolkit", "hcalc.py")
_BUNDLED = os.path.join(os.path.dirname(os.path.abspath(__file__)), "hcalc.py")
_ENGINE = _SHARED if os.path.isfile(_SHARED) else _BUNDLED


def _load_engine():
    spec = importlib.util.spec_from_file_location("hermes_hcalc", _ENGINE)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


_hcalc = _load_engine()

SCHEMA = {
    "name": "calculator",
    "description": (
        "Scientific/engineering calculator. ALWAYS use this for arithmetic instead of computing in your "
        "head. Python-like syntax: + - * / // % ** (^ = power), parentheses, 6.02e23, 0xFF, 0b1010, "
        "complex 3+4j. Several steps with variables separated by ';' (R1=4.7e3; R2=10e3; R1*R2/(R1+R2)); "
        "the last line is the result. log = log10, ln = natural log. Trig uses radians unless angle='deg' "
        "(or use sind/cosd/tand/asind/acosd/atand). " + _hcalc.HELP +
        " Returns display (formatted), result (raw), and scientific/engineering notation for big or small numbers."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "expression": {"type": "string", "description": "Math expression, e.g. 'sqrt(3^2 + 4^2)' or "
                           "'V=5; I=2.2e-3; V/I'"},
            "angle": {"type": "string", "enum": ["rad", "deg"],
                      "description": "Angle unit for sin/cos/tan and their inverses. Default 'rad'."},
        },
        "required": ["expression"],
    },
}


def _handle(params, **kwargs):
    if isinstance(params, str):                      # some models send the expression itself
        params = {"expression": params}
    params = params if isinstance(params, dict) else {}
    expression = params.get("expression")
    try:
        result = _hcalc.calculate("" if expression is None else str(expression), str(params.get("angle") or "rad"))
    except Exception as exc:                         # the model gets an error it can read, never a crashed tool
        result = {"ok": False, "expression": str(expression), "error": f"{type(exc).__name__}: {exc}"}
    return json.dumps(result, ensure_ascii=False)


def register(ctx):
    ctx.register_tool(name="calculator", toolset="calculator", schema=SCHEMA, handler=_handle,
                      description="Scientific/engineering calculator (trig rad/deg, logs, complex, stats, "
                                  "constants, engineering notation). Use for every calculation.",
                      emoji="🧮")
