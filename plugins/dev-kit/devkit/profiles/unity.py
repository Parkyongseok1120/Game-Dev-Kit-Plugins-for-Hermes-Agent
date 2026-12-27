"""Unity: Assets/ and ProjectSettings/ at the top, assembly definitions (*.asmdef)."""
from __future__ import annotations

NAME = "Unity"
DEBUG = r"\bDebug\.(?:Log|LogWarning|LogFormat|DrawLine|DrawRay|Break)\s*\("
CHECK_INCLUDES = True
ENTRY_HINTS = ("ProjectSettings/ProjectVersion.txt", "Assets/**/*.asmdef", "Packages/manifest.json")
SURFACE = (
    (r"\[\s*SerializeField\b", "prof.unity.serfield"),
    (r"\[\s*(?:Serializable|System\.Serializable)\b", "prof.unity.sertype"),
    (r"\bpublic\s+(?!class|struct|interface|enum|static\s+class)[\w<>\[\],. ]+\s+\w+\s*[;=]", "prof.unity.pubfield"),
    (r"\[\s*(?:ServerRpc|ClientRpc|Rpc|Command|SyncVar)\b", "prof.unity.rpc"),
)


def detect(files: list[str]) -> bool:
    return any(f == "ProjectSettings/ProjectVersion.txt" for f in files) or (
        any(f.startswith("Assets/") for f in files) and any(f.startswith("ProjectSettings/") for f in files))


def commands(files: list[str], cfg: dict) -> dict:
    from ..msg import t
    return {"note": t("prof.unity.note")}
