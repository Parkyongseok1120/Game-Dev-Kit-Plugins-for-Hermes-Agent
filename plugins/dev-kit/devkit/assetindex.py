"""The names inside Unreal packages (.uasset, .umap), read from the file header only and kept in an index.

The header of a package holds its name table, its imports, the paths of what it refers to and its asset registry tags;
that is where a class, a struct, an enum, a property or a function is named. It is a few percent of the file. The index
keeps the strings of every header under the kit's state folder (never in the repository) and reads a file again only
when its size or its time of change differs.

What a header does not hold: text inside the data itself, for example the value of an FString property or HLSL code in
a material. `refs` says so when it reports that nothing was found.

A package whose header cannot be read (older or newer format, saved for another byte order) is listed as `odd`; the
caller searches the whole file instead.
"""
from __future__ import annotations

import json
import os
import re
import threading
import time
import zlib
from bisect import bisect_right
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from . import folder
from .gitio import state_dir
from .msg import t
from .util import say

VERSION = 1
PACKAGE_EXTS = (".uasset", ".umap")
TAG = 0x9E2A83C1
SAVED_HASH = 1015                      # EUnrealEngineObjectUE5Version::PACKAGE_SAVED_HASH: the header size moved
MAX_HEADER = 64 * 1024 * 1024
FIRST_READ = 64 * 1024                 # most headers are smaller: one read
CHUNK_BYTES = 4 * 1024 * 1024          # text of one chunk before compression
MAX_CHUNKS = 48                        # more than this, or half of the text dead: the chunks are written anew
WORKERS = 8
BATCH_SIZE = 64                        # claim files in small batches so warm() and foreground cooperate without overlap
MANY_WORDS = 40                        # from here on a search first drops the words that no asset holds


class _RepoCoord:
    """In-process coordination per repository so background warmup and foreground lookups never parse the same asset twice."""

    def __init__(self) -> None:
        self.state_lock = threading.Lock()
        self.write_lock = threading.Lock()
        self.in_flight: set[str] = set()
        self.batch_done = threading.Condition(self.state_lock)


_COORDS_GUARD = threading.Lock()
_COORDS: dict[str, _RepoCoord] = {}


def _coord_for(repo: Path) -> _RepoCoord:
    try:
        key = os.path.normcase(str(Path(repo).resolve()))
    except OSError:
        key = os.path.normcase(str(repo))
    with _COORDS_GUARD:
        coord = _COORDS.get(key)
        if coord is None:
            coord = _RepoCoord()
            _COORDS[key] = coord
        return coord


def _map_daemon(fn, items: list, workers: int) -> list:
    """Run fn over items using daemon threads so background warmup never blocks interpreter shutdown."""
    n = min(max(1, workers), len(items))
    if n <= 1:
        return [fn(item) for item in items]
    results = [None] * len(items)
    idx = 0
    idx_lock = threading.Lock()

    def worker() -> None:
        nonlocal idx
        while True:
            with idx_lock:
                i = idx
                if i >= len(items):
                    return
                idx += 1
            results[i] = fn(items[i])

    threads = [threading.Thread(target=worker, name="dev-kit asset worker", daemon=True) for _ in range(n)]
    for th in threads:
        th.start()
    for th in threads:
        th.join()
    return results

_ASCII = re.compile(rb"\0\0([\t\n\r\x20-\x7e]{3,65535})\0")          # FString: int32 length, characters, zero
_LONG = re.compile(rb"[\x01-\x7f]\0([\t\n\r\x20-\x7e]{60000,})\0")   # the same from 64 KiB on (the actor list of a map)
_PARTS = re.compile(rb"[\s,;|()\"'\[\]{}=]+")
KEEP_WHOLE = 400                       # a longer string is kept as the different words in it
_WIDE = re.compile(rb"\xff\xff((?:[^\0][\0-\xff]|\0[^\0]){1,2048}?)\0\0")      # negative length: UTF-16


def _i32(b: bytes, at: int) -> int:
    return int.from_bytes(b[at:at + 4], "little", signed=True)


def header_size(b: bytes) -> int | None:
    """TotalHeaderSize of FPackageFileSummary, or None when this is not a package this code can read."""
    if len(b) < 64 or int.from_bytes(b[:4], "little") != TAG:
        return None
    legacy = _i32(b, 4)
    if not -20 <= legacy <= -6:                   # older ones keep their custom versions in another form
        return None
    at, ue5 = 20, 0
    if legacy <= -8:
        at, ue5 = 24, _i32(b, 16)
    if ue5 >= SAVED_HASH:
        size = _i32(b, at + 20)
    else:
        count = _i32(b, at)
        if not 0 <= count <= 1000 or at + 8 + count * 20 > len(b):
            return None
        size = _i32(b, at + 4 + count * 20)
    return size if at < size <= MAX_HEADER else None


def strings(head: bytes) -> set:
    """Every length-prefixed string of a header, as UTF-8."""
    out = set()
    for pattern in (_ASCII, _LONG):
        for m in pattern.finditer(head):
            a = m.start()
            if a < 2 or int.from_bytes(head[a - 2:a + 2], "little") != m.end() - a - 2:
                continue
            s = m.group(1)
            if len(s) > KEEP_WHOLE:
                out.update(w for w in _PARTS.split(s) if 2 < len(w) <= KEEP_WHOLE)
            else:
                out.add(s.replace(b"\n", b" "))
    if b"\xff\xff" in head:
        for m in _WIDE.finditer(head):
            a = m.start()
            n = -_i32(head, a - 2) if a >= 2 else 0
            if 2 <= n <= 2048 and a + 2 + n * 2 <= len(head):
                try:
                    s = head[a + 2:a + n * 2].decode("utf-16-le")
                except UnicodeDecodeError:
                    continue
                s = s.replace("\n", " ")
                if s.replace("\r", "").replace("\t", "").isprintable():
                    out.add(s.encode("utf-8"))
    return out


def read_names(path: Path, size: int) -> bytes | None:
    """The strings of a package's header, one per line, or None when the header cannot be read."""
    with open(path, "rb") as f:
        b = f.read(FIRST_READ)
        total = header_size(b)
        if total is None or total > size:
            return None
        if total > len(b):
            b += f.read(total - len(b))
    if len(b) < total:
        return None
    return b"\n".join(sorted(strings(b[:total])))


def is_pointer(path: Path) -> bool:
    """A Git LFS pointer: the asset itself has not been downloaded, so nobody can say what it names."""
    try:
        with open(path, "rb") as f:
            return f.read(40).startswith(b"version https://git-lfs")
    except OSError:
        return False


class Index:
    """files: {path: [size, mtime_ns, chunk, start, length]}; chunk "" = odd (header not readable)."""

    def __init__(self, repo: Path):
        self.repo = Path(repo)
        self.dir = state_dir(self.repo, make=False) / "assets"
        self.files: dict = {}
        self.texts: dict = {}                      # chunk name -> its text, once read
        self.left: list = []                       # paths that could not be brought up to date in time
        self.gone: list = []                       # paths that could not be read at all
        self._load()

    # ---- on disk
    def _load(self) -> None:
        try:
            data = json.loads((self.dir / "index.json").read_text(encoding="utf-8"))
            files = data["files"] if data.get("version") == VERSION else {}
            self.files = files if isinstance(files, dict) else {}
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            self.files = {}

    def _chunk(self, name: str) -> bytes | None:
        if name not in self.texts:
            try:
                self.texts[name] = zlib.decompress((self.dir / name).read_bytes())
            except (OSError, zlib.error):
                return None
        return self.texts[name]

    def _write(self, name: str, data: bytes) -> bool:
        tmp = self.dir / (name + ".%d.tmp" % os.getpid())
        try:
            self.dir.mkdir(parents=True, exist_ok=True)
            tmp.write_bytes(data)
            for wait in (0.02, 0.1, 0.3, None):         # Windows: somebody may be reading the old file
                try:
                    os.replace(tmp, self.dir / name)
                    return True
                except PermissionError:
                    if wait is None:
                        raise
                    time.sleep(wait)
        except OSError:
            try:
                tmp.unlink()
            except OSError:
                pass
        return False

    def _add_chunk(self, parts: list) -> None:
        """parts: [(path, size, mtime_ns, text)]"""
        text = bytearray(b"\n")
        rows = []
        for path, size, mtime, names in parts:
            rows.append((path, [size, mtime, "", len(text), len(names)]))
            text += names + b"\n"
        name = "%x-%d-%d.z" % (time.time_ns(), os.getpid(), len(self.texts))
        self.texts[name] = bytes(text)
        self._new.append(name)
        for path, row in rows:
            row[2] = name
            self.files[path] = row

    def _save(self) -> None:
        live: dict = {}
        for row in self.files.values():
            if row[2]:
                live[row[2]] = live.get(row[2], 0) + row[4]
        total = sum(len(self.texts[c]) for c in live if c in self.texts)
        if len(live) > MAX_CHUNKS or (len(live) > 1 and all(c in self.texts for c in live) and sum(live.values()) < total // 2):
            self._rewrite()
            live = {row[2]: 1 for row in self.files.values() if row[2]}
        for name in self._new:
            if name in live and not self._write(name, zlib.compress(self.texts[name], 1)):
                return                                       # nothing is kept: the next call reads the files again
        self._new = []
        if self._write("index.json", json.dumps({"version": VERSION, "files": self.files}, separators=(",", ":")).encode("utf-8")):
            old = time.time() - 300                          # another process may still be reading a chunk
            for p in self.dir.iterdir():
                try:
                    if p.name != "index.json" and p.name not in live and p.stat().st_mtime < old:
                        p.unlink()
                except OSError:
                    continue

    def _rewrite(self) -> None:
        parts, size = [], 0
        for path, row in sorted(self.files.items()):
            if not row[2]:
                continue
            text = self._chunk(row[2])
            if text is None:
                continue
            parts.append((path, row[0], row[1], text[row[3]:row[3] + row[4]]))
            size += row[4]
            if size > CHUNK_BYTES:
                self._add_chunk(parts)
                parts, size = [], 0
        if parts:
            self._add_chunk(parts)

    # ---- bringing it up to date
    def _merge_and_save(self, updated: dict, removed: set, wanted: set | None = None, in_flight: set | None = None) -> None:
        """Reload the latest on-disk index, merge our batch updates, and save atomically under write_lock."""
        disk: dict = {}
        try:
            data = json.loads((self.dir / "index.json").read_text(encoding="utf-8"))
            if data.get("version") == VERSION and isinstance(data.get("files"), dict):
                disk = data["files"]
        except (OSError, ValueError, KeyError, AttributeError, TypeError):
            disk = {}
        merged = dict(disk)
        for p in removed:
            merged.pop(p, None)
        if wanted is not None:
            busy = in_flight or set()
            for p in list(merged):
                if p not in wanted and p not in busy:
                    del merged[p]
        merged.update(updated)
        self.files = merged
        self._save()

    def update(self, paths: list, deadline: float, workers: int = WORKERS, *, daemon: bool = False) -> None:
        """Read what is new or changed among `paths`. What the time does not allow is in `left`; the next call goes on.
        In-process calls for the same repo coordinate via per-repo state so warm() and foreground lookups cooperate
        on disjoint batches without duplicate parsing or index.json races."""
        coord = _coord_for(self.repo)
        self._new: list = []
        self.left, self.gone = [], []
        wanted = set(paths)

        with coord.write_lock:
            self._load()

        stats: dict[str, tuple[int, int]] = {}
        for rel in paths:
            try:
                st = os.stat(self.repo / rel)
            except OSError:
                self.gone.append(rel)
                continue
            stats[rel] = (st.st_size, st.st_mtime_ns)

        missing = {row[2] for row in self.files.values() if row[2]} - self.texts.keys()
        lost = {c for c in missing if not (self.dir / c).is_file()}
        lost_paths = {p for p, row in self.files.items() if row[2] in lost}

        def needed_list() -> list[tuple[str, int, int]]:
            out = []
            for rel, (size, mtime) in stats.items():
                row = self.files.get(rel)
                if rel in lost_paths or row is None or row[0] != size or row[1] != mtime:
                    out.append((rel, size, mtime))
            return out

        todo = needed_list()
        dead_exists = any(p not in wanted for p in self.files) or bool(self.gone)
        if not todo:
            if dead_exists:
                with coord.write_lock:
                    with coord.state_lock:
                        busy = set(coord.in_flight)
                    self._merge_and_save({}, set(self.gone), wanted=wanted, in_flight=busy)
            return

        if time.time() > deadline:
            self.left = [rel for rel, _, _ in todo]
            return

        def one(item):
            rel, size, mtime = item
            if time.time() > deadline:
                return rel, size, mtime, None, "late"
            try:
                names = read_names(self.repo / rel, size)
            except OSError:
                return rel, size, mtime, None, "gone"
            return rel, size, mtime, names, "" if names is not None else "odd"

        pool = ThreadPoolExecutor(workers) if (workers > 1 and not daemon) else None
        try:
            while True:
                if time.time() > deadline:
                    break
                with coord.write_lock:
                    self._load()
                pending = needed_list()
                if not pending:
                    break
                with coord.state_lock:
                    batch = []
                    waiting_others = False
                    for item in pending:
                        if item[0] in coord.in_flight:
                            waiting_others = True
                            continue
                        coord.in_flight.add(item[0])
                        batch.append(item)
                        if len(batch) >= BATCH_SIZE:
                            break
                    if not batch:
                        if not waiting_others:
                            break
                        wait_s = deadline - time.time()
                        if wait_s <= 0:
                            break
                        coord.batch_done.wait(timeout=min(0.25, wait_s))
                        continue

                try:
                    if pool:
                        results = list(pool.map(one, batch, chunksize=max(1, min(16, len(batch) // max(1, workers)))))
                    elif daemon and workers > 1:
                        results = _map_daemon(one, batch, workers)
                    else:
                        results = [one(item) for item in batch]

                    parts, updated, removed_batch = [], {}, set(self.gone)
                    late_hit = False
                    for rel, size, mtime, names, why in results:
                        if why == "late":
                            late_hit = True
                        elif why == "gone":
                            if rel not in self.gone:
                                self.gone.append(rel)
                            removed_batch.add(rel)
                        elif why == "odd":
                            updated[rel] = [size, mtime, "", 0, 0]
                            lost_paths.discard(rel)
                        else:
                            parts.append((rel, size, mtime, names))
                            lost_paths.discard(rel)

                    if parts or updated or removed_batch:
                        with coord.write_lock:
                            if parts:
                                self._add_chunk(parts)
                                for rel, _, _, _ in parts:
                                    updated[rel] = self.files[rel]
                            with coord.state_lock:
                                busy = set(coord.in_flight) - {item[0] for item in batch}
                            self._merge_and_save(updated, removed_batch, wanted=wanted, in_flight=busy)
                    if late_hit:
                        break
                finally:
                    with coord.state_lock:
                        for item in batch:
                            coord.in_flight.discard(item[0])
                        coord.batch_done.notify_all()
        finally:
            if pool:
                pool.shutdown()

        with coord.write_lock:
            self._load()
            if any(p not in wanted for p in self.files) or self.gone:
                with coord.state_lock:
                    busy = set(coord.in_flight)
                self._merge_and_save({}, set(self.gone), wanted=wanted, in_flight=busy)
        self.left = [rel for rel, _, _ in needed_list()]

    # ---- asking
    def odd(self) -> list:
        return [p for p, row in self.files.items() if not row[2]]

    def search(self, groups: dict, exact: bool = False) -> tuple:
        """groups: {key: [spelling]} -> ({key: {path: [strings that hold a spelling]}}, paths whose names are lost).
        exact: the string is the spelling, or names it whole (/Script/Module.Name, Name_C, Default__Name, Name:Member)."""
        out: dict = {key: {} for key in groups}
        by_chunk: dict = {}
        for path, row in self.files.items():
            if row[2]:
                by_chunk.setdefault(row[2], []).append((row[3], row[4], path))
        lost = []
        every = {word.encode("utf-8") for words in groups.values() for word in words}
        if len(every) > MANY_WORDS:                    # most are in no asset, and most lines are in many: ask each line once
            lines: set = set()
            for name in by_chunk:
                lines.update((self._chunk(name) or b"").split(b"\n"))
            once = b"\n".join(lines)
            every = {w for w in every if w in once}
        for name, rows in by_chunk.items():
            text = self._chunk(name)
            if text is None:
                lost += [path for _, _, path in rows]
                continue
            rows.sort()
            starts = [r[0] for r in rows]
            for key, words in groups.items():
                found = out[key]
                for word in words:
                    w = word.encode("utf-8")
                    at = text.find(w) if w in every else -1
                    while at >= 0:
                        a, b = text.rfind(b"\n", 0, at) + 1, text.find(b"\n", at)
                        line = text[a:b]
                        if not exact or whole(line, w):
                            start, length, path = rows[bisect_right(starts, at) - 1]
                            if start <= at < start + length:             # else: text of a file that has changed since
                                found.setdefault(path, set()).add(line)
                        at = text.find(w, b)
        return {key: {p: sorted(s.decode("utf-8", "replace") for s in v) for p, v in hits.items()}
                for key, hits in out.items()}, lost


def whole(line: bytes, word: bytes) -> bool:
    """`word` stands in `line` as a whole name; a generated `_C` and `Default__` count as part of it."""
    return re.search(rb"(?:(?<![A-Za-z0-9_])|(?<=Default__)|(?<=SKEL_)|(?<=REINST_))" + re.escape(word) + rb"(?:_C)?(?![A-Za-z0-9_])", line) is not None


# ------------------------------------------------------------------ command line
def add_parser(sub) -> None:
    p = sub.add_parser("index", help="build or refresh the Unreal asset header index")
    p.add_argument("what", nargs="?", default="assets", choices=("assets",), help="what to index (default: assets)")
    p.add_argument("--rebuild", action="store_true", help="discard the existing index and scan every asset again")
    p.add_argument("--repo", default=".")


def run(args) -> int:
    from . import refs
    repo = folder.find_root(args.repo)
    started = time.monotonic()
    idx = Index(repo)
    if args.rebuild:
        try:
            (idx.dir / "index.json").unlink()
        except OSError:
            pass
        idx = Index(repo)
    packages = [p for p in refs._files(repo) if p.lower().endswith(PACKAGE_EXTS) and refs.is_asset(p)]
    if not packages:
        say(t("index.none", repo))
        return 0
    idx.update(packages, time.time() + 600.0)
    elapsed = time.monotonic() - started
    say(t("index.done", len(packages) - len(idx.left) - len(idx.gone), len(packages), len(idx.odd()), len(idx.left), elapsed))
    return 0
