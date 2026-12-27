"""What a plan or an answer claims, next to the files and to the tool calls that were really made.

  A. "nobody uses X", "X is removed"   -> who uses X, the assets too: a build does not notice an asset that loses its class
  D. "change file F"                   -> F was never opened in this conversation

Both rest on files and on the record of tool calls, not on how a model words things. The wording decides only which
names and files are looked at, so what cannot be told for sure is given as a fact to look at, never as an error.
"""
from __future__ import annotations

import fnmatch
import os
import re
import time
from pathlib import Path

from . import answercheck, config, deltypes, folder, gate, godotrefs, profiles, refs, repomap, unityrefs
from .gitio import run_git, tracked
from .msg import t
from .util import decode, native_path

# ------------------------------------------------------------------ the words of a claim
NEGATIVE = re.compile(                                # also used by `review check`
    r"(?:호출|참조|사용|구독|읽|불리|쓰이|쓰는|부르는|등록|연결|대입)[^.\n]{0,12}?(?:없|않|전무|0\s*건|0\s*곳|0건|0곳)|"
    r"(?:에서|에서는|에는)\s*(?:참조\s*)?0\s*(?:건|곳|회)(?!\s*(?:의\s*)?(?:실패|오류|경고|에러))|(?:소비자|소비처|사용처|호출자|호출부|참조처)[가는은이도]?\s*(?:전혀\s*)?(?:없|0\s*(?:건|곳|개))|"
    r"고아(?!원)|미사용|죽은\s*(?:코드|클래스|타입|함수|에셋|구현|시스템)|"
    r"\b(?:dead\s+(?:code|class(?:es)?|types?|functions?|assets?)|unused|unreferenced|orphan(?:ed)?)\b|never\s+(?:called|used|read|invoked|referenced)|no\s+(?:callers?|consumers?|references?|usages?|users?)\b|"
    r"(?:not|n't)\s+(?:ever\s+)?(?:called|used|read|invoked|referenced)\b|\b(?:0|zero)\s+(?:callers?|references?|usages?|uses|hits)\b|"
    r"(?:nothing|nobody|no\s+one|no\s+code)\s+(?:ever\s+)?(?:calls|uses|reads|invokes|references)\b|"
    r"(?:한\s*번도|아무도|어디에도|어디서도)[^.\n]{0,16}?(?:않|없)", re.I)
# "X does not use Y" is about X, not a claim that nobody uses Y
_ACTIVE = re.compile(r"(?:참조|사용|호출|구독|등록|연결|대입)(?:은|는|을|를|도)?\s*(?:하지|할|한\s*적)\s*(?:않|못|말|수|없)|읽지\s*(?:않|못|말)|쓰지\s*(?:않|못|말)|"
                     r"\b(?:does|do|did|should|must|can|will)(?:\s+not|n't)\s+(?:use|call|read|reference)\b", re.I)
# the part of NEGATIVE that says "nobody uses it"; "not registered", "not read" say something else
_USE = re.compile(r"호출|참조|사용|불리|쓰이|쓰는|부르는|소비|고아|죽은|0\s*(?:건|곳|회)|dead|unused|unreferenced|orphan|use[sd]?\b|usages?|call|invoke|references?|consumer|hits", re.I)
_NOBODY = re.compile(r"아무도|아무\s*(?:데|곳)|누구도|어디에도|어디서도|어디에서도|어느\s*곳|한\s*번도|\b(?:nobody|nothing|no\s+one)\b", re.I)
_REMOVE = re.compile(r"(?:삭제|제거)(?:$|[\s:.,()]|한다|합니다|할|하고|하며|하기|함|대상|후보)|지운다|지웁니다|지우고|지울|없앤다|없앱니다|없애고|걷어낸다|걷어냅니다|"
                     r"\b(?:delete[sd]?|deleting|remov(?:e[sd]?|al|ing)|drop(?:s|ped|ping)?|get\s+rid\s+of)\b", re.I)
_CHANGE = re.compile(r"수정|변경|추가|삭제|제거|교체|고친다|고칩|고치고|고칠|바꾼다|바꿉|바꾸고|바꿀|지운다|지웁|지우고|지울|옮긴다|옮깁|옮기고|옮길|"
                     r"이동(?!\s*(?:컴포넌트|속도|거리|방향|애니|모션|상태|입력|로직|처리|중|시|할\s*때|기능|시스템))|분리|통합|나눈다|나눕|"
                     r"합친다|합칩|줄인다|줄입|"
                     r"\b(?:modif(?:y|ies)|chang(?:e|es|ing)|edit(?:s|ing)?|updat(?:e|es|ing)|delet(?:e|es|ing)|remov(?:e|es|ing)|replac(?:e|es|ing)|"
                     r"renam(?:e|es|ing)|mov(?:e|es|ing)|split(?:s|ting)?|merg(?:e|es|ing)|add(?:s|ing)?|fix(?:es|ing)?|rewrit(?:e|es|ing)|extract(?:s|ing)?|refactor(?:s|ing)?)\b", re.I)
_BEFORE = re.compile(r"(?:수정|변경|추가|삭제|제거|교체|이동|분리|통합)\s*(?:전|후|시|이력|여부|없)(?![가-힣])|\b(?:before|after)\s+\w+ing\b", re.I)
_FROM = re.compile(r"[`'\")]*(?::\d[\d,:~-]*)?[`'\")]*\s?에서(?:만(?!\s*(?:수정|변경|추가|삭제|제거|뺀|빼))|[^,.\n]{0,28}?(?:호출|불리|불린|쓰이|쓰인|참조|사용|읽|확인|부착|include\s*(?:하|함|했|되|됨|된)|인클루드\s*(?:하|함|했)|선언|정의|생성|초기화|컴포넌트|멤버|상속|구현|적용))", re.I)
_SEP_LIST = re.compile(r"^[`'\")]*(?::\d[\d,:~-]*)?[`'\")]*(?:\s*,\s*|\s+(?:및|와|과)\s+)[`'\"(]*$")
_NOT = re.compile(r"않|안\s*됩|안\s*된|말고|말\s*것|금지|없이|유지|제외|그대로|남긴|남겨|아니다|아닙|아님|아니며|\bnot\b|n't\b|\bnever\b|\bwithout\b|\bkeep(?:s|ing)?\b|\bleave\b|\bexclud\w+|\bexcept\b|\buntouched\b", re.I)
# said of a removal: what is taken off the list, or only searched for
_KEPT = re.compile(r"빼고|뺀다|뺍니다|뺐|빠진|빠졌|(?:없|있)는지|(?:대상|후보|목록)\S*\s*(?:이름|검색|확인)|(?:삭제|제거)(?:보다|\s*전)")
# "trust the 0 hits of the removal candidates": it tells of the list, it removes nothing
_LISTED = re.compile(r"(?<=[가-힣]\s)(?<![은는도등을를]\s)(?:삭제|제거)\s?(?:대상|후보)(?=(?:의|을|를|이|가|은|는|에|에서|로|으로|마다|과|와)\s)|"
                     r"\b(?:the|for|each|every|any|all)\s(?:removal|deletion)\s(?:list|candidates?|targets?|set)\b(?!\s?[:(`'\"])", re.I)
# said of a name that stays, wherever in the text
_STAYS = re.compile(r"건드리지\s*(?:않|말)|유지(?!\s*(?:보수|비용|관리))|남긴|남겨|남는다|남깁|그대로\s*(?:둔|둡|두)|(?:삭제|제거)하지\s*(?:않|말)|(?:지우|없애)지\s*(?:않|말)|(?:삭제|제거)\s*대상이?\s*아니|"
                    r"\b(?:keep(?:s|ing)?|kept|untouched|stays?|leave\s[^,.\n]{0,60}\salone|(?:not|never|n't)\s(?:be\s)?(?:removed?|deleted?|touch(?:ed)?))\b", re.I)
# a part of the code around a type, not the type: "the `AHero` include", "3 references to `AHero`"
_PART = (r"(?:줄|행|라인|참조|호출|사용처|include|인클루드|포함문|의존성?|리다이렉트|리디렉션|항목|등록|바인딩|구독|캐스트|형변환|전방\s*선언|멤버|필드|변수|주석|로그|인자|매개변수|파라미터|조건문?|검사|체크|가드|분기|"
         r"(?:lines?|references?|calls?|uses?|usages?|includes?|imports?|dependenc(?:y|ies)|redirects?|entr(?:y|ies)|registrations?|bindings?|casts?|forward\s+declarations?|"
         r"members?|fields?|variables?|comments?|logs?|arguments?|param(?:eter)?s?|conditions?|checks?|guards?|branch(?:es)?)\b)")
_PART_LIST = re.compile(_PART + r"\s{0,2}(?:\d{1,4}\s?(?:개|곳|줄|건)\s{0,2})?\([^()\n]{0,600}\)", re.I)
_PART_AFTER = re.compile(r"(?:(?<=[^\w])|^)[`'\"(]{0,3}[A-Za-z_][\w:]{2,80}[`'\")\]]*\s{1,2}(?:\d{1,4}\s?(?:개|곳|줄|건)\S?\s{1,2})?(?=" + _PART + ")", re.I)
_PART_BEFORE = re.compile(_PART + r"\s{1,2}(?:to|of|for)\s{1,2}(?:the\s)?[`'\"]*[A-Za-z_][\w:]{2,80}[`'\"]*", re.I)
_QUOTED = re.compile(r"`([^`\n]*)`")                    # `A -> B`, `grep A Content`: code or a command, it names nothing to remove
_IF = re.compile(
    r"\w{0,12}(?:하면|되면|고치면|바꾸면|지우면|옮기면|없애면)|"
    r"(?:[\w/`'\"()·\s-]{0,40}?(?:사라진|삭제된|제거된|지운|없앤|없어진|바뀐|수정된)\s*(?:뒤|후)(?:에|에는|엔)?)|"
    r"\b(?:if|when|once|unless)\b[^,.]*|"
    r"\bafter\s+(?:removing|deleting|dropping)\s+[^,.]{0,60}",
    re.I,
)
_COMPARISON_PARENS = re.compile(
    r"(?:대응\s*(?:파일|클래스|구현|버전|컴포넌트|시스템)|대응물|예시?|예를\s*들어|비교|\b(?:counterparts?|equivalents?|e\.g\.|such\s+as|for\s+example)\b)[^(\n]{0,24}\([^()\n]{0,400}\)",
    re.I,
)
_SCOPE = re.compile(r"(?:에서|에는|내부|안에|안의|외부|바깥|밖)|\bC\+\+|C#|Source|소스|코드(?:\s*(?:참조|사용|호출|기준|내|안|쪽)|에|상|만)|\bcode\b|말고|외에|\b(?:in|inside|within|outside|besides|except|from)\b", re.I)
# the place of a use, not the thing that is not used: "FooB에서", "in FooB"
_PLACE_AFTER = re.compile(r"(?:\(\))?[`'\")\]]*\s?(?:에서|에는|에게|의|와|과|로|으로|처럼|보다|대신|쪽|안(?=에|의|\s)|내부|속(?=에|의|\s))(?![A-Za-z])")
_PLACE_BEFORE = re.compile(r"(?<!rid )(?<!references )(?<!reference )(?<!callers )(?<!calls )(?<!uses )(?<!users )(?<!consumers )(?<!usages )\b(?:in|inside|within|by|from|of|with|into|to|vs\.?|like|than)\s+[`'\"(]*$", re.I)

HEAD = re.compile(r"^\s*(?:#{1,6}\s|\[[^\]\n]{1,40}\]\s*\S|\*\*[^*\n]+\*\*\s*:?\s*$|(?:단계|step)\s*\d+\s*[-:.–—]\s*\S)", re.I)
BULLET = re.compile(r"^\s*(?:[-*•▪]|\d{1,2}[.)])\s+")
RULE = re.compile(r"^\s*(?:[=\-*_]{3,}|```.*|~~~.*)\s*$")
COLUMNS = re.compile(r"[^\s.!?。:]\s{2,40}(?=\S)")
SENTENCE = re.compile(r"(?<=[.!?。])\s+(?=\S)")
NAME = re.compile(r"(?<![\w.\\:$<>-])([A-Za-z_]\w*(?:::[A-Za-z_]\w*)?)(?![\w/\\]|\.[A-Za-z]|::|-\w)", re.A)
FILE = re.compile(r"(?<![\w./\\+@-])((?:[A-Za-z]:[\\/])?[\w./\\+@-]*[\w+-]\.(?:Build\.cs|Target\.cs|[A-Za-z]\w{0,9}))((?:\s?/\s?\.(?:h|hpp|cpp|cc|cs))*)(?![\w])", re.A)
SOURCE = (".c", ".cc", ".cpp", ".cxx", ".h", ".hh", ".hpp", ".hxx", ".inl", ".cs", ".py", ".pyw", ".gd", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".vue", ".svelte",
          ".java", ".kt", ".kts", ".go", ".rs", ".swift", ".m", ".mm", ".rb", ".php", ".lua", ".dart", ".scala", ".usf", ".ush", ".hlsl", ".glsl", ".shader",
          ".ps1", ".sh", ".ini", ".uproject", ".uplugin", ".toml", ".cmake", ".gradle", ".csproj", ".asmdef")
MAX_TEXT = 60_000
MAX_NAMES = 60
SHOWN = 4


# The things a heading can name when all it says is that they go: "삭제할 파일", "삭제 대상", "Files to delete"
_THINGS = r"(?:파일|소스|클래스|타입|구조체|컴포넌트|서브시스템|액터|위젯|모듈|폴더|에셋|플러그인)(?:들)?"
_THINGS_EN = r"(?:files?|class(?:es)?|types?|structs?|components?|modules?|folders?|director(?:y|ies)|assets?|sources?|items?|things?)"
_ONLY_REMOVAL = re.compile(
    r"^\W*(?:(?:S?\d+|[A-Z])[.)]\W*)?(?:"
    r"(?:최종|이번에|완전히|통째로|전부|모두|바로|즉시)?\s*(?:(?:삭제|제거)(?:할|하는|될|되는)?|지울|지우는|없앨|버릴)\s*(?:" + _THINGS + r"|대상|후보|목록|것|항목|및|와|과|\s){0,6}|"
    r"(?:\d+\s*개\s*)?" + _THINGS + r"(?:(?:\s*(?:및|와|과|·|,)\s*)" + _THINGS + r")?(?:을|를)?\s*(?:모두|전부|통째로|완전히)?\s*(?:삭제|제거)(?:한다|합니다|함)?|"
    r"(?:the\s+|these\s+|following\s+){0,2}(?:" + _THINGS_EN + r"|what)(?:\s+(?:and|or)\s+" + _THINGS_EN + r")?\s+(?:(?:that|which)\s+)?(?:to|(?:will|can|should|must)\s+be|(?:we|I)(?:\s+will)?)\s+(?:be\s+)?(?:delete|remove)d?|"
    r"(?:delete|remove)(?:\s+(?:the|these|this|all|both|following|whole|entire))*(?:\s+" + _THINGS_EN + r")?|(?:to\s+be\s+)(?:deleted|removed)|"
    r"(?:deletions?|removals?)(?:\s+(?:list|candidates?|targets?|set))?"
    r")\s*(?:\([^()\n]{0,60}\)\s*)?(?:은|는|이|가)?\s*(?:(?:다음|아래)(?:과|와)?\s*(?:같다|같습니다|같음)?|(?:are|is)?\s*(?:as\s+follows|the\s+following|listed\s+below|below))?\W*$", re.I)
_ENDS_OPEN = re.compile(r":[*_`\s]*$|(?:다음과|아래와)\s*같(?:다|습니다|음)[.:\s]*$|\b(?:as\s+follows|the\s+following|below)[.:\s]*$", re.I)
_BOLD = re.compile(r"^\s*(?:\*\*|__)[^*\n]{1,60}(?:\*\*|__)\s*:?\s*$")
_MARK = re.compile(r"^(\s*)([-*•▪]|\d{1,2}[.)])\s+(?=\S)")


def _title(line: str) -> str:
    """What a line says of the list below it when it is a title of that list and tells what happens to it: "삭제할 파일:",
    "- **삭제:**", "1. **Files to keep**". Any other line ("- 파일:", "- 플러그인:") leaves the heading above in force."""
    said = SENTENCE.split(BULLET.sub("", line).strip())[-1]
    if len(said) > 80 or not (_ENDS_OPEN.search(said) or _MARK.match(line) and (_BOLD.match(said) or _ONLY_REMOVAL.match(said))):
        return ""
    return said if _ONLY_REMOVAL.match(said) or _changes(said) or _NOT.search(said) or _EVIDENCE.search(said) else ""


def _rows(text: str) -> list:
    """[(paragraph, bullet or heading, its title, the heading of the section)]. A bullet that goes on over several lines is
    one piece, code blocks are left out. The title is the heading, or the closest line that is the title of a list."""
    out: list = []
    heading, block, fenced, table = "", [], False, False
    title, own, item, gap = "", None, None, False          # the title of the list we are in, its own mark, the mark of its items

    def flush():
        nonlocal table
        table = False
        if block:
            out.append((" ".join(block), title or heading, heading))
            block.clear()
    lines = re.sub(r"[ \t]{60,}", " " * 60, text[:MAX_TEXT].replace("\r\n", "\n")).split("\n")      # very long gaps make the patterns below slow
    marks = [_MARK.match(x) for x in lines]
    below, nearest = [None] * len(lines), None             # the mark on the next line that is not empty
    for i in range(len(lines) - 1, -1, -1):
        below[i] = nearest
        if lines[i].strip():
            nearest = marks[i]

    def place(m):
        return (len(m.group(1).expandtabs(4)), m.group(2)[-1] if m.group(2)[0].isdigit() else "-")
    for i, line in enumerate(lines):
        if re.match(r"\s*(?:```|~~~)", line):
            flush()
            fenced = not fenced
            continue
        if fenced:
            continue
        if not line.strip() or RULE.match(line):
            flush()
            gap = True
            continue
        at, was_gap, gap = place(marks[i]) if marks[i] else None, gap, False
        if title and at and item and (at[0] < item[0] or at[0] == item[0] and at[1] != item[1]) or title and not at and was_gap and not line[:1].isspace():
            flush()
            title = ""                                     # the list is over
        if HEAD.match(line):
            flush()
            title, heading = "", line.strip()
            out.append((heading, heading, heading))
            continue
        said = _title(line) if below[i] and (not at or place(below[i])[0] >= at[0]) else ""
        if said:
            flush()
            title, own, item = said, at, place(below[i])
            if item == own and at and _title(lines[next(k for k in range(i + 1, len(lines)) if lines[k].strip())]):
                item = None                                # titles in a row, nothing stands below this one
            out.append((title, title, heading))
        elif BULLET.match(line) or line.lstrip().startswith("|"):
            flush()
            block.append(BULLET.sub("", line).strip())
        else:
            row = bool(COLUMNS.search(line))
            if row and table:                          # the next row of a table laid out with spaces; what is indented below belongs to it
                flush()
            table = table or row
            block.append(line.strip())
    flush()
    return out


def blocks(text: str) -> list:
    """[(paragraph, bullet or heading, its title)]"""
    return [(block, title) for block, title, _ in _rows(text)]


def sentences(text: str) -> list:
    """[(sentence, its heading)]"""
    return [(s.strip(), heading) for block, heading in blocks(text)
            for s in ([block] if block == heading else SENTENCE.split(block)) if s.strip()]


def _subjects(sentence: str) -> list:
    """The names a sentence is about, without those that only say where."""
    out = []
    for m in NAME.finditer(sentence):
        word = m.group(1)
        quoted = sentence[m.start() - 1:m.start()] == "`" and word[:1].isupper()      # `Hero`: a word that is marked as a name
        if len(word) < 4 or not (quoted or re.search(r"[a-z0-9][A-Z]|_|::|^[UAFEIT][A-Z][a-z]", word)):
            continue
        if _PLACE_AFTER.match(sentence, m.end()) or _PLACE_BEFORE.search(sentence[max(0, m.start() - 16):m.start()]):
            continue
        out.append(word)
    return list(dict.fromkeys(out))


_CLAUSE = re.compile(r"(?<=[,;])\s*|(?<=고)\s+|(?<=한 뒤)\s+|(?<=한 후)\s+|(?<=다음)\s+|(?<=지만)\s+|(?<=므로)\s+|(?<=때문에)\s+|\s+(?:because|since)\s+|\s+(?:and|then|but)\s+(?=[a-z])|\s+[+→]\s+")
_LEAD = re.compile(r"^[^:,]{0,40}:\s")
_BARE = re.compile(r"[`'\"(\[*]*([\w./\\:-]+|및|와|과)[`'\")\]*]*(?:와|과|및|이랑|랑)?[.,;]*", re.A)
_TOPIC = re.compile(r"[`'\")\]*]*(?:은|는|도)(?=\s)|[`'\")\]*]*\s+(?:is|are|has|was)\b")


_AMONG = re.compile(r"(?:(?<=\s)|(?<=\)))중(?:에는|에서|에|엔)?\s")
_OBJECT = re.compile(r"[A-Za-z_]\w{2,80}[`'\"\])]{0,3}\s?(?:을|를)\s")
_PLACED = re.compile(r"^(?:[^:,]{0,20}:\s+)?(?:\S{1,60}(?:에서|에서는|에는)\s+)?")
# what is still to be found out: "if there are 0 uses", "see that nothing calls it"
_OPEN = re.compile(r"(?:0\s*(?:건|곳|개|회)|없)(?:인지|는지|이면|으면|다면|일\s*때|을\s*때)|(?:0\s*(?:건|곳|개|회)\s*임|없음)을\s*(?:다시\s*)?확인(?!\s*(?:했|하였|함|됨|됐|된|되었))")


# "A, B, C (the latter two are unused)"
_SOME = re.compile(r"(?:(?P<last>후자|뒤의?|마지막|끝의?|\b(?:the\s+)?(?:last|latter))|(?P<first>전자|앞의?|처음|\b(?:the\s+)?(?:first|former)))\s*(?P<n>\d{1,2}|두|세|네|two|three|four)?(?:\s*(?:개|곳))?(?=\W|은|는|이|만|$)", re.I)
_COUNT = {"두": 2, "세": 3, "네": 4, "two": 2, "three": 3, "four": 4}


def _those(part: str, names: list) -> list:
    m = _SOME.search(part) if len(names) > 1 else None
    if not m:
        return names
    n = m.group("n") or "1"
    n = int(n) if n.isdigit() else _COUNT[n.lower()]
    return names[-n:] if m.group("last") else names[:n]


def _without_place(sentence: str) -> str:
    """"Of the listeners (A, B) none calls X" is about X; A and B only say where that was looked for."""
    for m in list(_AMONG.finditer(sentence))[:5]:
        if _OBJECT.search(sentence, m.end()):
            return sentence[m.end():]
    return sentence


def _only_names(clause: str) -> bool:
    got = [_BARE.fullmatch(w) for w in clause.split()]
    return all(m and (m.group(1) in ("and", "or", "및", "와", "과") or re.search(r"[A-Z_]", m.group(1))) for m in got)


def _targets(sentence: str, says) -> list:
    """The names of a sentence that says(clause) is true of: "split A, remove B, C" removes B and C and not A."""
    lead = _LEAD.match(sentence)
    if lead and not _subjects(lead.group(0)) and says(lead.group(0)):
        return _subjects(sentence[lead.end():])       # "To be removed: A, B (C, D)"
    out, waiting, topic, open_ = [], [], [], False
    for part in _CLAUSE.split(sentence):
        if not part.strip():
            continue
        names = _subjects(part)
        if says(part):
            out += _those(part, waiting + names) or ([] if names else topic)
            first = min((part.find(n) for n in names), default=len(part))
            open_ = says(part[:first])                 # the verb came first, so names that follow belong to it
            waiting = []
        elif names and _only_names(part if out or waiting else _PLACED.sub("", part)):
            out, waiting = (out + names, waiting) if open_ else (out, waiting + names)
        else:
            waiting, open_ = [], False
        for n in names:
            if _TOPIC.match(part, part.find(n) + len(n)):
                topic = [n]
    return list(dict.fromkeys(out))


def _removes(clause: str) -> bool:
    return bool(_REMOVE.search(_IF.sub(" ", clause))) and not _NOT.search(clause) and not _KEPT.search(clause)


_NO_NEED = re.compile(r"필요(?:하지|가|는|치)?\s*(?:않|없)|\bnot\s+(?:needed|necessary|required)\b|\bwithout\s+(?:any\s+)?(?:users?|callers?|references?)\b", re.I)


def _spared(said: str) -> bool:
    """An item of a list of removals says of itself that it stays; "not used" and "not needed" are reasons to go."""
    return bool(_NOT.search(_NO_NEED.sub(" ", _ACTIVE.sub(" ", NEGATIVE.sub(" ", said)))) or _KEPT.search(said))


def _without_parts(sentence: str) -> str:
    """The sentence without the names that only tell which line, call or redirect goes away."""
    def code(m):
        return m.group(0) if not re.search(r"\s", m.group(1)) or _only_names(re.sub(r"\b(?:class|struct|enum|interface)\s", "", m.group(1))) else " "
    out = _PART_LIST.sub(" ", _QUOTED.sub(code, _LISTED.sub(" ", sentence)))
    return _PART_AFTER.sub(" ", _PART_BEFORE.sub(" ", out))


# What stands between a name and "remove" when the name itself goes: other names, what kind of thing it is, how many, how.
# Any other word there is what really goes: "`AHero` 관련 헤더 및 변수 제거", "`AHero` 클래스 내의 UI 의존성 제거".
_KIND = r"(?:클래스|타입|구조체|컴포넌트|서브시스템|시스템|액터|위젯|함수|메서드|파일|헤더|소스|모듈|폴더|플러그인|에셋|코드|구현|사본|복사본|중복본?|구버전|계열)"
_HOW = (r"(?:등|외|및|또는|그리고|각각|각|둘|셋|다|모두|전부|전체|나머지|완전히|통째로|함께|같이|먼저|우선|바로|즉시|아예|한꺼번에|한번에|일괄|단계적으로|안전하게|추가로|실제로|최종|이제|나중에|마지막에|직접|물리적으로|"
        r"미사용|죽은|고아|불필요한|중복된|기존|기준|\d+\s?(?:개|종|곳|건)?|[두세네]\s?개?)")
_DIRECT = re.compile(r"(?:(?:" + _KIND + "|" + _HOW + r")?(?:을|를|은|는|이|가|도|만|와|과|까지|들|들을|들은|들도)?)")
_BREAK = re.compile(r"[|→:;—–=]|\s-\s|(?:없어|않아|아니라|이라|라서|므로|때문에|으니|니까?|어서|아서|해서|하여|[가-힣]고|뒤|후|지만|[가-힣]면)(?=[,\s])")
_INDIRECT = re.compile(r"\b(?:in|on|of|to|from|for|with|that|which|where|inside|within|using|uses|by|via|between|into|about|related|around)\b|" + _PART, re.I)
_AROUND = re.compile(r"[`'\")\]*]*\s?(?:" + _KIND + r"\s?)?(?:관련|내(?=의|에|부|\s)|안(?=의|에|\s)|전용|용\s|기반|의\s|에\s?(?:대한|의존|연결|걸린|딸린)|[을를]\s?(?:쓰는|사용하는|참조하는|호출하는|부르는|가리키는|포함하는|다루는))")


def _goes(sentence: str, name: str) -> bool:
    """The name is what a removal takes away, not only a word of its description."""
    at = [m.end() for m in re.finditer(r"(?<![\w:])" + re.escape(name) + r"(?!\w)", sentence)][:6]
    for end in at:
        verb = _REMOVE.search(sentence, end, end + 400)
        gap = sentence[end:verb.start()] if verb else ""
        if verb and re.search("[가-힣]", verb.group(0)):
            gap = _BREAK.split(re.sub(r"\([^()]{0,300}\)", " ", gap))[-1]
            words = [w for w in re.split(r"[\s,·/+&`'\"()\[\]*]+", gap) if w and not re.match(r"[A-Za-z_]", w)]
            if all(_DIRECT.fullmatch(w) for w in words):
                return True
        elif verb and not _INDIRECT.search(re.sub(r"\bto(?:\s+be)?\s*$", " ", gap)):      # "the files to delete"
            return True
        elif not verb:                                 # the verb came first: "to be removed: A, B", "remove A"
            first = [m for m in _REMOVE.finditer(sentence, max(0, end - 400), end)][-1:]
            before = sentence[first[0].end():end - len(name)] if first else ""
            if not _AROUND.match(sentence, end) and not (first and first[0].group(0).isascii() and re.search(
                    r"\b(?<!rid )(?:in|on|of|to|from|for|with|that|which|where|inside|within|by|via|between|into|about|around|us(?:es?|ing)|call(?:s|ing)?|read(?:s|ing)?|referenc(?:es?|ing))\b", before, re.I)):
                return True
    return not at


def unused_claim(sentence: str) -> bool:
    sentence = _OPEN.sub(" ", sentence)
    return any(_USE.search(m.group(0)) for m in NEGATIVE.finditer(sentence if _NOBODY.search(sentence) else _ACTIVE.sub(" ", sentence)))


_UNTOUCHED_SECTION = re.compile(
    r"^(?:#{1,6}\s*6\b.*(?:건드리지\s*않|not\s*touched)|"
    r"(?:#{1,6}\s*|\*\*|\[)?(?:[^\n]{0,40})(?:건드리지\s*않|반드시\s*유지|유지\s*(?:할\s*파일|대상|목록|범위|클래스|헤더|코드)|남길\s*(?:파일|코드|것)|보류(?:\s*[:\-–—(]|$|\s)|"
    r"\b(?:not\s*touched|files?\s+to\s+keep|must\s+keep|to\s+keep|keep\s+list|kept\s+files?|deferred|postponed|out\s+of\s+scope)\b))",
    re.I,
)
_UNTOUCHED_ROOT_LINE = re.compile(
    r"(?:건드릴\s*파일이?\s*없|건드리지\s*않|수정하지\s*않|변경하지\s*않|\b(?:not\s+touched|untouched|no\s+files?\s+(?:to\s+)?(?:change|touch|modify))\b)",
    re.I,
)
_ROOT_DIR = re.compile(r"(?<![\w./\\-])([A-Za-z_][\w-]*/[A-Za-z_][\w/-]*)(?![\w./\\-])")


def _untouched_roots(text: str) -> set[str]:
    """Top folders the text explicitly declares out-of-scope (e.g. `게임(Source/JRPG)은 이 계획에서 건드릴 파일이 없습니다`)."""
    roots: set[str] = set()
    for block, title, section in _rows(text):
        for s in ([block] if block == title else SENTENCE.split(block)):
            if _UNTOUCHED_SECTION.match(section) or _UNTOUCHED_ROOT_LINE.search(s):
                for m in _ROOT_DIR.finditer(s):
                    cand = m.group(1).strip("/").lower()
                    if "." not in cand.rsplit("/", 1)[-1]:
                        roots.add(cand)
    return roots
_DEFERRED_LINE = re.compile(
    r"(?:이번\s*(?:계획|작업|단계)[^\n.]{0,35}(?:하지\s*않|제외|보류)|"
    r"(?:단계|step)\s*\d+\s*(?:로|으로)\s*보류|"
    r"\b(?:deferred|postponed)\s+to\s+(?:a\s+)?(?:later|step|phase)\b|"
    r"\bnot\s+(?:part\s+of|included\s+in)\s+this\s+plan\b)",
    re.I,
)
_INLINE_DEL = re.compile(r"[`'\"*]*\s*\((?:[^()\n]{0,20}(?:삭제|제거|delete|remove)[^()\n]{0,20})\)", re.I)
_INLINE_KEEP = re.compile(r"[`'\"*]*\s*\((?:[^()\n]{0,20}(?:유지|보존|제외|그대로|keep|kept|unchanged|stay)[^()\n]{0,20})\)", re.I)
_INLINE_EDIT = re.compile(r"[`'\"*]*\s*\((?:[^()\n]{0,20}(?:수정|편집|변경|edit|modify|update)[^()\n]{0,20})\)", re.I)


def claimed(text: str) -> dict:
    """{name: {"unused": the claim names no limits, "scoped": it does, "remove": it is to go}}"""
    out: dict = {}
    raw_rows = _rows(text)
    rows = [(s.strip(), title, section) for block, title, section in raw_rows
            for s in ([block] if block == title else SENTENCE.split(block)) if s.strip()]
    stays = {n for s, _, _ in rows if _STAYS.search(s) for n in _targets(s, lambda c: bool(_STAYS.search(c)))}
    # Structured dev-plan Section 6 ("건드리지 않는 것" / "Not touched") takes priority over prose regexes
    stays |= {n for s, _, section in rows if _UNTOUCHED_SECTION.match(section) for n in _subjects(s)}
    for s, heading, section in rows:
        if _UNTOUCHED_SECTION.match(section) or _DEFERRED_LINE.search(s):
            continue
        clean_s = _COMPARISON_PARENS.sub(" ", s)
        no_pre = _IF.sub(" ", clean_s)
        unused = _targets(_without_place(no_pre), unused_claim) if unused_claim(no_pre) else []
        rest = _without_parts(clean_s) if _REMOVE.search(clean_s) else ""
        remove = [n for n in _targets(rest, _removes)[:4 * MAX_NAMES] if _goes(rest, n)] if rest else []
        if heading != s and len(heading) <= 80 and not _subjects(heading) and not _NOT.search(heading) and not _spared(s):      # "## Classes to remove" over "- `AHero`: ..."
            first = _subjects(_without_parts(clean_s))[:1]
            if first and clean_s.lstrip("`'\"*([").startswith(first[0]):
                remove = remove or (first if _removes(heading) or _ONLY_REMOVAL.match(heading) else [])
                unused = unused or (first if unused_claim(heading) else [])
        for name in dict.fromkeys(unused + remove):
            row = out.setdefault(name, {"unused": False, "scoped": False, "remove": False})
            row["remove"] |= name in remove
            if name in unused:                         # in a list it is not sure whom "the latter two" means
                row["scoped" if _SCOPE.search(clean_s) or len(unused) > 2 or _without_place(no_pre) != no_pre else "unused"] = True
    return {n: v for n, v in out.items() if n not in stays or v["unused"]}


def _files(text: str) -> list:
    """The file mentions of a text, in order; `Lamp.h/.cpp` is two.
    A comma-separated consumer list ending with `에서 ...` (e.g. `A.cpp:40, B.cpp:8에서 호출`) is excluded in O(n)."""
    matches = list(FILE.finditer(text))
    skip: set[int] = set()
    i = len(matches) - 1
    while i >= 0:
        if _FROM.match(text, matches[i].end()):
            skip.add(i)
            j = i - 1
            while j >= 0 and _SEP_LIST.match(text[matches[j].end():matches[j + 1].start()]):
                skip.add(j)
                j -= 1
            i = j
        else:
            i -= 1
    out: list = []
    for idx, m in enumerate(matches):
        if idx in skip:
            continue                                   # "called in A.cpp:290": where something is, not what changes
        path = m.group(1).replace("\\", "/")
        out.append(path)
        out += [os.path.splitext(path)[0] + e for e in re.findall(r"\.\w+", m.group(2) or "")]
    return out


def _changes(sentence: str) -> bool:
    return bool(_CHANGE.search(_BEFORE.sub(" ", _IF.sub(" ", sentence)))) and not _NOT.search(sentence)


_LABEL = re.compile(r"^[*_`\s]{0,4}([^\W\d][\w ]{0,24}?)[*_`\s]{0,4}:[*_\s]{0,4}")
_EVIDENCE = re.compile(r"근거|참고|관련|읽|확인|조사|출처|비교|유지|제외|evidence|source|see|related|reference|read|check|keep|unchanged", re.I)
_NONE = re.compile(r"^\W*(?:없음|없다|해당\s*없음|none|nothing|no\s+changes?|n/a)\b", re.I)
_GLUE = re.compile(r"[`'\"*,;·|()\s]|및|(?<!\w)(?:와|과|and)(?!\w)|새\s*파일|new\s+file", re.I)
_WHOLE = re.compile(r"파일|클래스|타입|모듈|폴더|통째|전체|전부|\bgit\s+rm\b|\b(?:files?|class(?:es)?|types?|modules?|folders?|whole|entire|both|all)\b", re.I)


_ITEM = re.compile(r"^[\s`'\"*(\[]*(?=[\w./\\+@~-]*\.[A-Za-z])")       # an item that begins with a file


def _takes_away(said: str, files: list) -> bool:
    """The words say that the listed files or classes go, not a part of what is in them."""
    if re.search(_PART, said, re.I) or re.search(r"(?:삭제|제거)(?:할|하는|될)\s*[가-힣]{1,8}(?:을|를)\s", said):      # "삭제할 파일을 찾는 방법"
        return False
    if len(said) <= 80 and _ONLY_REMOVAL.match(said):
        return True
    if re.match(r"^\W*헤더(?:\s*파일)?(?:을|를)?\s*(?:모두|전부)?\s*(?:삭제|제거)(?:한다|합니다)?\W*$|^\W*(?:delete|remove)\s+(?:the\s+|both\s+|all\s+)?headers\W*$", said, re.I):
        return all(f.lower().endswith((".h", ".hpp", ".hh", ".hxx")) for f in files)      # in a .cpp it is an include that goes
    return _removes(said) and any(_goes(said, w) for w in dict.fromkeys(_WHOLE.findall(said)))


def file_lists(text: str) -> list:
    """[(files, they change, they go away)] for the lines that only list files. What happens to them stands in the
    label of the line ("- 삭제: a.h"), in the title above, or in the line after them: "- Files: a.h, a.cpp" / "- Change:
    delete both". Under a title that lets files go, an item can also begin with its file and say why."""
    rows, out, only = _rows(text), [], []
    for block, title, section in rows:
        if block == title:
            only.append([] if title != section else None)
            continue
        label = _LABEL.match(block)
        rest = block[label.end():] if label else block
        files = _files(rest) if not (label and _EVIDENCE.search(label.group(1))) else []
        empty = bool(label) and not rest.strip()        # "- Files:" with the files in bullets of their own below
        only.append(files if files and not _GLUE.sub("", FILE.sub("", rest)) else None if not empty else [])
    after, follows = None, []
    for i in range(len(rows) - 1, -1, -1):              # for each line the next one that is more than a list
        follows.append(after)
        after = i if only[i] is None else after
    for (block, title, section), files, after in zip(rows, only, reversed(follows)):
        if _UNTOUCHED_SECTION.match(section) or _DEFERRED_LINE.search(block):
            continue
        # Structured step file lines with explicit inline (삭제)/(유지)/(수정) markers take priority
        label = _LABEL.match(block)
        if label and re.fullmatch(r"파일|files?", label.group(1).strip(), re.I):
            rest_line = block[label.end():]
            del_m, edit_m, keep_m = [], [], []
            for m in FILE.finditer(rest_line):
                items = _files(m.group(0))
                if _INLINE_KEEP.match(rest_line, m.end()):
                    keep_m.extend(items)
                elif _INLINE_EDIT.match(rest_line, m.end()):
                    edit_m.extend(items)
                elif _INLINE_DEL.match(rest_line, m.end()):
                    del_m.extend(items)
            if del_m or edit_m or keep_m:
                if del_m:
                    out.append((del_m, True, True))
                if edit_m:
                    out.append((edit_m, True, False))
                continue
        if files is None and block != title and title and _ITEM.match(block) and _takes_away(title, _files(block)[:1]):
            m = FILE.search(block)
            rest = block[m.end():] if m else ""
            if m and (
                re.match(r"[`'\"*)\]]*\s*(?:[:(—–→]|-\s|$)", rest)
                or (re.match(r"[`'\"*)\]]*(?:은|는|이|가|을|를|도)\s", rest) and _removes(rest))
            ) and not _spared(rest) and not (_CHANGE.search(rest) and not _removes(rest)) and not (_REMOVE.search(rest) and re.search(_PART, rest, re.I)):
                out.append((_files(block[:m.end()]), True, True))
            continue
        if not files:
            continue
        said = label.group(1) if label else ""
        does = ""
        if after is not None and rows[after][2] == section and rows[after][0] != section:
            does = SENTENCE.split(_LABEL.sub("", rows[after][0]))[0]
        if said and (_changes(said) or _NOT.search(said)):
            acts = [said] if _changes(said) else []
        elif title != section:                             # the closest title counts, not a line about something else below
            acts = [title] if _changes(title) or _ONLY_REMOVAL.match(title) else []
        elif _NONE.match(does) or _EVIDENCE.search(section) and not _changes(section):
            continue
        else:
            acts = [x for x in (does[:400], section[:400]) if x and (_changes(x) or len(x) <= 80 and _ONLY_REMOVAL.match(x))]
        out.append((files, bool(acts), bool(acts) and _takes_away(acts[0], files)))
    return out


def to_change(text: str) -> list:
    """The files that a text announces to change or to remove, in order."""
    raw_rows = _rows(text)
    untouched = {f for block, _, section in raw_rows if _UNTOUCHED_SECTION.match(section) for f in _files(block)}
    untouched_roots = _untouched_roots(text)
    out = [f for block, title, section in raw_rows if not _UNTOUCHED_SECTION.match(section)
           for s in ([block] if block == title else SENTENCE.split(block))
           if s.strip() and not _DEFERRED_LINE.search(s) and not _STAYS.search(s) and _changes(s) for f in _files(s)]
    out += [f for files, changes, _ in file_lists(text) if changes for f in files]
    return [p for p in dict.fromkeys(out) if p.lower().endswith(SOURCE) and p not in untouched
            and not any(p.lower().startswith(r + "/") for r in untouched_roots)]


def to_remove(repo: Path, text: str, by: dict) -> list:
    """The files of this repository that a text announces to remove, from its lists of files
    and direct prose removal sentences (including Korean particles attached to file extensions)."""
    out = []
    for files, _, gone in file_lists(text):
        for given in files if gone else []:
            hits = answercheck._hits(repo, by, given)
            out += hits if len(hits) == 1 else []
    raw_rows = _rows(text)
    untouched = {f for block, _, section in raw_rows if _UNTOUCHED_SECTION.match(section) for f in _files(block)}
    untouched_roots = _untouched_roots(text)
    for block, title, section in raw_rows:
        if _UNTOUCHED_SECTION.match(section):
            continue
        for s in ([block] if block == title else SENTENCE.split(block)):
            if not s.strip() or _DEFERRED_LINE.search(s) or _STAYS.search(s):
                continue
            if not _removes(s) or re.search(_PART, s, re.I):
                continue
            for given in _files(s):
                if given in untouched or any(given.lower().startswith(r + "/") for r in untouched_roots):
                    continue
                if not _goes(s, given):
                    continue
                hits = answercheck._hits(repo, by, given)
                out += hits if len(hits) == 1 else []
    return list(dict.fromkeys(out))


# ------------------------------------------------------------------ D. which files were opened
_READERS = {"cat", "head", "tail", "sed", "less", "more", "bat", "batcat", "nl", "tac", "type", "gc", "get-content", "awk", "gawk", "view", "vim", "nano", "code", "diff", "cut"}
_GREPS = {"grep", "egrep", "fgrep", "rg", "ag", "findstr", "select-string", "sls"}
_LITERAL = re.compile(r"(?<![\w./\\+@:~-])[\w./\\+@:~-]*[\w+-]\.[A-Za-z]\w{0,9}", re.A)
_READS_CODE = re.compile(r"open\s*\(|read_text|read_bytes|readFile|read_file|Get-Content|\bgc\b|ReadAll", re.I)
_SHELL_NAME = re.compile(r"[\w./\\:~-]*\$(?:\(|\{?[A-Za-z_@*])[^\s]*$|[^\s]*\$\(")          # cat "$f", "$dir/x", $(ls ...); not awk '{print $1}'
_OWN = {"repo_map", "code_impact", "symbol_refs", "shared_state", "plan_check", "dev_status", "ue_log_tail"}
CONTEXT = 5                                            # grep with this many lines around a hit shows the code itself


class Opened:
    """The files a conversation has looked into, from its tool calls."""

    def __init__(self):
        self.files: set = set()                        # normal absolute paths
        self.tails: set = set()                        # paths whose folder is not sure, lower case
        self.globs: list = []
        self.unsure = False                            # something read files that cannot be told from the call
        self.engine_checked = False                    # whether an installed engine source file or symbol lookup was consulted

    def _add(self, word: str, here: str, sure: bool = True) -> None:
        path = native_path(word.strip().strip("\"'"))
        low_p = path.replace("\\", "/").lower()
        if ("engine/source/" in low_p or "engine/plugins/" in low_p
                or "library/packagecache/" in low_p or "unity/hub/editor/" in low_p):
            self.engine_checked = True
        if "$" in path:                                # $ROOT/Source/x.cpp: the part after the variable
            path, sure = re.sub(r"^.*\$[^/\\]*[/\\]?", "", path), False
        if not path or path.startswith("-") or len(self.files) + len(self.tails) > 5000:
            return
        if re.search(r"[*?\[]", path):
            if len(self.globs) < 200:
                self.globs.append((path if os.path.isabs(path) or not sure else os.path.join(here, path)).replace("\\", "/").lower())
        elif os.path.isabs(path) or sure:
            self.files.add(os.path.normcase(os.path.normpath(os.path.join(here, path))))
        else:
            self.tails.add(re.sub(r"^(?:\.\.?/)+", "", path.replace("\\", "/")).lower())

    def has(self, repo, rel: str) -> bool:
        full = os.path.normcase(os.path.normpath(os.path.join(str(repo), rel)))
        slash = full.replace("\\", "/").lower()
        return full in self.files or any(slash.endswith("/" + x) for x in self.tails) or any(
            fnmatch.fnmatchcase(slash, g if "/" in g and (g[0] == "/" or g[1:2] == ":") else "*/" + g) for g in self.globs)

    def call(self, tool: str, args, here: str) -> None:
        """One tool call. here: the folder it runs in."""
        if tool == "tool_call" and isinstance(args, dict):
            for one in args.get("calls") if isinstance(args.get("calls"), list) else [args]:
                if isinstance(one, dict) and one.get("name") != "tool_call":
                    self.call(str(one.get("name") or ""), one.get("arguments"), here)
            return
        if not isinstance(args, dict) or tool in _OWN:
            return
        if "unreal_symbol_lookup" in tool or "unreal_rag_search" in tool or tool == "unity_api_lookup":
            self.engine_checked = True
            return
        if tool == "terminal":
            base = args.get("workdir")
            self._command(str(args.get("command") or ""), os.path.join(here, native_path(base)) if isinstance(base, str) and base.strip() else here)
        elif tool == "execute_code":
            self._literal(str(args.get("code") or ""), here)
        elif "delegate" in tool or "subagent" in tool:
            self.unsure = True                         # what a helper read is not in this record
        elif not re.search(r"search|find|list|glob|grep|index", tool):
            for key in ("path", "file_path", "target_file", "file"):
                if isinstance(args.get(key), str) and args[key].strip():
                    self._add(args[key], here)

    def pasted(self, text: str, here: str) -> None:
        self._literal(text, here)

    def _literal(self, text: str, here: str) -> bool:
        """A script or a loop: every file it names counts as opened. -> it names some"""
        found = [w for w in _LITERAL.findall(text[:20000]) if w.lower().endswith(SOURCE)]
        for w in found:
            self._add(w, here, sure=False)
        return bool(found)

    def _command(self, command: str, here: str) -> None:
        steps = gate.Steps(command[:20000], here)
        if not steps.ok:
            if _READS_CODE.search(command) or re.search(r"\b(?:cat|sed|head|tail)\b", command):
                self._literal(command, here)
            return
        if "<<" in command or re.search(r"\s-c\s|\s-e\s", command):
            if _READS_CODE.search(command):
                self._literal(command, here)
        for folder_, lost, seg in steps.rows:
            words = [gate._plain(w) for w in seg]
            if words[:1] == [">"]:
                continue
            while words and words[0] in ("do", "then", "else", "!", "{", "sudo", "time", "winpty"):
                words = words[1:]
            if not words:
                continue
            name = re.split(r"[\\/]", words[0])[-1].lower()
            name = name[:-4] if name.endswith(".exe") else name
            if name == "xargs" or name == "find":
                if any(re.split(r"[\\/]", w)[-1].lower() in _READERS for w in words[1:]):
                    self.unsure = True                 # the list of files comes from another command
                continue
            if name == "git" and len(words) > 1:
                for w in words[1:]:
                    self._add(w.split(":", 1)[1] if re.match(r"[\w./~^@-]+:[\w.]", w) and not re.match(r"[A-Za-z]:[\\/]", w) else w, folder_, False) \
                        if re.search(r"\.[A-Za-z]\w*$", w) and any(x in words for x in ("show", "diff", "blame", "log")) else None
                continue
            grep = name in _GREPS
            if grep:
                m = re.search(r"(?:^|\s)-(?:[A-Za-z]*[ABC]|-(?:after|before)?-?context)[ =]?(\d+)", " ".join(words))
                if not m or int(m.group(1)) < CONTEXT:
                    continue
            elif name not in _READERS:
                continue
            files = [w for w in words[1:] if not w.startswith("-") and re.search(r"[\w*]\.[A-Za-z*]\w*$|\*$", w)]
            for w in files:
                self._add(w, folder_, not lost)
            shell = [w for w in words[1:] if "$" in w and _SHELL_NAME.match(w) and (not re.search(r"\.[A-Za-z]\w*$", w) or w.lower().endswith(SOURCE) and "/" not in w)]
            if shell:                                  # cat "$f": the names stand in the loop, or only the shell knows them
                loops = re.findall(r"[\w./\\+@:~-]*\*[\w./\\+@:*~{},-]*", command)
                for g in loops:
                    self._add(re.sub(r"\{[^}]*\}", "*", g), folder_, not lost)
                if not self._literal(command, folder_) and not loops:
                    self.unsure = True

    def replay(self, messages, here: str) -> None:
        """The calls of a conversation that went on before this process knew it."""
        for m in messages or []:
            if not isinstance(m, dict):
                continue
            text = m.get("content")
            if isinstance(text, str) and ("CONTEXT COMPACTION" in text[:400] or "Conversation Summary" in text[:400]):
                self.unsure = True                     # calls before the summary are gone
            for c in m.get("tool_calls") or []:
                f = c.get("function") if isinstance(c, dict) and isinstance(c.get("function"), dict) else c if isinstance(c, dict) else {}
                args = f.get("arguments")
                if isinstance(args, str):
                    try:
                        import json
                        args = json.loads(args)
                    except ValueError:
                        continue
                self.call(str(f.get("name") or ""), args, here)


def unopened(repo: Path, mentions: list, opened: Opened, by: dict) -> list:
    """The files among these mentions that exist here and that nothing in the conversation opened."""
    if opened.unsure:
        return []
    out = []
    for given in mentions:
        files = answercheck._hits(repo, by, given)
        if len(files) != 1 or opened.has(repo, files[0]):
            continue                                   # a new file, or a name several files have
        try:
            if (Path(repo) / files[0]).stat().st_size > 200:      # a module file of two lines says nothing
                out.append(files[0])
        except OSError:
            continue
    return list(dict.fromkeys(out))


def biggest(repo: Path, files: list, n: int = 10) -> list:
    """The largest source files, without generated and third-party ones."""
    rows, bought = [], []
    for f in files:
        if f.lower().endswith(".uplugin"):             # a plugin from the marketplace is not the project's code
            try:
                if re.search(r'"MarketplaceURL"\s*:\s*"[^"]+"', (Path(repo) / f).read_text(encoding="utf-8", errors="replace")[:20000]):
                    bought.append(f.rsplit("/", 1)[0] + "/")
            except OSError:
                pass
    for f in files:
        if f.startswith(tuple(bought)):
            continue
        if repomap.language(f) and not repomap._skipped(f) and not f.lower().endswith((".ini", ".json", ".md")):
            try:
                rows.append(((Path(repo) / f).stat().st_size, f))
            except OSError:
                pass
    return [f for _, f in sorted(rows, reverse=True)[:n]] if len(rows) >= 3 * n else []


def _is_plain(repo: Path) -> bool:
    return folder.is_plain(repo) or not (Path(repo) / ".git").exists()


def _repo_files(repo: Path) -> list[str]:
    return folder.files(repo) if _is_plain(repo) else tracked(repo)


def _header_hits(repo: Path, spelled: dict, listed: list[str]) -> list[str]:
    if not _is_plain(repo):
        args = [x for w in spelled for x in ("-e", w)]
        cp = run_git(repo, "grep", "-l", "-w", "-F", "-I", "--untracked", *args, "--", "*.h", "*.hpp")
        return cp.stdout.decode("utf-8", "replace").splitlines()
    pat = re.compile(r"\b(?:" + "|".join(re.escape(w) for w in spelled) + r")\b")
    out = []
    for rel in listed:
        if not rel.lower().endswith((".h", ".hpp")):
            continue
        try:
            text = decode((Path(repo) / rel).read_bytes())
        except OSError:
            continue
        if pat.search(text):
            out.append(rel)
    return out


# ------------------------------------------------------------------ A. who uses what is called unused
def project_types(repo: Path, names: list, untouched_roots: set[str] | None = None) -> dict:
    """{name as written: (C++ name, name in assets, module, header)} for the names that are engine types of this project."""
    words = {n: n for n in names if re.fullmatch(r"[A-Za-z_]\w*", n)}      # "AHero::Jump is unused" says nothing about AHero
    spelled: dict = {}
    for w, given in words.items():
        spelled.setdefault(w, (given, True))                               # exact spelling written by the model
        for pfx in ("U", "A", "F", "E"):
            spelled.setdefault(pfx + w, (given, False))                    # synthesized Unreal prefix guess
    if not spelled:
        return {}
    listed = _repo_files(repo)
    modules = deltypes.modules_of(listed)
    untouched = untouched_roots or set()
    out: dict = {}
    synthesized: dict = {}
    for rel in _header_hits(repo, spelled, listed):
        try:
            types = deltypes.reflected_types(decode((Path(repo) / rel).read_bytes()))
        except OSError:
            continue
        in_untouched = any(rel.lower().startswith(r + "/") for r in untouched)
        for cpp in types:
            if cpp not in spelled:
                continue
            given, exact = spelled[cpp]
            val = (cpp, deltypes.asset_name(cpp), deltypes.module_at(rel, modules), rel)
            if exact:
                out.setdefault(given, val)
            elif not in_untouched:
                synthesized.setdefault(given, val)
    for given, val in synthesized.items():
        out.setdefault(given, val)
    return out


def types_of_files(repo: Path, files: list) -> dict:
    """The engine types that these headers define: {C++ name: (C++ name, name in assets, module, header)}"""
    modules = deltypes.modules_of(_repo_files(repo)) if files else {}
    out: dict = {}
    for rel in files:
        if rel.lower().endswith(deltypes.HEADERS):
            try:
                for cpp in deltypes.reflected_types(decode((Path(repo) / rel).read_bytes())):
                    out[cpp] = (cpp, deltypes.asset_name(cpp), deltypes.module_at(rel, modules), rel)
            except OSError:
                pass
    return out


def checked(repo: Path, name: str, since: float = 0.0) -> str:
    """What the record of symbol_refs says about a name: "" no record, "old", "code" assets were not (all) searched, "all"."""
    from . import review
    rec = refs.record(repo, "refs", re.split(r"::|\.|->", name)[-1]) or refs.record(repo, "refs", name)
    if rec is None or float(rec.get("saved") or 0) < since:
        return ""
    if review._changed_since(repo, rec):
        return "old"
    a = rec.get("assets") or {}
    return "code" if a.get("skipped") or not a.get("checked") else "all"


def _unity_asset_facts(repo: Path, text: str, listed: list[str], until: float) -> dict | None:
    names = claimed(text)
    rem_files = to_remove(repo, text, answercheck._index(listed))[:MAX_NAMES]
    gmap = unityrefs.load_guid_map(repo, listed)
    if not gmap:
        return None
    check_exts = (".cs",) + unityrefs.UNITY_ASSET_EXTS
    targets: dict[str, str] = {}
    for rel in rem_files:
        if rel.lower().endswith(check_exts) and rel in gmap:
            targets[os.path.basename(rel)] = gmap[rel]
    if names:
        wanted = {n for n in list(names)[:MAX_NAMES] if re.fullmatch(r"[A-Za-z_]\w*", n)}
        for rel, guid in gmap.items():
            if not rel.lower().endswith(".cs"):
                continue
            stem = os.path.splitext(os.path.basename(rel))[0]
            if stem in wanted:
                targets.setdefault(stem, guid)
            else:
                try:
                    for tp in unityrefs.cs_types_in(decode((Path(repo) / rel).read_bytes())):
                        if tp in wanted:
                            targets.setdefault(tp, guid)
                except OSError:
                    continue
    if not targets:
        return None
    got = unityrefs.asset_users(repo, listed, targets, until)
    if not got["of"]:
        return None
    return {"types": sorted(targets), "users": got["users"], "of": got["of"], "unread": got["unread"], "late": got["late"],
            "asked": [n for n in targets if checked(repo, n) == "all"]}


def _godot_asset_facts(repo: Path, text: str, listed: list[str], until: float) -> dict | None:
    prefix = godotrefs.project_prefix(listed)
    if prefix is None:
        return None
    names = claimed(text)
    rem_files = to_remove(repo, text, answercheck._index(listed))[:MAX_NAMES]
    targets: dict[str, list[str]] = {}
    for rel in rem_files:
        if rel.lower().endswith((".gd", ".cs", ".tscn", ".tres")):
            probes = godotrefs.probes_for_files(repo, listed, [rel])
            if rel.lower().endswith(".gd"):
                try:
                    probes += godotrefs.gd_classes_in(decode((Path(repo) / rel).read_bytes()))
                except OSError:
                    pass
            if probes:
                targets[os.path.basename(rel)] = list(dict.fromkeys(probes))
    if names:
        wanted = {n for n in list(names)[:MAX_NAMES] if re.fullmatch(r"[A-Za-z_]\w*", n)}
        for rel in listed:
            if not rel.lower().endswith(".gd"):
                continue
            try:
                classes = godotrefs.gd_classes_in(decode((Path(repo) / rel).read_bytes()))
            except OSError:
                continue
            for cls in classes:
                if cls in wanted:
                    targets.setdefault(cls, list(dict.fromkeys([cls] + godotrefs.probes_for_files(repo, listed, [rel]))))
    if not targets:
        return None
    got = godotrefs.asset_users(repo, listed, targets, until)
    if not got["of"]:
        return None
    return {"types": sorted(targets), "users": got["users"], "of": got["of"], "unread": got["unread"], "late": got["late"],
            "asked": [n for n in targets if checked(repo, n) == "all"]}


def asset_facts(repo: Path, text: str, until: float, cfg: dict | None = None) -> dict | None:
    """Assets that use a type/script the text calls unused or wants to remove; supports Unreal, Unity, and Godot."""
    listed = _repo_files(repo)
    prof = profiles.active(cfg or {}, listed)
    pname = getattr(prof, "NAME", "")
    if pname == "Unity":
        return _unity_asset_facts(repo, text, listed, until)
    if pname == "Godot":
        return _godot_asset_facts(repo, text, listed, until)
    names = claimed(text)
    untouched = _untouched_roots(text)
    types = dict(project_types(repo, list(names)[:MAX_NAMES], untouched_roots=untouched)) if names else {}
    types.update(types_of_files(repo, to_remove(repo, text, answercheck._index(listed))[:MAX_NAMES]))
    if not types:
        return None
    wanted = {v[0]: (v[1], v[2], "") for v in types.values()}
    got = deltypes.asset_users(repo, listed, wanted, until)
    if not got["of"]:
        return None
    return {"types": sorted(wanted), "users": got["users"], "of": got["of"], "unread": got["unread"], "late": got["late"],
            "asked": [n for n in wanted if checked(repo, n) == "all"]}


def code_facts(repo: Path, cfg: dict, text: str, until: float, most: int = 6) -> list:
    """[(name, [places])]: code uses a name that the text calls unused without naming a limit ("not used in C++" has one)."""
    names = [n for n, v in claimed(text).items() if v["unused"] and not v["scoped"]]
    out: list = []
    if not names or time.time() > until:
        return out
    data = repomap.load(repo, cfg)
    known = {re.split(r"::|\.", name)[-1]: kind for rows in data["defs"].values() for _, kind, name in rows}
    for n in names:
        if time.time() > until or len(out) >= most:
            break
        word = n.split("::")[-1]
        if word not in known:
            continue                                   # a name of the engine or of a library
        res = refs.symbol_refs(repo, cfg, n, assets=False, keep=False)
        rows = list(res["code"])
        if known[word] == "function":                  # a call in the file that defines it is a use; a type names itself there
            rows += [p for p in res.get("inside") or [] if p.get("role") == "code"]
        places = ["%s:%d" % (p["path"], p["line"]) for p in rows]
        if places and not any(os.path.basename(p["path"]) in text for p in rows):
            out.append((n, places))                    # else the writer knows these places
    return out


# ------------------------------------------------------------------ the note under an answer
_STAGE_HEAD = re.compile(
    r"^\s*(?:#{1,6}\s*|\*\*|\[)?(?:단계\s*(\d+)|(\d+)\s*단계|step\s*(\d+)|S(\d+))\b[^\n]{0,80}",
    re.I,
)
_ENGINE_LIFECYCLE = re.compile(
    r"(?<![A-Za-z0-9_])(?:AActor::EndPlay|UActorComponent::EndPlay|EndPlay|BeginPlay|TickComponent|DestroyActor|"
    r"ConditionalBeginDestroy|MarkAsGarbage|OnDestroy|Awake|MonoBehaviour::OnDestroy|_exit_tree|_ready)(?![A-Za-z0-9_])"
)
_LIFECYCLE_BUG = re.compile(
    r"이중\s*(?:호출|실행|해제|파괴)|두\s*번\s*(?:호출|실행|불리|돌)|중복\s*(?:호출|실행)|재진입|크래시|누수|"
    r"\b(?:called\s+twice|runs?\s+twice|double[\s-]?(?:call|invok|execut|destroy|free)|re-?entr(?:y|ant)|crash(?:es|ing)?|leak(?:s|ing)?)\b",
    re.I,
)


def _stage_removal_breaks(repo: Path, cfg: dict, text: str, listed: list[str], until: float) -> list[str]:
    """Post-answer safety net: if the response outlines a multi-stage removal plan without calling plan_check,
    verify stage-by-stage dependency order via delorder."""
    if time.time() > until:
        return []
    stages: list[tuple[str, str]] = []
    cur_id, buf = "", []
    for line in text[:MAX_TEXT].replace("\r\n", "\n").splitlines():
        m = _STAGE_HEAD.match(line)
        if m:
            if cur_id and buf:
                stages.append((cur_id, "\n".join(buf)))
            num = next(g for g in m.groups() if g)
            cur_id, buf = f"S{num}", [line]
        elif cur_id:
            buf.append(line)
    if cur_id and buf:
        stages.append((cur_id, "\n".join(buf)))
    if len(stages) < 2:
        return []
    by = answercheck._index(listed)
    stage_removed: list[tuple[str, list[str]]] = []
    for sid, body in stages:
        rem = to_remove(repo, body, by)
        if rem:
            stage_removed.append((sid, rem))
    if len(stage_removed) < 2 or time.time() > until:
        return []
    all_gone = list(dict.fromkeys(f for _, fs in stage_removed for f in fs))
    try:
        from . import delorder
        data = repomap.load(repo, cfg)
        rows = delorder.needs(repo, data, all_gone)
    except Exception:
        return []
    gone_so_far: set[str] = set()
    breaks: list[str] = []
    for sid, fs in stage_removed[:-1]:
        gone_so_far.update(fs)
        bad = delorder.broken(rows, gone_so_far)
        if bad:
            sample = ", ".join(f"`{os.path.basename(u)}:{no}` → `{os.path.basename(dep)}`" for u, (no, dep) in list(bad.items())[:2])
            breaks.append(f"{sid}: {sample}")
    return breaks


def _engine_lifecycle_unverified(text: str, opened: Opened | None) -> list[str]:
    """Flag engine lifecycle double-call/crash assertions made without any recorded engine source read/lookup."""
    if opened is None or opened.unsure or opened.engine_checked:
        return []
    hits: list[str] = []
    for block, title, section in _rows(text):
        if _UNTOUCHED_SECTION.match(section):
            continue
        for s in ([block] if block == title else SENTENCE.split(block)):
            if _LIFECYCLE_BUG.search(s) and not re.search(r"막고\s*있|방지|차단|이미\s*가드|already\s+guard|prevents?\s+re-?entr", s, re.I):
                for m in _ENGINE_LIFECYCLE.finditer(s):
                    if m.group(0) not in hits:
                        hits.append(m.group(0))
    return hits


def note(text: str, repo: Path, cfg: dict, opened: Opened | None, whole: bool, seconds: float) -> str | None:
    """Facts for the reader of a plan that was written in the chat. whole: the question was about the whole structure."""
    until = time.time() + seconds
    if config.load(repo).get("answer_check") in ("off", False):
        return None
    listed = _repo_files(repo)
    parts: list = []
    if opened is not None and not opened.unsure:
        rows = unopened(repo, to_change(text), opened, answercheck._index(listed))
        if rows:
            parts.append(t("claims.unopened", len(rows), _some(rows)))
        top = biggest(repo, listed) if whole else []
        rest = [f for f in top if not opened.has(repo, f)]
        code = [f for f in listed if repomap.language(f) and not f.lower().endswith((".ini", ".json", ".md"))] if whole and len(rest) == len(top) else []
        if code and not any(opened.has(repo, f) for f in code):
            parts.append(t("claims.noneopened", len(code)))
        elif len(rest) * 2 > len(top):
            parts.append(t("claims.biggest", len(top), len(rest), _some(rest)))
    facts = asset_facts(repo, text, until - 0.4, cfg=cfg)
    if facts:
        def _cited_asset(path: str) -> bool:
            bn = os.path.basename(path)
            return bool(bn and re.search(r"(?<![A-Za-z0-9_])" + re.escape(bn) + r"(?![A-Za-z0-9_])", text))
        unmentioned = {n: [p for p in ps if not _cited_asset(p)] for n, ps in facts["users"].items()}
        unmentioned = {n: ps for n, ps in unmentioned.items() if ps}
        used = sorted(unmentioned.items(), key=lambda kv: -len(kv[1]))
        if used:
            parts.append(t("claims.assets", len(facts["types"]), len(used), "; ".join(
                "`%s` %s" % (n, _some([os.path.basename(x) for x in sorted(p)], 1)) for n, p in used[:12]) + (" …" if len(used) > 12 else "")))
        if facts["late"]:
            left = [n for n in facts["types"] if n not in facts["users"]]
            parts.append(t("claims.assets.late", facts["unread"], facts["of"], len(left), refs.call_text(("symbol_refs", {"targets": left[:refs.MAX_TARGETS]}))))
        elif not facts["users"] and len(facts["asked"]) < len(facts["types"]):      # the answer did not have it from the tool
            parts.append(t("claims.assets.none", len(facts["types"]), facts["of"]))
    for n, places in code_facts(repo, cfg, text, until - 0.4):
        parts.append(t("claims.code", n, _some(places)))
    order_breaks = _stage_removal_breaks(repo, cfg, text, listed, until - 0.3)
    if order_breaks:
        parts.append(t("claims.delorder", len(order_breaks), "; ".join(order_breaks[:4])))
    eng_hits = _engine_lifecycle_unverified(text, opened)
    if eng_hits:
        parts.append(t("claims.engine", ", ".join("`%s`" % x for x in eng_hits[:4])))
    if not parts:
        return None
    return t("claims.head") + "\n" + "\n".join("- " + p for p in parts)


def _some(rows: list, n: int = SHOWN) -> str:
    return ", ".join("`%s`" % r for r in rows[:n]) + (" (+%d)" % (len(rows) - n) if len(rows) > n else "")
