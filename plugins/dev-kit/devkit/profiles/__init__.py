"""Engine profiles: optional knowledge of one engine's layout. Detected from the tracked files; `profile` in the
settings can force one or turn them off ("none")."""
from __future__ import annotations

import os
import re

from . import godot, unity, unreal

PROFILES = {"unreal": unreal, "unity": unity, "godot": godot}


def detect(files: list[str]) -> str | None:
    for name, mod in PROFILES.items():
        if mod.detect(files):
            return name
    return None


def active(cfg: dict, files: list[str]):
    """The profile module in use, or None."""
    want = cfg.get("profile") or "auto"
    if want == "none":
        return None
    if want in PROFILES:
        return PROFILES[want]
    name = detect(files)
    return PROFILES.get(name) if name else None


def debug_pattern(profile) -> re.Pattern | None:
    return re.compile(profile.DEBUG) if profile is not None and getattr(profile, "DEBUG", "") else None


def root_files(files: list[str], ext: str) -> list[str]:
    return sorted((f for f in files if f.lower().endswith(ext) and f.count("/") <= 1), key=len)


__all__ = ["PROFILES", "detect", "active", "debug_pattern", "root_files", "os"]
