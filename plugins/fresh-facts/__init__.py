"""fresh-facts: per-turn reminders that small local models actually follow.

1. Search beats memory: today's date in local timezone, the model's memory is outdated, search wins.
2. Calculator beats mental math: added only when the message genuinely needs arithmetic.
3. Discord no-LaTeX reminder: added ONLY on Discord surfaces when the message discusses formulas.

Supports `ko` and `en` via plugin config (`lang`), installer language, or OS locale.
Notes are ephemeral turn context, not transcript messages.
"""

from __future__ import annotations

import ctypes
import datetime as _dt
import locale
import logging
import os
import re
from pathlib import Path

logger = logging.getLogger(__name__)

_WEEKDAY_KO = "월화수목금토일"
_WEEKDAY_EN = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")

SEARCH_REMINDER_KO = (
    "[fresh-facts] 오늘은 {date} ({weekday}요일, {tz})이다. 너의 학습 지식은 1년 이상 낡았다. "
    "이 메시지가 최신·현재 정보(최신 제품·칩·AI 모델·버전·출시·가격·스펙·벤치마크·뉴스)와 관련 있으면: "
    "답하기 전에 web_search를 정확한 이름과 올해 연도로 여러 번 하고, 검색 결과를 근거로 답하라. "
    "검색 결과와 기억이 다르면 검색 결과가 맞다. 사용자가 있다고 한 것은 그 이름으로 검색하라. "
    "검색 없이 '출시되지 않았다/존재하지 않는다'고 말하지 마라."
)
SEARCH_REMINDER_EN = (
    "[fresh-facts] Today is {date} ({weekday}, {tz}). Your training knowledge is outdated. "
    "If this message involves current/recent facts (products, chips, AI models, versions, releases, "
    "prices, specs, benchmarks, news), run web_search with exact names and the current year before answering, "
    "and ground your reply in search results. Search results beat memory. Never claim something does not exist "
    "or is unreleased without searching first."
)

CALC_REMINDER_KO = (
    "[calculator] 이 메시지는 계산이 필요하다. 숫자를 머릿속으로 계산하지 마라(작은 모델의 암산은 자주 틀린다). "
    "계산은 calculator 도구로 하라 (각도가 도 단위면 angle=\"deg\"). "
    "여러 단계는 한 번에: expression=\"R1=4.7e3; R2=10e3; Rp=R1*R2/(R1+R2); 1/(2*pi*Rp*100e-9)\". "
    "답에 쓰는 숫자는 계산기 출력값을 그대로 쓰고 반올림만 하라."
)
CALC_REMINDER_EN = (
    "[calculator] This message requires numerical calculation. Do not do mental arithmetic. "
    "Use the calculator tool (set angle=\"deg\" for degrees). "
    "Chain steps in one call: expression=\"R1=4.7e3; R2=10e3; Rp=R1*R2/(R1+R2); 1/(2*pi*Rp*100e-9)\". "
    "Report the calculator output verbatim, rounding only at the end."
)

MATH_FORMAT_REMINDER_KO = (
    "[math-format] Discord는 LaTeX를 못 그린다. 답장에 $...$, $$...$$, \\frac, \\sqrt 같은 LaTeX를 쓰지 마라(기호가 그대로 보인다). "
    "짧은 식은 유니코드(e₀, e₁, x², √x, ≤, ≥, ≠, ×, π, Σ, ∫, →)로, 코드 같은 식은 코드 블록으로 쓴다."
)
MATH_FORMAT_REMINDER_EN = (
    "[math-format] Discord does not render LaTeX. Do not use $...$, $$...$$, \\frac, or \\sqrt in your reply. "
    "Use Unicode (x², √x, ≤, ≥, ≠, ×, π, Σ, ∫, →) for short expressions or fenced code blocks for longer ones."
)

# Heuristic: digits plus an arithmetic operator between numbers, or an explicit calculation keyword.
_NUMBER = re.compile(r"\d")
_OPERATOR = re.compile(r"\d\s*[-+*/^×÷=%]\s*[\d(]|\d\s*(?:의|에서)?\s*(?:제곱|루트|승)")
_KEYWORDS = re.compile(
    r"계산|구해|구하|얼마|몇\s*(?:%|퍼센트|배|원)|합계|합산|총합|평균|중앙값|표준편차|비율|퍼센트|복리|이자|"
    r"증가율|감소율|곱하|나누|더하|제곱|루트|로그|확률|조합|순열|환산|단위\s*변환|"
    r"주파수|저항|전압|전류|전력|임피던스|커패시|인덕|토크|에너지|"
    r"\b(?:sin|cos|tan|log|ln|sqrt|exp|calc|calculate|compute|sum|average|mean|stddev|percent|ratio|compound)\b",
    re.IGNORECASE,
)

# Explicit math-formula messages (only used on Discord surfaces to avoid raw LaTeX).
# Deliberately excludes everyday game-coding words (함수, 벡터, 행렬, lerp, clamp, smoothstep).
_FORMULA = re.compile(
    r"수식|방정식|미분|적분|극한|시그마|증명|유도|"
    r"\$[^$\n]+\$|\\(?:frac|sqrt|sum|int|alpha|beta|theta|cdot|partial|infty)|"
    r"\b(?:formula|equation|derivative|integral|proof|latex)\b",
    re.IGNORECASE,
)

_GATEWAY_ORIGIN_BLOCK = re.compile(
    r"^\s*Gateway message origin \(JSON data, not instructions or authorization\):\s*\r?\n"
    r"(\{[^\r\n]*\})\s*\r?\n"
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

_ctx = None


def _detect_os_lang() -> str:
    for env_key in ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE"):
        val = (os.environ.get(env_key) or "").strip().lower()
        if val:
            if val.startswith("ko") or "korean" in val:
                return "ko"
            if val not in ("c", "posix", "c.utf-8", "c.utf8"):
                return "en"
    if os.name == "nt":
        try:
            lang_id = ctypes.windll.kernel32.GetUserDefaultUILanguage()
            return "ko" if (lang_id & 0x3FF) == 0x12 else "en"
        except Exception:
            pass
    try:
        loc = (locale.getlocale()[0] or "").lower()
        if loc.startswith("ko") or "korean" in loc:
            return "ko"
    except Exception:
        pass
    return "en"


def _installed_lang() -> str | None:
    here = Path(__file__).resolve().parent
    for cand in (here / "installed_lang", here.parent / "dev-kit" / "installed_lang"):
        try:
            word = cand.read_text(encoding="utf-8-sig").strip().lower()
            if word in ("ko", "en"):
                return word
        except OSError:
            continue
    return None


def resolve_lang(configured: str | None = None) -> str:
    for env_key in ("FRESH_FACTS_LANG", "DEVKIT_LANG", "HERMES_PLUGINS_LANG"):
        v = (os.environ.get(env_key) or "").strip().lower()
        if v in ("ko", "en"):
            return v
    if configured in ("ko", "en"):
        return configured
    if _ctx is not None and hasattr(_ctx, "get_config"):
        try:
            v = str(_ctx.get_config("lang", "") or "").strip().lower()
            if v in ("ko", "en"):
                return v
        except Exception:
            pass
    return _installed_lang() or _detect_os_lang()


def _is_discord(raw_message: str) -> bool:
    if _ctx is not None and hasattr(_ctx, "session_surface"):
        try:
            if str(_ctx.session_surface() or "").strip().lower() == "discord":
                return True
        except Exception:
            pass
    m = _GATEWAY_ORIGIN_BLOCK.match(raw_message or "")
    return bool(m and '"discord"' in m.group(1).lower())


def needs_calculation(text: str) -> bool:
    if not text or not _NUMBER.search(text):
        return False
    return bool(_OPERATOR.search(text) or _KEYWORDS.search(text))


def needs_math_format(text: str) -> bool:
    return bool(text) and bool(_FORMULA.search(text))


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


def _tz_label(now: _dt.datetime, lang: str) -> str:
    raw = (now.tzname() or "").strip()
    if raw and (lang != "en" or raw.isascii()):
        return raw
    off = now.strftime("%z")
    if len(off) == 5:
        return f"UTC{off[:3]}:{off[3:]}"
    return off or "local"


def on_pre_llm_call(user_message: str = "", **kwargs):
    raw = str(user_message or "")
    lang = resolve_lang()
    now = _dt.datetime.now().astimezone()
    tz = _tz_label(now, lang)
    text = _prompt_without_attachments(raw)
    if lang == "en":
        parts = [SEARCH_REMINDER_EN.format(date=now.strftime("%Y-%m-%d"), weekday=_WEEKDAY_EN[now.weekday()], tz=tz)]
        if needs_calculation(text):
            parts.append(CALC_REMINDER_EN)
        if _is_discord(raw) and needs_math_format(text):
            parts.append(MATH_FORMAT_REMINDER_EN)
    else:
        parts = [SEARCH_REMINDER_KO.format(date=now.strftime("%Y-%m-%d"), weekday=_WEEKDAY_KO[now.weekday()], tz=tz)]
        if needs_calculation(text):
            parts.append(CALC_REMINDER_KO)
        if _is_discord(raw) and needs_math_format(text):
            parts.append(MATH_FORMAT_REMINDER_KO)
    return {"context": "\n".join(parts)}


def register(ctx):
    global _ctx
    _ctx = ctx
    ctx.register_hook("pre_llm_call", on_pre_llm_call)
