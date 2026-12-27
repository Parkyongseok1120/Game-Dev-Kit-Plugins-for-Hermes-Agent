"""Godot: project.godot at the top, GDScript (.gd), scenes (.tscn)."""
from __future__ import annotations

NAME = "Godot"
DEBUG = r"^\s*(?:print|prints|printt|print_debug|breakpoint)\b"
CHECK_INCLUDES = True
ENTRY_HINTS = ("project.godot", "*.tscn")
SURFACE = (
    (r"@export\w*", "prof.godot.export"),
    (r"^\s*signal\s+\w+", "prof.godot.signal"),
    (r"^\s*class_name\s+\w+", "prof.godot.class"),
    (r"@rpc\b", "prof.godot.rpc"),
)


def detect(files: list[str]) -> bool:
    return any(f.endswith("project.godot") and f.count("/") <= 1 for f in files)


def commands(files: list[str], cfg: dict) -> dict:
    if any("addons/gut/" in f for f in files):
        return {"test": "godot --headless -s addons/gut/gut_cmdln.gd -gexit"}
    from ..msg import t
    return {"note": t("prof.godot.note")}
