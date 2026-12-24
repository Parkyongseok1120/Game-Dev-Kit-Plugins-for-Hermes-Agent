"""Small helpers shared by every part of the kit: text decoding, lines, formatting."""
from __future__ import annotations

import codecs
import datetime as dt
import locale
import os
import re
import subprocess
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
    from .msg import lang
    s = abs(int(seconds))
    en = lang() == "en"
    if s < 60:
        return ("%d s" if en else "%d초") % s
    if s < 3600:
        return ("%d min %d s" if en else "%d분 %d초") % (s // 60, s % 60)
    if s < 172800:
        return ("%d h %d min" if en else "%d시간 %d분") % (s // 3600, s % 3600 // 60)
    return ("%d days" if en else "%d일") % (s // 86400)


def native_path(path) -> str:
    """A path a person, a model or a shell gave -> one Python can open: ~ expanded, and on Windows Git Bash's
    /c/Users/x -> C:/Users/x (os.path.isabs() is true for both, so it has to be done before that test)."""
    text = os.path.expanduser(str(path))
    if os.name == "nt" and re.match(r"/[A-Za-z](?:/|$)", text):
        text = text[1].upper() + ":" + (text[2:] or "/")
    return text


def strip_dot(path: str) -> str:
    """./a/b -> a/b. Not lstrip("./"), which also eats the dot of `.github/x` and the dots of `../x`."""
    return re.sub(r"^(?:\./+)+", "", path)


def read_json(path, kind=dict):
    """A JSON file of the kit's own state; None when it is missing, broken or holds something else (`[]`, `null`)."""
    try:
        import json
        data = json.loads(decode(Path(path).read_bytes()))
    except (OSError, ValueError, RecursionError):
        return None
    return data if isinstance(data, kind) else None


def path_chunks(paths, chars: int = 20000, most: int = 400):
    """Paths in groups that fit on one command line (Windows allows 32767 characters in all)."""
    group, size = [], 0
    for p in paths:
        if group and (size + len(p) + 3 > chars or len(group) >= most):
            yield group
            group, size = [], 0
        group.append(p)
        size += len(p) + 3
    if group:
        yield group


def shell_group() -> dict:
    """Popen arguments that let kill_tree reach everything the shell starts."""
    return {} if os.name == "nt" else {"start_new_session": True}


def kill_tree(proc) -> None:
    """Ends a shell command with everything it started: proc.kill() alone ends the shell and leaves the build running."""
    try:
        if os.name == "nt":
            subprocess.run(["taskkill", "/PID", str(proc.pid), "/T", "/F"], capture_output=True, timeout=20,
                           creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        else:
            import signal
            os.killpg(proc.pid, signal.SIGKILL)
    except (OSError, subprocess.SubprocessError):
        pass
    try:
        proc.kill()
    except OSError:
        pass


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
    path = Path(native_path(given))
    if path.is_absolute():
        return path
    return repo / path if (repo / path).exists() else path.resolve()


# ------------------------------------------------------------------ keys in saved output
SECRET_RE = re.compile(
    r"-----BEGIN (?:RSA |EC |DSA |OPENSSH |PGP |ENCRYPTED )?PRIVATE KEY(?: BLOCK)?-----"
    r"|\b(?:AKIA|ASIA)[0-9A-Z]{16}\b"
    r"|\bgh[pousr]_[A-Za-z0-9]{36,}\b|\bgithub_pat_[A-Za-z0-9_]{60,}\b"
    r"|\bxox[abprs]-[A-Za-z0-9-]{10,}\b"
    r"|\bsk-(?:proj-|ant-(?:api\d+-)?)?[A-Za-z0-9_-]{32,}"
    r"|\bAIza[0-9A-Za-z_-]{35}\b"
    r"|\b[rs]k_live_[0-9a-zA-Z]{24,}\b"
    r"|\bglpat-[A-Za-z0-9_-]{20,}\b|\bnpm_[A-Za-z0-9]{36}\b")
_KEY_LINES = re.compile(r"(-----BEGIN [A-Z ]*PRIVATE KEY[A-Z ]*-----)(.*?)(-----END [A-Z ]*PRIVATE KEY[A-Z ]*-----|\Z)", re.S)
_KEY_VALUE = re.compile(
    r"(\b[A-Z][A-Z0-9_]*(?:PASSWORD|PASSWD|SECRET|TOKEN|API_?KEY|ACCESS_KEY)[A-Z0-9_]*[ \t]*=[ \t]*[\"']?)([^\s\"']{6,})"
    r"|((?i:authorization)[\"']?[ \t]*[:=][ \t]*[\"']?(?i:bearer|basic)[ \t]+)([^\s\"']{6,})"
    r"|([\"'](?i:password|passwd|secret|client_secret|api_?key|access_token|refresh_token)[\"'][ \t]*:[ \t]*[\"'])([^\s\"']{6,})")
MASK = "****"


def mask_secrets(text: str) -> str:
    """Keys and passwords -> `****`, for output that is kept on disk. The number of lines stays the same."""
    if "PRIVATE KEY" in text:
        text = _KEY_LINES.sub(lambda m: m.group(1) + re.sub(r"[^\s]+", MASK, m.group(2)) + m.group(3), text)
    text = _KEY_VALUE.sub(lambda m: next(g for g in m.groups()[::2] if g) + MASK, text)
    return SECRET_RE.sub(lambda m: m.group(0) if "PRIVATE KEY" in m.group(0) else m.group(0)[:4] + MASK, text)


def mask_file(path: Path) -> None:
    """The same for a log that a command has just written; an unchanged file is not touched."""
    try:
        raw = path.read_bytes()
        text = decode(raw)
        clean = mask_secrets(text)
        if clean != text:
            path.write_bytes(clean.encode("utf-8", "replace"))
    except OSError:
        pass
