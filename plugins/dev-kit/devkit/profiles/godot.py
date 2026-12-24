"""Godot: project.godot at the top, GDScript (.gd), scenes (.tscn)."""
from __future__ import annotations

NAME = "Godot"
DEBUG = r"^\s*(?:print|prints|printt|print_debug|breakpoint)\b"
CHECK_INCLUDES = True
ENTRY_HINTS = ("project.godot", "*.tscn")
SURFACE = (
    (r"@export\w*", "인스펙터에 보이는 속성 (@export)"),
    (r"^\s*signal\s+\w+", "시그널 (signal)"),
    (r"^\s*class_name\s+\w+", "전역 클래스 이름 (class_name)"),
    (r"@rpc\b", "네트워크 RPC (@rpc)"),
)


def detect(files: list[str]) -> bool:
    return any(f.endswith("project.godot") and f.count("/") <= 1 for f in files)


def commands(files: list[str], cfg: dict) -> dict:
    if any("addons/gut/" in f for f in files):
        return {"test": "godot --headless -s addons/gut/gut_cmdln.gd -gexit"}
    return {"note": "고도 프로젝트다. 테스트 명령(GUT, GdUnit 등)을 설정에 적는다."}
