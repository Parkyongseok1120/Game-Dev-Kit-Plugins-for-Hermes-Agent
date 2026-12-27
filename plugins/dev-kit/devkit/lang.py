"""What a file is and how to read its code: kinds, comments, strings, functions, tests, assertions."""
from __future__ import annotations

import os
import re

from .util import indent_of, norm, short

# ------------------------------------------------------------------ what counts as what
INDENT_EXT = {".py", ".pyi", ".gd"}
TICK_EXT = {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".go"}
SQ_EXT = INDENT_EXT | {".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".rb", ".php", ".lua", ".dart"}
HASH_EXT = INDENT_EXT | {".rb", ".ex", ".exs"}
BRACE_EXT = {".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inl", ".m", ".mm", ".cs", ".java", ".kt", ".kts",
             ".scala", ".swift", ".go", ".rs", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".php", ".dart", ".zig"}
SRC_EXT = BRACE_EXT | INDENT_EXT | {".rb", ".lua", ".ex", ".exs", ".vue", ".hlsl", ".glsl", ".shader", ".usf", ".ush"}
SCRIPT_EXT = {".ps1", ".bat", ".cmd", ".sh", ".bash", ".zsh"}
CONFIG_EXT = {".ini", ".json", ".yaml", ".yml", ".toml", ".cfg", ".conf", ".xml", ".props", ".csproj", ".sln", ".gradle",
              ".cmake", ".uproject", ".uplugin", ".asmdef", ".godot", ".tscn", ".tres"}
DOC_EXT = {".md", ".markdown", ".txt", ".rst", ".adoc", ".org"}
LOG_EXT = {".log", ".txt", ".xml", ".trx", ".out", ".tap"}
LOG_DIRS = ("Saved/Logs", "logs", "Logs", "log", "TestResults", "test-results", "test-reports", "build/test-results",
            "build/reports", "target/surefire-reports", "reports", "artifacts")
SKIP_DIRS = {"node_modules", "bower_components", "vendor", "third_party", "thirdparty", "external", "build", "dist", "out",
             "target", "bin", "obj", "venv", "env", "__pycache__", "binaries", "intermediate", "deriveddatacache", "saved",
             "library", "temp", "logs", "content", "pods", "packages"}
EXT_ALT = "|".join(sorted((e[1:] for e in SRC_EXT | SCRIPT_EXT | CONFIG_EXT | {".md"}), key=len, reverse=True))

ASSERT_RE = re.compile(
    r"(?<![\w.])(?:"
    r"Test(?:True|False|Equal|NotEqual|Null|NotNull|Valid|Invalid|Same|NotSame|NearlyEqual|EqualInsensitive)\s*\("
    r"|UTEST_\w+\s*\(|AddError\s*\(|XCT(?:Assert\w*|Fail)\s*\(|TEST_ASSERT\w*\s*\("
    r"|(?:EXPECT|ASSERT|REQUIRE|CHECK|BOOST_CHECK|BOOST_REQUIRE|BOOST_TEST)(?:_\w+)?\s*\("
    r"|[Aa]ssert\w*!?\s*\(|expect(?:Later|Async|_\w+)?\s*\(|verify\w*\s*\(|fail\s*\("
    r"|(?:\w*Assert|assert|expect|should|require|chai)\.\w+"
    r"|assert\s+[^\s=]|assert_\w+\s+\S"
    r"|t\.(?:Error|Errorf|Fatal|Fatalf|Fail|FailNow)\s*\("
    r"|self\.(?:assert|fail)\w*\s*\("
    r"|pytest\.(?:raises|fail|approx|warns)\b"
    r")|\.should\b|\.Should\(\)")
WEAKEN_RE = re.compile(
    r"#\s*if\s+0\b|AddExpectedError|EAutomationTestFlags::Disabled|\bDISABLED_\w+|GTEST_SKIP"
    r"|@(?:unittest\.)?(?:skip\w*|expectedFailure)|pytest\.(?:mark\.)?(?:skip\w*|xfail)|self\.skipTest"
    r"|@(?:Ignore|Disabled)\b|\[(?:Ignore|Explicit)\b|\bSkip\s*=|Assert\.(?:Ignore|Inconclusive|Pass)\b"
    r"|\b(?:xit|xdescribe|xtest|xcontext)\s*\(|\b(?:it|test|describe|context)\.(?:skip|only|todo|failing)\b"
    r"|\bthis\.skip\s*\(|\bt\.Skip(?:f|Now)?\s*\(|#\[ignore\b|\bpending\s*\(|XCTSkip")
TEST_UNIT_RE = re.compile(
    r"(?:^|[\s(])(?:TEST|TEST_F|TEST_P|TYPED_TEST|TEST_CASE|SCENARIO|BOOST_AUTO_TEST_CASE|BOOST_FIXTURE_TEST_CASE)\s*\("
    r"|(?:^|\s)(?:it|It|test|specify)\s*(?:\.\w+(?:\([^)]*\))?)*\s*\("
    r"|@(?:Test|ParameterizedTest|RepeatedTest|TestFactory)\b"
    r"|\[(?:Test|TestCase|TestCaseSource|Fact|Theory|TestMethod|DataTestMethod|UnityTest)\b"
    r"|#\[(?:\w+::)*test\b|#\[rstest\b"
    r"|\b(?:def|func|fun|fn|function|void|async)\s+(?:test\w*|Test\w+|Benchmark[A-Z]\w*|Fuzz[A-Z]\w*)\s*\(")
MIXED_RE = re.compile(
    r"#\[(?:\w+::)*test\b|#\[cfg\(test\)\]|AUTOMATION_TEST\s*\(|@Test\b|\[(?:Test|Fact|Theory|TestMethod)\b"
    r"|^\s*(?:TEST|TEST_F|TEST_P|TEST_CASE)\s*\(|^\s*(?:import|from)\s+(?:unittest|pytest)\b"
    r"|^func\s+Test[A-Z]\w*\(\s*\w+\s+\*testing\.", re.M)
UE_DECL_RE = re.compile(r'IMPLEMENT_\w*AUTOMATION_TEST\s*\(\s*(\w+)\s*,\s*"([^"]+)"')
RETURN_RE = re.compile(r"(?<![\w.])return\b(?!\s+(?:false|False|FALSE)\b)")
STRING_RE = re.compile(r'"((?:\\.|[^"\\])*)"')


KIND_CODE = "code"
KIND_TEST = "test"
KIND_SCRIPT = "script"
KIND_SETTINGS = "settings"
KIND_DOC = "document"
KIND_BINARY = "binary"
KIND_OTHER = "other"
KIND_BUILD = "build"
CODE_TEST_KINDS = (KIND_CODE, KIND_TEST)


def kind_of(path: str, binary: bool = False) -> str:
    if binary:
        return KIND_BINARY
    stem, ext = os.path.splitext(os.path.basename(path))
    ext = ext.lower()
    if ext in SRC_EXT:
        if (re.search(r"(^|/)(tests?|specs?|__tests__|testing|unittests?)(/|$)", path, re.I)
                or re.search(r"(Tests?|Specs?)$", stem) or re.search(r"^test_|[._-](tests?|specs?)$", stem, re.I)):
            return KIND_TEST
        return KIND_CODE
    for kind, exts in ((KIND_SCRIPT, SCRIPT_EXT), (KIND_SETTINGS, CONFIG_EXT), (KIND_DOC, DOC_EXT)):
        if ext in exts:
            return kind
    return KIND_OTHER


_CS_DECL_MODS = frozenset({
    "public", "private", "protected", "internal", "static", "readonly", "const", "volatile",
    "virtual", "override", "abstract", "sealed", "new", "extern", "unsafe", "async", "ref",
    "in", "out", "params", "return", "throw", "case", "is", "as", "using", "class", "struct",
    "interface", "enum", "record", "namespace", "typeof", "sizeof", "nameof", "default", "var",
})


def cs_only_member_decl_name(code: str, name: str) -> bool:
    """True when every occurrence of `name` on a C# line is solely a property/field/parameter
    identifier declared after a different type (e.g. `public CraftJudgement Judgement { get; }`)."""
    matches = list(re.finditer(r"(?<![A-Za-z0-9_])" + re.escape(name) + r"(?![A-Za-z0-9_])", code))
    if not matches:
        return False
    for m in matches:
        before = code[:m.start()].rstrip()
        after = code[m.end():].lstrip()
        prev_tok = re.search(r"([A-Za-z_]\w*(?:<[^<>]+>)?(?:\[\]|\?)?)$", before)
        if not prev_tok:
            return False
        pt_base = re.split(r"[<\[\?]", prev_tok.group(1), maxsplit=1)[0]
        if pt_base in _CS_DECL_MODS or pt_base == name:
            return False
        if before.endswith((".", ":", "<", "(", ",", "=", "=>", "new")):
            return False
        if after and after[0] not in ("{", ";", ",", ")", "=", ">"):
            return False
    return True


class Lang:
    """How to read one source file: where comments and strings are, and how functions are delimited."""

    def __init__(self, path: str):
        ext = os.path.splitext(path)[1].lower()
        self.ext, self.indent, self.brace = ext, ext in INDENT_EXT, ext in BRACE_EXT
        self.sq, self.tick, self.hash = ext in SQ_EXT, ext in TICK_EXT, ext in HASH_EXT

    def code(self, line: str) -> str:
        """The line without the contents of its strings and without a trailing comment."""
        line = re.sub(r'"(?:\\.|[^"\\])*"', '""', line)
        line = re.sub(r"'(?:\\.|[^'\\])*'" if self.sq else r"'(?:\\.|[^'\\])'", "''", line)
        return line.split("#", 1)[0] if self.hash else line.split("//", 1)[0]

    def is_assert(self, line: str) -> bool:
        s = line.lstrip()
        if s.startswith(("//", "/*", "*")) or (self.hash and s.startswith("#")):
            return False
        return bool(ASSERT_RE.search(self.code(line)))

    def commented_assert(self, line: str) -> bool:
        m = re.match(r"\s*(?://|/\*|#(?![\[!]|\s*(?:if|include|define|pragma|region)\b))(.*)", line)
        return bool(m and ASSERT_RE.search(m.group(1)))


CONTROL = {"if", "else", "for", "foreach", "while", "do", "switch", "try", "catch", "finally", "case", "default", "using",
           "lock", "synchronized", "unsafe", "fixed", "checked", "unchecked", "match", "loop", "select", "guard", "when"}
TYPE_HEAD = re.compile(r"[^(=]*\b(?:class|struct|namespace|enum|interface|union|impl|trait|mod|record|module|object"
                       r"|extension|protocol)(?:\s+[\w<:]|\s*$)")
FUNC_TAIL = re.compile(r"\)\s*(?:(?:const|override|final|noexcept|mutable|volatile|async|rethrows|throws(?:\s+[\w.,\s]+)?"
                       r"|->\s*[^;{}=]+|:\s*[\w<>\[\],.?*&:\s|]+|where\s+[^{};]+)\s*)*$")
PREPROC = re.compile(r"\s*#\s*(?:include|import|define|undef|if|ifdef|ifndef|else|elif|endif|pragma|region|endregion"
                     r"|error|warning|line|nullable)\b")
DQ = re.compile(r'"(?:\\.|[^"\\])*"')
SQ_CHAR = re.compile(r"'(?:\\.|[^'\\])'")
SQ_FULL = re.compile(r"'(?:\\.|[^'\\])*'")


def is_function_head(head: str, ext: str) -> bool:
    """Whether the text in front of a `{` opens a function (a lambda counts), not a branch, a loop or a type."""
    head = re.sub(r"^template\s*<[^(){}]*>\s*", "", head)
    m = re.match(r"\W*(\w+)", head)
    if not m or m.group(1) in CONTROL:
        return False
    if head.endswith("=>"):
        return ext not in (".rs", ".scala")
    if head.endswith("->"):
        return ext == ".java"
    if ext == ".rs" and re.search(r"\|[^|]*\|$", head):
        return True
    if TYPE_HEAD.match(head) or re.search(r"\bnew\s+[\w.<>\[\], ]+\([^()]*\)$", head):
        return False
    if re.search(r"(?:[=(,]|\breturn)\s*\[[^\[\]]*\]$", head):
        return True
    return "(" in head and bool(FUNC_TAIL.search(head))


def brace_units(lines: list[str], lang: Lang) -> list[dict]:
    """Function bodies of a brace language: {head: first line of the signature, open, close, text: the signature}."""
    units, stack = [], []
    head, shown, head_line, paren, empty = "", "", 0, 0, True
    block = tick = False
    for no, raw in enumerate(lines, 1):
        if not block and not tick and PREPROC.match(raw):
            continue
        i, n = 0, len(raw)
        while i < n:
            if block or tick:
                j = raw.find("*/" if block else "`", i)
                if j < 0:
                    break
                i = j + (2 if block else 1)
                block = tick = False
                continue
            ch = raw[i]
            if raw.startswith("//", i):
                break
            if raw.startswith("/*", i):
                block, i = True, i + 2
                continue
            if ch == "`" and lang.tick:
                tick, i = True, i + 1
                continue
            if ch == '"' or ch == "'":
                m = DQ.match(raw, i) if ch == '"' else (SQ_FULL if lang.sq else SQ_CHAR).match(raw, i)
                if m:
                    if empty:
                        head_line, empty = no, False
                    head, shown, i = head + ch + ch, shown + m.group(0), m.end()
                    continue
                if ch == '"':
                    break                   # a string that does not end on this line
            if ch == "{":
                stack.append((is_function_head(norm(head), lang.ext), head_line or no, no, norm(shown), paren))
                head, shown, head_line, paren, empty = "", "", 0, 0, True
            elif ch == "}":
                paren = 0
                if stack:
                    is_fn, first, opened, text, paren = stack.pop()
                    if is_fn:
                        units.append({"head": first, "open": opened, "close": no, "text": text})
                head, shown, head_line, empty = "", "", 0, True
            elif ch == ";" and paren <= 0:
                head, shown, head_line, paren, empty = "", "", 0, 0, True
            else:
                paren += (ch == "(") - (ch == ")")
                if empty and not ch.isspace():
                    head_line, empty = no, False
                head += ch
                shown += ch
            i += 1
        head += " "
        shown += " "
        if len(head) > 900:
            head, shown = head[-600:], shown[-600:]
    return units


def indent_units(lines: list[str]) -> list[dict]:
    """Function bodies of an indentation language (def / func)."""
    units, opened, last, in_str = [], [], 0, ""
    for no, raw in enumerate(lines, 1):
        s = raw.strip()
        if in_str:
            if in_str in raw:
                in_str = ""
            continue
        if not s or s.startswith("#"):
            continue
        ind = indent_of(raw)
        while opened and ind <= opened[-1][0]:
            _, first, text = opened.pop()
            units.append({"head": first, "open": first, "close": last, "text": text})
        if re.match(r"(?:async\s+)?(?:static\s+)?(?:def|func)\s+\w+", s):
            opened.append((ind, no, s))
        last = no
        for quote in ('"""', "'''"):
            if s.count(quote) % 2 == 1:
                in_str = quote
                break
    units += [{"head": first, "open": first, "close": last, "text": text} for _, first, text in opened]
    return units


def units_of(lines: list[str], lang: Lang) -> list[dict]:
    return indent_units(lines) if lang.indent else brace_units(lines, lang) if lang.brace else []


def chain_at(units: list[dict], no: int) -> list[dict]:
    """The functions around a line, outermost first."""
    return sorted((u for u in units if u["head"] <= no <= u["close"]), key=lambda u: (u["head"], u["open"]))


def condition_text(lines: list[str], lang: Lang, unit: dict, no: int) -> str:
    """The line that opens the innermost block around `no`; empty when that block is the function itself."""
    same_line = lang.code(lines[no - 1]).split("return")[0].strip(" \t{")
    if same_line:
        return norm(same_line)               # `if (x) return;` on one line
    if lang.indent:
        ind = indent_of(lines[no - 1])
        for i in range(no - 1, unit["head"], -1):
            s = lines[i - 1]
            if s.strip() and not s.lstrip().startswith("#") and indent_of(s) < ind:
                return norm(s)
        return ""
    depth, opener = 0, {}
    for i in range(unit["open"], no):
        for ch in lang.code(lines[i - 1]):
            if ch == "{":
                depth += 1
                opener[depth] = i
            elif ch == "}":
                depth -= 1
    if depth > 1 and depth in opener:
        at = first = opener[depth]
        while first - 1 > unit["open"] and at - first < 4:
            before = lang.code(lines[first - 2]).strip()
            if not before or before[-1] in ";{}":
                break
            first -= 1
        return " ".join(norm(lines[j - 1]) for j in range(first, at + 1))
    prev = no - 1
    while prev > unit["open"] and not lines[prev - 1].strip():
        prev -= 1
    before = lang.code(lines[prev - 1]).strip() if prev > unit["open"] else ""
    return norm(lines[prev - 1]) if before and before[-1] not in ";{}" else ""


def ue_test_names(lines: list[str]) -> dict:
    """Unreal automation tests declared in a file: class -> (test path, line of the declaration)."""
    text = "\n".join(lines)
    return {m.group(1): (m.group(2), text.count("\n", 0, m.start()) + 1) for m in UE_DECL_RE.finditer(text)}


def unit_name(text: str, ue: dict) -> str:
    m = re.search(r"\b(\w+)::RunTest\b", text)
    if m and m.group(1) in ue:
        return ue[m.group(1)][0]
    m = re.search(r"\b(?:TEST|TEST_F|TEST_P|TYPED_TEST)\s*\(\s*(\w+)\s*,\s*(\w+)\s*\)", text)
    if m:
        return m.group(1) + "." + m.group(2)
    m = re.search(r"\b(?:it|It|test|specify|TEST_CASE|SCENARIO|BOOST_AUTO_TEST_CASE)\s*(?:\.\w+)*\s*\(\s*(?:TEXT\s*\(\s*)?"
                  r"([\"'`]?)([^\"'`,)]+)\1", text)
    if m:
        return m.group(2).strip()
    bare = re.sub(r"^(?:\s*(?:@[\w.]+(?:\([^)]*\))?|\[[^\]]*\]|#\[[^\]]*\]))+", "", text)
    bare = re.sub(r"^\s*func\s*\([^)]*\)", "func", bare)
    m = re.search(r"([\w:.~]+)\s*\(", bare)
    return m.group(1) if m else short(text, 70)


def is_test_unit(unit: dict) -> bool:
    return bool(TEST_UNIT_RE.search(unit["text"]) or re.search(r"::RunTest\b", unit["text"]))


_MASK_TOKENS: dict = {}


def _mask_tokens(lang: Lang) -> re.Pattern:
    key = (lang.hash, lang.indent, lang.tick, lang.sq)
    if key not in _MASK_TOKENS:
        parts = []
        if lang.indent:
            parts += ['"""', "'''"]
        parts += ["#"] if lang.hash else ["//", "/*"]
        parts += ['"', "'"] + (["`"] if lang.tick else [])
        _MASK_TOKENS[key] = re.compile("|".join(re.escape(p) for p in parts))
    return _MASK_TOKENS[key]


def code_mask(lines: list[str], lang: Lang) -> list[str]:
    """Every line with comments and the insides of strings turned into spaces, followed across lines (block comments,
    triple-quoted and template strings). Same lengths, so columns still match. An approximation: raw strings and
    nested comments are not understood."""
    tok = _mask_tokens(lang)
    out = []
    state = None                         # None, "/*", or the quote that closes a string running over lines
    for line in lines:
        buf = list(line)
        n = len(line)
        i = 0
        while i < n:
            if state == "/*":
                j = line.find("*/", i)
                end = n if j < 0 else j + 2
                buf[i:end] = " " * (end - i)
                i = end
                if j >= 0:
                    state = None
                continue
            if state is not None:
                j = i
                while True:
                    j = line.find(state, j)
                    if j < 0 or state != "`" or line[j - 1:j] != "\\":
                        break
                    j += 1
                end = n if j < 0 else j
                buf[i:end] = " " * (end - i)
                if j < 0:
                    break
                i = j + len(state)
                state = None
                continue
            m = tok.search(line, i)
            if not m:
                break
            t, s = m.group(), m.start()
            if t in ("//", "#"):
                buf[s:n] = " " * (n - s)
                break
            if t == "/*":
                state = "/*"
                buf[s:s + 2] = "  "
                i = s + 2
                continue
            if t in ('"""', "'''", "`"):
                state = t
                i = s + len(t)
                continue
            if t == "'" and not lang.sq:
                c = SQ_CHAR.match(line, s)
                if c:
                    buf[s + 1:c.end() - 1] = " " * (c.end() - s - 2)
                    i = c.end()
                else:
                    i = s + 1
                continue
            body = re.compile(r"(?:\\.|[^%s\\])*%s" % (t, t)).match(line, s + 1)
            end = body.end() if body else n
            buf[s + 1:end - 1 if body else n] = " " * ((end - 1 if body else n) - s - 1)
            i = end
        out.append("".join(buf))
    return out


TYPE_DEF = re.compile(r"^\s*(?:(?:export|default|declare|public|private|protected|internal|abstract|sealed|static|partial|final|open|"
                      r"data|inline|unsafe|pub(?:\s*\([^)]*\))?)\s+)*"
                      r"(class|struct|enum(?:\s+class)?|interface|trait|union|record|protocol|object|type)\s+"
                      r"(?:[A-Z0-9_]+_API\s+)?([A-Za-z_]\w*)")
CONTAINER = re.compile(r"^\s*(?:(?:pub|export|inline|unsafe|declare)\s+)*(?:namespace|module|mod|impl|extern\s+\"C\")\b")
PY_DEF = re.compile(r"^(?:async\s+)?(def|class)\s+([A-Za-z_]\w*)")
FUNC_DEFS = {
    ".go": re.compile(r"^func\s+(?:\(\s*\w*\s*\*?\s*(\w+)[^)]*\)\s*)?(\w+)\s*[\[(]"),
    ".rs": re.compile(r"^\s*(?:pub(?:\s*\([^)]*\))?\s+)?(?:const\s+)?(?:async\s+)?(?:unsafe\s+)?(?:extern\s+\"\w+\"\s+)?fn\s+()(\w+)"),
    ".kt": re.compile(r"^\s*(?:(?:private|internal|public|inline|suspend|override|open|operator|infix)\s+)*fun\s+(?:<[^>]*>\s*)?(?:(\w+)\.)?(\w+)\s*\("),
    "js": re.compile(r"^\s*(?:export\s+)?(?:default\s+)?(?:(?:async\s+)?function\s*\*?\s*()(\w+)|(?:(?:const|let|var)\s+|"
                     r"(?:module\.)?exports\.)()(\w+)\s*=\s*(?:async\s+)?(?:function\b|\([^)]*\)\s*(?::\s*[^=]+)?=>|\w+\s*=>))"),
}
GD_DEF = re.compile(r"^(?:static\s+)?(func|class_name|class|signal|enum)\s+([A-Za-z_]\w*)")


def definitions(path: str, lines: list[str], mask: list[str] | None = None) -> list[tuple]:
    """Top-level definitions of one file: (line, kind, name). Types and functions not nested in another type or
    function (namespaces, modules and impl blocks do not count as nesting). An approximation."""
    lang = Lang(path)
    out = []
    if lang.indent:
        pat = GD_DEF if lang.ext == ".gd" else PY_DEF
        for no, line in enumerate(lines, 1):
            m = pat.match(line)
            if m:
                out.append((no, "type" if m.group(1) in ("class", "class_name", "enum") else
                            "signal" if m.group(1) == "signal" else "function", m.group(2)))
        return out
    if not lang.brace:
        return out
    mask = mask if mask is not None else code_mask(lines, lang)
    func_pat = FUNC_DEFS.get("js" if lang.ext in (".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts") else
                             ".kt" if lang.ext == ".kts" else lang.ext)
    stack: list = []                     # one entry per open brace: True when it is a container (namespace, impl ...)
    pending_container = False
    top_lines = set()
    for no, (raw, code) in enumerate(zip(lines, mask), 1):
        top = all(stack)
        if top:
            top_lines.add(no)
        if top and code.strip():
            fm = func_pat.match(code) if func_pat else None
            if fm:
                groups = [g for g in fm.groups()]
                owner = next((g for g in groups[0::2] if g), "")
                name = next(g for g in groups[1::2] if g)
                out.append((no, "function", owner + "." + name if owner else name))
            m = TYPE_DEF.match(code)
            if m and not re.match(r"\s*;", code[m.end():]) and not code.rstrip().endswith(">"):
                kind = m.group(1).split()[0]
                out.append((no, "type", m.group(2)) if kind != "type" or lang.ext in (".go", ".ts", ".tsx", ".mts", ".cts")
                           else None)
        opens_container = bool(top and CONTAINER.match(code))
        if opens_container:
            pending_container = True
        elif code.strip() and "{" not in code:
            pending_container = False
        for ch in code:
            if ch == "{":
                stack.append(pending_container)
                pending_container = False
            elif ch == "}" and stack:
                stack.pop()
    out = [d for d in out if d]
    taken = {d[0] for d in out}
    try:                                 # JS and TS: `describe("x", () => {` looks like a function head; the patterns do it
        units = [] if func_pat is FUNC_DEFS["js"] else units_of(lines, lang)
    except Exception:
        units = []
    for u in units:
        if u["head"] in taken or u["head"] not in top_lines:
            continue
        name = unit_name(u["text"], {})
        if name and re.match(r"[\w:~.<>]+$", name):
            out.append((u["head"], "function", name))
    return sorted(set(out))
