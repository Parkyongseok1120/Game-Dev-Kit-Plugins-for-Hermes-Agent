"""Unity: Assets/ and ProjectSettings/ at the top, assembly definitions (*.asmdef)."""
from __future__ import annotations

NAME = "Unity"
DEBUG = r"\bDebug\.(?:Log|LogWarning|LogFormat|DrawLine|DrawRay|Break)\s*\("
CHECK_INCLUDES = True
ENTRY_HINTS = ("ProjectSettings/ProjectVersion.txt", "Assets/**/*.asmdef", "Packages/manifest.json")
SURFACE = (
    (r"\[\s*SerializeField\b", "인스펙터에 저장되는 필드 ([SerializeField])"),
    (r"\[\s*(?:Serializable|System\.Serializable)\b", "직렬화되는 타입 ([Serializable])"),
    (r"\bpublic\s+(?!class|struct|interface|enum|static\s+class)[\w<>\[\],. ]+\s+\w+\s*[;=]", "인스펙터에 보이는 public 필드"),
    (r"\[\s*(?:ServerRpc|ClientRpc|Rpc|Command|SyncVar)\b", "네트워크 RPC·동기화 표시"),
)


def detect(files: list[str]) -> bool:
    return any(f == "ProjectSettings/ProjectVersion.txt" for f in files) or (
        any(f.startswith("Assets/") for f in files) and any(f.startswith("ProjectSettings/") for f in files))


def commands(files: list[str], cfg: dict) -> dict:
    return {"note": "유니티 프로젝트다. 테스트는 Unity -batchmode -runTests 명령을 PC의 에디터 경로와 함께 설정에 적는다."}
