"""hcalc: safe scientific / engineering calculator for Hermes (stdlib only, no eval).

CLI:   hcalc "sind(30) * 2"            hcalc --deg "sin(30) + cos(60)"
       hcalc "R1 = 4.7e3; R2 = 10e3; R1*R2/(R1+R2)"
Tool:  calculator(expression="...", angle="rad"|"deg")

Syntax: + - * / // % ** (^ also means power), parentheses, scientific notation (6.02e23),
hex/bin/oct literals (0xFF, 0b1010, 0o17), complex numbers (3+4j), variables with `;`
or new lines (a = 2; b = a**3; a + b). The value of the last line is the result.
"""
from __future__ import annotations

import ast
import cmath
import json
import math
import operator
import statistics
import sys
from fractions import Fraction

MAX_INT_BITS = 4096          # refuse integers larger than this (2**4096 ~ 1e1233)
MAX_BIG_BITS = 32768         # hard ceiling for lcm (factorial(3000) is 30,361 bits)
MAX_FACTORIAL = 3000
MAX_LIST_ITEMS = 10000       # lists (with everything nested in them) never grow past this
MAX_ROUND_DIGITS = 400
MAX_STATEMENTS = 50
MAX_EXPR_CHARS = 4000

# ------------------------------------------------------------------ constants (SI, CODATA 2018)
CONSTANTS = {
    "pi": math.pi, "e": math.e, "tau": math.tau, "inf": math.inf, "nan": math.nan,
    "phi": (1 + math.sqrt(5)) / 2,
    "c": 299_792_458.0,              # speed of light [m/s]
    "g": 9.80665,                    # standard gravity [m/s^2]
    "G": 6.67430e-11,                # gravitational constant [m^3/(kg s^2)]
    "h": 6.62607015e-34,             # Planck [J s]
    "hbar": 1.054571817e-34,         # reduced Planck [J s]
    "kB": 1.380649e-23,              # Boltzmann [J/K]
    "NA": 6.02214076e23,             # Avogadro [1/mol]
    "R": 8.314462618,                # gas constant [J/(mol K)]
    "qe": 1.602176634e-19,           # elementary charge [C]
    "me": 9.1093837015e-31,          # electron mass [kg]
    "mp": 1.67262192369e-27,         # proton mass [kg]
    "eps0": 8.8541878128e-12,        # vacuum permittivity [F/m]
    "mu0": 1.25663706212e-6,         # vacuum permeability [N/A^2]
    "sigma": 5.670374419e-8,         # Stefan-Boltzmann [W/(m^2 K^4)]
    "atm": 101_325.0,                # standard atmosphere [Pa]
}
CONSTANT_DOCS = {
    "c": "speed of light m/s", "g": "standard gravity m/s^2", "G": "gravitational constant",
    "h": "Planck J*s", "hbar": "reduced Planck", "kB": "Boltzmann J/K", "NA": "Avogadro 1/mol",
    "R": "gas constant J/(mol*K)", "qe": "elementary charge C", "me": "electron mass kg",
    "mp": "proton mass kg", "eps0": "vacuum permittivity F/m", "mu0": "vacuum permeability",
    "sigma": "Stefan-Boltzmann", "atm": "1 atm in Pa", "phi": "golden ratio",
}


# ------------------------------------------------------------------ helpers
def _is_complex(x):
    return isinstance(x, complex)


def _real_or_complex(fn_real, fn_complex):
    def f(x):
        if _is_complex(x):
            return fn_complex(x)
        try:
            return fn_real(x)
        except ValueError:           # e.g. sqrt(-4), log(-1) -> fall back to complex
            return fn_complex(x)
    return f


def _check_int(n, name):
    if isinstance(n, float) and n.is_integer():
        n = int(n)
    if not isinstance(n, int) or isinstance(n, bool):
        raise ValueError(f"{name} needs an integer, got {n!r}")
    return n


def _factorial(n):
    n = _check_int(n, "factorial")
    if n < 0 or n > MAX_FACTORIAL:
        raise ValueError(f"factorial argument must be 0..{MAX_FACTORIAL}")
    return math.factorial(n)


def _count(name, n, k, ordered):
    """nPr / nCr with a size check done before the (possibly endless) computation."""
    n, k = _check_int(n, name), _check_int(k, name)
    if 0 < k <= n:
        if ordered:  # nPr >= (n-k+1)^k and nPr >= k! >= (k/e)^k
            low = k * max(math.log2(n - k + 1), math.log2(k) - math.log2(math.e))
        else:        # nCr = nC(n-k) >= (n/j)^j with j = min(k, n-k)
            j = min(k, n - k)
            low = j * (math.log2(n) - math.log2(j)) if j else 0.0
        if low > MAX_INT_BITS:
            raise ValueError(f"{name} result too large (over {MAX_INT_BITS} bits)")
    r = math.perm(n, k) if ordered else math.comb(n, k)
    if r.bit_length() > MAX_INT_BITS:
        raise ValueError(f"{name} result too large (over {MAX_INT_BITS} bits)")
    return r


def _perm(n, k):
    return _count("nPr", n, k, True)


def _comb(n, k):
    return _count("nCr", n, k, False)


def _lcm(*a):
    out = 1
    for x in _flatten(a):
        out = math.lcm(out, _check_int(x, "lcm"))
        if out.bit_length() > MAX_BIG_BITS:
            raise ValueError(f"lcm result too large (over {MAX_BIG_BITS} bits)")
    return out


def _pow(a, b, m=None):
    """pow(a, b) with the same size limit as **; pow(a, b, m) is modular and stays small."""
    return _safe_pow(a, b) if m is None else pow(a, b, m)


def _root(x, n):
    """Real n-th root (odd roots of negatives stay real: root(-8, 3) = -2)."""
    if not _is_complex(x) and x < 0 and float(n).is_integer() and int(n) % 2 == 1:
        return -((-x) ** (1.0 / n))
    return x ** (1.0 / n)


def _size(x):
    """Items in a value: a list counts itself plus everything nested in it. Stops just past the limit."""
    count, stack = 0, [x]
    while stack and count <= MAX_LIST_ITEMS:
        v = stack.pop()
        count += 1
        if isinstance(v, (list, tuple)):
            stack.extend(v)
    return count


def _check_size(n):
    if n > MAX_LIST_ITEMS:
        raise ValueError(f"list too long (over {MAX_LIST_ITEMS} items)")


def _flatten(args):
    out = []
    for a in args:
        out.extend(a if isinstance(a, (list, tuple)) else [a])
        _check_size(len(out))
    return out


def _stat(fn):
    return lambda *a: fn(_flatten(a))


def _deg_trig(fn):
    return lambda x: fn(math.radians(x))


def _deg_inv(fn):
    return lambda x: math.degrees(fn(x))


def _polar(z):
    """(magnitude, angle in degrees)"""
    z = complex(z)
    return (abs(z), math.degrees(cmath.phase(z)))


def _rect(r, deg):
    return cmath.rect(r, math.radians(deg))


def _pct_change(old, new):
    return (new - old) / old * 100


def _db(ratio):
    """power ratio -> dB"""
    return 10 * math.log10(ratio)


def _db20(ratio):
    """amplitude (voltage/current) ratio -> dB"""
    return 20 * math.log10(ratio)


def _parallel(*rs):
    """resistors in parallel: 1 / (1/R1 + 1/R2 + ...)"""
    rs = _flatten(rs)
    return 1 / sum(1 / r for r in rs)


def _round(x, n=0):
    if n and abs(int(n)) > MAX_ROUND_DIGITS:
        raise ValueError(f"round digits must be within +/-{MAX_ROUND_DIGITS}")
    return round(x, int(n)) if n else round(x)


FUNCTIONS = {
    # basic
    "abs": abs, "round": _round, "floor": math.floor, "ceil": math.ceil, "trunc": math.trunc,
    "sign": lambda x: (x > 0) - (x < 0), "min": lambda *a: min(_flatten(a)), "max": lambda *a: max(_flatten(a)),
    "mod": lambda a, b: a % b, "gcd": lambda *a: math.gcd(*[_check_int(x, "gcd") for x in _flatten(a)]),
    "lcm": _lcm,
    "hypot": math.hypot, "fraction": lambda x, max_den=10**6: str(Fraction(x).limit_denominator(int(max_den))),
    # powers / roots / logs
    "sqrt": _real_or_complex(math.sqrt, cmath.sqrt), "cbrt": lambda x: _root(x, 3), "root": _root,
    "exp": _real_or_complex(math.exp, cmath.exp), "pow": _pow,
    "ln": _real_or_complex(math.log, cmath.log), "log": _real_or_complex(math.log10, cmath.log10),
    "log10": _real_or_complex(math.log10, cmath.log10), "log2": math.log2,
    "logb": lambda x, b: math.log(x, b),
    # trig (radians) and degree versions
    "sin": _real_or_complex(math.sin, cmath.sin), "cos": _real_or_complex(math.cos, cmath.cos),
    "tan": _real_or_complex(math.tan, cmath.tan),
    "asin": _real_or_complex(math.asin, cmath.asin), "acos": _real_or_complex(math.acos, cmath.acos),
    "atan": _real_or_complex(math.atan, cmath.atan), "atan2": math.atan2,
    "sinh": math.sinh, "cosh": math.cosh, "tanh": math.tanh,
    "asinh": math.asinh, "acosh": math.acosh, "atanh": math.atanh,
    "sind": _deg_trig(math.sin), "cosd": _deg_trig(math.cos), "tand": _deg_trig(math.tan),
    "asind": _deg_inv(math.asin), "acosd": _deg_inv(math.acos), "atand": _deg_inv(math.atan),
    "atan2d": lambda y, x: math.degrees(math.atan2(y, x)),
    "deg": math.degrees, "rad": math.radians,
    # combinatorics
    "factorial": _factorial, "fact": _factorial, "nPr": _perm, "nCr": _comb, "perm": _perm, "comb": _comb,
    # complex
    "real": lambda z: complex(z).real, "imag": lambda z: complex(z).imag, "conj": lambda z: complex(z).conjugate(),
    "arg": lambda z: math.degrees(cmath.phase(complex(z))), "polar": _polar, "rect": _rect,
    # statistics (accept numbers or a list)
    "sum": _stat(math.fsum), "mean": _stat(statistics.fmean), "median": _stat(statistics.median),
    "stdev": _stat(statistics.stdev), "pstdev": _stat(statistics.pstdev),
    "var": _stat(statistics.variance), "pvar": _stat(statistics.pvariance),
    # base conversion (return strings)
    "hex": lambda n: hex(_check_int(n, "hex")), "bin": lambda n: bin(_check_int(n, "bin")),
    "oct": lambda n: oct(_check_int(n, "oct")),
    "base": lambda n, b: _to_base(_check_int(n, "base"), _check_int(b, "base")),
    # engineering helpers
    "pct": _pct_change, "db": _db, "db20": _db20, "parallel": _parallel,
    "c2f": lambda c: c * 9 / 5 + 32, "f2c": lambda f: (f - 32) * 5 / 9, "c2k": lambda c: c + 273.15,
}


def _to_base(n, b):
    if not 2 <= b <= 36:
        raise ValueError("base must be 2..36")
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    if n == 0:
        return "0"
    sign, n, out = ("-" if n < 0 else ""), abs(n), []
    while n:
        n, r = divmod(n, b)
        out.append(digits[r])
    return sign + "".join(reversed(out))


# ------------------------------------------------------------------ safe evaluator
def _safe_pow(a, b):
    if isinstance(a, int) and isinstance(b, int) and b > 0:
        if abs(a) > 1 and b * max(1, a.bit_length()) > MAX_INT_BITS:
            raise ValueError(f"result too large (over {MAX_INT_BITS} bits); use floats, e.g. {a}.0**{b}")
    return operator.pow(a, b)


def _no_text(a, b):
    if isinstance(a, str) or isinstance(b, str):
        raise ValueError("text results (hex, bin, oct, base, fraction) cannot be used in arithmetic")


def _safe_add(a, b):
    _no_text(a, b)
    if isinstance(a, (list, tuple)) and isinstance(b, (list, tuple)):
        _check_size(_size(a) + _size(b) - 1)
    return operator.add(a, b)


def _safe_mul(a, b):
    _no_text(a, b)
    for seq, n in ((a, b), (b, a)):
        if isinstance(seq, (list, tuple)) and isinstance(n, int):
            _check_size(1 + (_size(seq) - 1) * max(n, 0))
    r = operator.mul(a, b)
    if isinstance(r, int) and r.bit_length() > MAX_INT_BITS:
        raise ValueError(f"result too large (over {MAX_INT_BITS} bits)")
    return r


_BINOPS = {
    ast.Add: _safe_add, ast.Sub: operator.sub, ast.Mult: _safe_mul, ast.Div: operator.truediv,
    ast.FloorDiv: operator.floordiv, ast.Mod: operator.mod, ast.Pow: _safe_pow,
}
_UNARY = {ast.UAdd: operator.pos, ast.USub: operator.neg}


class _Evaluator:
    def __init__(self, angle: str = "rad"):
        self.vars: dict[str, object] = {}
        self.funcs = dict(FUNCTIONS)
        if angle == "deg":  # plain sin/cos/... take and return degrees
            for name in ("sin", "cos", "tan", "asin", "acos", "atan"):
                self.funcs[name] = self.funcs[name + "d"]
            self.funcs["atan2"] = self.funcs["atan2d"]

    def run(self, source: str):
        if len(source) > MAX_EXPR_CHARS:
            raise ValueError("expression too long")
        source = source.replace("×", "*").replace("÷", "/").replace("−", "-").replace("π", "pi")
        source = source.replace("^", "**")
        lines = [ln.strip() for ln in source.replace(";", "\n").splitlines()]
        tree = ast.parse("\n".join(ln for ln in lines if ln), mode="exec")
        if len(tree.body) > MAX_STATEMENTS:
            raise ValueError("too many statements")
        result = None
        for stmt in tree.body:
            if isinstance(stmt, ast.Assign) and len(stmt.targets) == 1 and isinstance(stmt.targets[0], ast.Name):
                name = stmt.targets[0].id
                if name in self.funcs:
                    raise ValueError(f"'{name}' is a function name; pick another variable name")
                result = self.vars[name] = self._eval(stmt.value)
            elif isinstance(stmt, ast.Expr):
                result = self._eval(stmt.value)
            else:
                raise ValueError(f"unsupported statement: {ast.dump(stmt)[:60]}")
        if result is None:
            raise ValueError("nothing to calculate")
        return result

    def _eval(self, node):
        if isinstance(node, ast.Constant):
            if isinstance(node.value, (int, float, complex)) and not isinstance(node.value, bool):
                return node.value
            raise ValueError(f"unsupported literal {node.value!r}")
        if isinstance(node, ast.BinOp) and type(node.op) in _BINOPS:
            return _BINOPS[type(node.op)](self._eval(node.left), self._eval(node.right))
        if isinstance(node, ast.UnaryOp) and type(node.op) in _UNARY:
            return _UNARY[type(node.op)](self._eval(node.operand))
        if isinstance(node, ast.Name):
            if node.id in self.vars:
                return self.vars[node.id]
            if node.id in CONSTANTS:
                return CONSTANTS[node.id]
            raise ValueError(f"unknown name '{node.id}'")
        if isinstance(node, (ast.List, ast.Tuple)):
            items = [self._eval(e) for e in node.elts]
            _check_size(_size(items))
            return items
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name):
            fn = self.funcs.get(node.func.id)
            if fn is None:
                raise ValueError(f"unknown function '{node.func.id}'")
            if node.keywords:
                raise ValueError("keyword arguments are not supported")
            return fn(*[self._eval(a) for a in node.args])
        raise ValueError(f"unsupported syntax: {type(node).__name__}")


# ------------------------------------------------------------------ formatting
_SI = [(1e24, "Y"), (1e21, "Z"), (1e18, "E"), (1e15, "P"), (1e12, "T"), (1e9, "G"), (1e6, "M"), (1e3, "k"),
       (1.0, ""), (1e-3, "m"), (1e-6, "µ"), (1e-9, "n"), (1e-12, "p"), (1e-15, "f"), (1e-18, "a")]


def _sig(x: float, digits: int = 12) -> str:
    s = f"{x:.{digits}g}"
    if "e" in s:
        mant, exp = s.split("e")
        return f"{mant}e{int(exp)}"
    return s


def engineering(x: float) -> str:
    """4.7e-6 -> '4.7 µ'; 12345 -> '12.345 k' (exponent a multiple of 3)."""
    if x == 0 or not math.isfinite(x):
        return _sig(x)
    ax = abs(x)
    for scale, prefix in _SI:
        if ax >= scale:
            return f"{_sig(x / scale, 6)} {prefix}".rstrip()
    return _sig(x)


def scientific(x: float) -> str:
    return f"{x:.6e}"


def describe(value) -> dict:
    """Result plus readable forms."""
    if isinstance(value, str):
        return {"result": value, "display": value}
    if isinstance(value, (list, tuple)):
        parts = [describe(v)["display"] for v in value]
        return {"result": parts, "display": ", ".join(parts)}
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, int):
        out = {"result": value, "display": f"{value:,}"}
        if abs(value) >= 1000:
            out["scientific"] = scientific(float(value)) if value.bit_length() < 1000 else None
            out["engineering"] = engineering(float(value)) if value.bit_length() < 1000 else None
        return {k: v for k, v in out.items() if v is not None}
    if isinstance(value, complex):
        re_, im = _sig(value.real), _sig(abs(value.imag))
        mag, ang = abs(value), math.degrees(cmath.phase(value))
        return {"result": [value.real, value.imag],
                "display": f"{re_} {'-' if value.imag < 0 else '+'} {im}j",
                "polar": f"{_sig(mag, 8)} ∠ {_sig(ang, 8)}°"}
    if isinstance(value, float):
        if value.is_integer() and abs(value) < 1e15:
            disp = f"{int(value):,}"
        else:
            disp = _sig(value)
        out = {"result": value, "display": disp}
        if value != 0 and math.isfinite(value) and (abs(value) >= 1e4 or abs(value) < 1e-3):
            out["scientific"] = scientific(value)
            out["engineering"] = engineering(value)
        return out
    return {"result": str(value), "display": str(value)}


def calculate(expression: str, angle: str = "rad") -> dict:
    angle = (angle or "rad").strip().lower()
    if angle not in ("rad", "deg"):
        return {"ok": False, "error": "angle must be 'rad' or 'deg'"}
    ev = _Evaluator(angle)
    try:
        value = ev.run(expression)
    except ZeroDivisionError:
        return {"ok": False, "expression": expression, "error": "division by zero"}
    except SyntaxError as exc:
        return {"ok": False, "expression": expression, "error": f"syntax error: {exc.msg}"}
    except (ValueError, TypeError, OverflowError, statistics.StatisticsError) as exc:
        return {"ok": False, "expression": expression, "error": str(exc)}
    except RecursionError:
        return {"ok": False, "expression": expression,
                "error": "expression too deeply nested; split it into steps with variables (a = ...; b = ...)"}
    try:
        out = {"ok": True, "expression": expression, "angle": angle, **describe(value)}
        if ev.vars:
            out["variables"] = {k: describe(v)["display"] for k, v in ev.vars.items()}
    except (ValueError, OverflowError):
        return {"ok": False, "expression": expression,
                "error": "result has too many digits to print (over 4300); it cannot be shown in full"}
    return out


HELP = (
    "Functions: sin cos tan asin acos atan atan2 sinh cosh tanh (radians) | sind cosd tand asind acosd "
    "atand atan2d (degrees) | deg rad | sqrt cbrt root(x,n) exp ln log(=log10) log2 logb(x,b) | abs round "
    "floor ceil trunc sign mod gcd lcm hypot min max | factorial nPr nCr | real imag conj arg polar rect | "
    "sum mean median stdev pstdev var pvar | hex bin oct base(n,b) fraction | pct(old,new) db db20 "
    "parallel(R1,R2,..) c2f f2c c2k. Constants: " + ", ".join(f"{k} ({v})" for k, v in CONSTANT_DOCS.items())
    + ", pi, e, tau."
)


def main(argv: list[str]) -> int:
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")
    angle = "rad"
    args = [a for a in argv if a not in ("--deg", "--rad", "--json", "--help", "-h")]
    if "--deg" in argv:
        angle = "deg"
    if "--help" in argv or "-h" in argv or not args:
        print('usage: hcalc [--deg] [--json] "expression"\n' + HELP)
        return 0 if args or "--help" in argv or "-h" in argv else 2
    res = calculate(" ".join(args), angle)
    if "--json" in argv:
        print(json.dumps(res, ensure_ascii=False))
    elif res["ok"]:
        print(f"= {res['display']}")
        for key in ("scientific", "engineering", "polar"):
            if key in res:
                print(f"  {key}: {res[key]}")
        if "variables" in res:
            print("  variables: " + ", ".join(f"{k}={v}" for k, v in res["variables"].items()))
    else:
        print(f"error: {res['error']}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
