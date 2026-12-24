"""Small helpers shared by every part of the kit: text decoding, lines, formatting."""
from __future__ import annotations

import codecs
import datetime as dt
import locale
import os
import re
import threading
from contextlib import contextmanager
from pathlib import Path

_sink = threading.local()


def say(*parts) -> None:
    """print() for the kit's commands: into the caller's buffer when one is open (a chat command inside Hermes must
    not touch the process's stdout), else to stdout."""
    text = " ".join(str(p) for p in parts)
    buf = getattr(_sink, "buf", None)
    if buf is not None:
        buf.append(text)
    else:
        print(text)


@contextmanager
def capture():
    """with capture() as lines: everything said in this thread goes into `lines`."""
    prev = getattr(_sink, "buf", None)
    lines: list = []
    _sink.buf = lines
    try:
        yield lines
    finally:
        _sink.buf = prev


class Fail(Exception):
    pass


def decode(data: bytes) -> str:
    """Text of a file whose encoding is not known: UTF-8, else UTF-16 with a BOM, else the system's own."""
    if data.startswith(codecs.BOM_UTF8):
        data = data[len(codecs.BOM_UTF8):]
    elif data.startswith((codecs.BOM_UTF16_LE, codecs.BOM_UTF16_BE)):
        return data.decode("utf-16", "replace")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        try:
            return data.decode(locale.getpreferredencoding(False))
        except (UnicodeDecodeError, LookupError):
            return data.decode("utf-8", "replace")


def to_lines(text: str) -> list[str]:
    lines = [x.rstrip("\r") for x in text.split("\n")]   # not splitlines(): it also splits on form feeds
    return lines[:-1] if lines and lines[-1] == "" else lines


def read_file(path: Path) -> list[str]:
    return to_lines(decode(path.read_bytes()))


def write_file(path: Path, text: str) -> None:
    with open(path, "w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def when(ts: float) -> str:
    return dt.datetime.fromtimestamp(ts).strftime("%Y-%m-%d %H:%M:%S")


def span(seconds: float) -> str:
    s = abs(int(seconds))
    if s < 60:
        return "%d초" % s
    if s < 3600:
        return "%d분 %d초" % (s // 60, s % 60)
    return "%d시간 %d분" % (s // 3600, s % 3600 // 60) if s < 172800 else "%d일" % (s // 86400)


def norm(text: str) -> str:
    return re.sub(r"\s+", " ", text).strip()


def short(text: str, n: int = 110) -> str:
    text = norm(text)
    return text if len(text) <= n else text[: n - 1] + "…"


def indent_of(line: str) -> int:
    wide = line.expandtabs(4)
    return len(wide) - len(wide.lstrip())


def same_file(a: str, b: str) -> bool:
    return a == b or a.endswith("/" + b) or b.endswith("/" + a) or os.path.basename(a) == os.path.basename(b)


def command_line(*words) -> str:
    out = []
    for word in words:
        text = str(word).replace("\\", "/") if os.name == "nt" else str(word)
        out.append(text if re.fullmatch(r"[\w./:@%+=,-]+", text) else '"%s"' % text)
    return " ".join(out)


KIT_DIR = Path(__file__).resolve().parent


def kit_command(*words) -> str:
    """How to run the kit from any folder: `python <the devkit folder> <words>` (no install, no PYTHONPATH)."""
    import sys
    return command_line(sys.executable, KIT_DIR, *words)


def safe_label(text: str) -> str:
    return re.sub(r"[^\w.-]+", "_", text).strip("_.") or "verdict"


def locate(repo: Path, given: str) -> Path:
    path = Path(os.path.expanduser(given))
    if path.is_absolute():
        return path
    return repo / path if (repo / path).exists() else path.resolve()
