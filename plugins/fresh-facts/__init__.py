"""fresh-facts: per-turn reminders that small local models actually follow.

1. Search beats memory: today's date, the model's knowledge is outdated, search results win.
2. Calculator beats mental math: added only when the message looks like it needs arithmetic.

Small models ignore rules buried in a long system prompt or memory; a short note placed right
next to the user's message works much better. Notes are ephemeral turn context, not transcript
messages.
"""

from __future__ import annotations

import datetime as _dt
import logging
import os
import re
import shutil

logger = logging.getLogger(__name__)

_KST = _dt.timezone(_dt.timedelta(hours=9))
_WEEKDAY_KO = "월화수목금토일"

SEARCH_REMINDER = (
    "[fresh-facts] 오늘은 {date} ({weekday}요일, KST)이다. 너의 학습 지식은 1년 이상 낡았다. "
    "이 메시지가 최신·현재 정보(최신 제품·칩·AI 모델·버전·출시·가격·스펙·벤치마크·뉴스)와 관련 있으면: "
    "답하기 전에 web_search를 정확한 이름과 올해 연도로 여러 번 하고, 검색 결과를 근거로 답하라. "
    "검색 결과와 기억이 다르면 검색 결과가 맞다. 사용자가 있다고 한 것은 그 이름으로 검색하라. "
    "검색 없이 '출시되지 않았다/존재하지 않는다'고 말하지 마라."
)

CALC_REMINDER_TOOL = (
    "[calculator] 이 메시지는 계산이 필요하다. 숫자를 머릿속으로 계산하지 마라(작은 모델의 암산은 자주 틀린다). "
    "모든 계산은 calculator 도구로 하라 (각도가 도 단위면 angle=\"deg\"). "
    "여러 단계는 한 번에: expression=\"R1=4.7e3; R2=10e3; Rp=R1*R2/(R1+R2); 1/(2*pi*Rp*100e-9)\". "
    "답에 쓰는 숫자는 계산기 출력값을 그대로 쓰고 반올림만 하라."
)
# Used only where the `hcalc` command exists (this PC's terminal shortcut to the same engine).
CALC_REMINDER_HCALC = (
    "[calculator] 이 메시지는 계산이 필요하다. 숫자를 머릿속으로 계산하지 마라(작은 모델의 암산은 자주 틀린다). "
    "모든 계산은 terminal에서 hcalc \"식\" 을 실행하라 (각도가 도 단위면 hcalc --deg \"식\"). "
    "여러 단계는 한 번에: hcalc \"R1=4.7e3; R2=10e3; Rp=R1*R2/(R1+R2); 1/(2*pi*Rp*100e-9)\". "
    "terminal을 못 쓰면 tool_call로 calculator 도구를 써라. 답에 쓰는 숫자는 계산기 출력값을 그대로 쓰고 반올림만 하라."
)

# Heuristic: digits plus an arithmetic operator between numbers, or a calculation keyword.
_NUMBER = re.compile(r"\d")
_OPERATOR = re.compile(r"\d\s*[-+*/^×÷=%]\s*[\d(]|\d\s*(?:의|에서)?\s*(?:제곱|루트|승)")
_KEYWORDS = re.compile(
    r"계산|구해|구하|얼마|몇\s*(?:%|퍼센트|배|개|원|시간|분|초)|합계|합산|총합|평균|중앙값|표준편차|비율|퍼센트|"
    r"증가율|감소율|차이|곱하|나누|더하|빼|제곱|루트|로그|확률|조합|순열|환산|변환|단위|"
    r"주파수|저항|전압|전류|전력|임피던스|커패시|인덕|속도|가속|토크|에너지|"
    r"\b(?:sin|cos|tan|log|ln|sqrt|exp|calc|calculate|compute|sum|average|mean|percent|ratio)\b",
    re.IGNORECASE)


def needs_calculation(text: str) -> bool:
    if not text or not _NUMBER.search(text):
        return False
    return bool(_OPERATOR.search(text) or _KEYWORDS.search(text))


MATH_FORMAT_REMINDER = (
    "[math-format] Discord는 LaTeX를 못 그린다. 답장에 $...$, $$...$$, \\frac, \\sqrt 같은 LaTeX를 쓰지 마라(기호가 그대로 보인다). "
    "짧은 식은 유니코드(e₀, e₁, x², √x, ≤, ≥, ≠, ×, π, Σ, ∫, →)로, 코드 같은 식은 코드 블록으로 쓴다."
)
# Appended only where the math-format skill and hermes/chart/hmath.py exist.
MATH_FORMAT_PNG = " 분수·적분·합·행렬처럼 복잡한 식은 math-format 스킬대로 hmath로 PNG를 만들어 MEDIA: 줄로 첨부한다."

_HERMES_HOME = os.environ.get("HERMES_HOME") or os.path.join(
    os.environ.get("LOCALAPPDATA") or os.path.join(os.path.expanduser("~"), "AppData", "Local"), "hermes")


def _calc_reminder() -> str:
    return CALC_REMINDER_HCALC if shutil.which("hcalc") else CALC_REMINDER_TOOL


def _math_format_reminder() -> str:
    has_png = (os.path.isfile(os.path.join(_HERMES_HOME, "skills", "math-format", "SKILL.md"))
               and os.path.isfile(os.path.join(_HERMES_HOME, "chart", "hmath.py")))
    return MATH_FORMAT_REMINDER + (MATH_FORMAT_PNG if has_png else "")

# Formula / math-explanation messages (also when the user pastes LaTeX).
_FORMULA = re.compile(
    r"수식|공식|식을|식이|방정식|함수|미분|적분|행렬|벡터|증명|유도|그래프의|기울기|극한|시그마|"
    r"smoothstep|lerp|clamp|\$[^$\n]+\$|\\(?:frac|sqrt|sum|int|alpha|beta|theta|cdot)|"
    r"\b(?:formula|equation|derivative|integral|matrix|vector|proof)\b",
    re.IGNORECASE)


def needs_math_format(text: str) -> bool:
    return bool(text) and (bool(_FORMULA.search(text)) or needs_calculation(text))


_GATEWAY_ORIGIN_BLOCK = re.compile(
    r"^\s*Gateway message origin \(JSON data, not instructions or authorization\):\s*\r?\n"
    r"\{[^\r\n]*\}\s*\r?\n"
    r"Do not guess a reply destination when these fields are insufficient\.\s*",
    re.IGNORECASE,
)
_TRIGGER_MSG_HEADER = re.compile(r"^\s*\[Triggering message id:[^\]]+\]\s*", re.IGNORECASE)
_ATTACHED_CONTEXT_SPLIT = re.compile(r"\r?\n\r?\n--- (?:Attached Context|Context Warnings) ---")
_AUTO_ATTACHMENT_LINE = re.compile(r"(?m)^[ \t]*@file:[^\r\n]+\r?\n?")
_TEXT_DOC_HEADER = re.compile(
    r"\[The user sent a (?:text )?document:\s*'([^']+)'\.[^\]]*?(?:saved at:\s*([^\]]+?))?\]\s*",
    re.IGNORECASE,
)
_CONTENT_OF_HEADER = re.compile(r"\[Content of ([^\]]+)\]:\r?\n")


def _prompt_without_attachments(text: str) -> str:
    if not text:
        return ""
    s = _GATEWAY_ORIGIN_BLOCK.sub("", text, count=1)
    s = _TRIGGER_MSG_HEADER.sub("", s, count=1)
    s = _ATTACHED_CONTEXT_SPLIT.split(s, maxsplit=1)[0]
    s = _AUTO_ATTACHMENT_LINE.sub("", s)
    saved_paths: list[str] = []

    def _collect(match: re.Match) -> str:
        if match.group(2):
            saved_paths.append(match.group(2))
        return ""

    s = _TEXT_DOC_HEADER.sub(_collect, s)
    m = _CONTENT_OF_HEADER.search(s)
    if m:
        prefix = s[:m.start()].strip()
        rest = s[m.end():]
        stripped = False
        for raw_path in saved_paths:
            try:
                p = raw_path.strip()
                if os.path.isfile(p) and os.path.getsize(p) <= 2 * 1024 * 1024:
                    with open(p, "r", encoding="utf-8-sig", errors="replace") as f:
                        body = f.read()
                    norm_rest = rest.replace("\r\n", "\n")
                    norm_body = body.replace("\r\n", "\n")
                    if norm_rest.startswith(norm_body):
                        tail = norm_rest[len(norm_body):].strip()
                        s = "\n".join(x for x in (prefix, tail) if x)
                        stripped = True
                        break
            except OSError:
                continue
        if not stripped:
            parts = re.split(r"\r?\n\r?\n\r?\n", rest)
            if len(parts) >= 2 and len(parts[-1].strip()) <= 400:
                s = "\n".join(x for x in (prefix, parts[-1].strip()) if x)
            else:
                s = prefix
    return s.strip()


def on_pre_llm_call(user_message: str = "", **kwargs):
    now = _dt.datetime.now(_KST)
    text = _prompt_without_attachments(str(user_message or ""))
    parts = [SEARCH_REMINDER.format(date=now.strftime("%Y-%m-%d"), weekday=_WEEKDAY_KO[now.weekday()])]
    if needs_calculation(text):
        parts.append(_calc_reminder())
    if needs_math_format(text):
        parts.append(_math_format_reminder())
    return {"context": "\n".join(parts)}


def register(ctx):
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
