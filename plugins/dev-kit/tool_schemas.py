"""JSON tool schemas exposed by the dev-kit Hermes plugin."""
from __future__ import annotations

DEV_STATUS = {
    "name": "dev_status",
    "description": (
        "Facts about the current development work, from scripts (not guesses): the task in progress and its "
        "completion criteria, the last build/test run, the plan in use, and what the commit gate would report if all "
        "current changes were committed now (weakened tests, conflict markers, secrets, files the task names but "
        "the change does not touch, ...). Read-only. Call it before committing and before saying work is done."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Absolute path of the project folder (git not required). Omit for the session folder."},
            "gate": {"type": "boolean", "description": "Include the gate preview of the current changes (default true)."},
        },
    },
}

REPO_MAP = {
    "name": "repo_map",
    "description": (
        "The structure of the current project, extracted by scripts from the HEAD commit, or from the files themselves "
        "when the folder is not a git repository (an approximation "
        "from regular expressions, not a compiler): languages and sizes, build files and entry points, modules and "
        "the dependencies between them, dependency cycles, hub files, files that change often or together, top-level "
        "definitions, where the tests are, the build/test commands. view=overview (at most 120 lines) first; "
        "focus=<file|module|folder> for one part: what it uses, what uses it, what changes with it, "
        "related tests. view=module lists modules and the links between them (default limit 40). view=cycles (default 30) "
        "and view=hotspots (default 25 per section) return top entries; pass limit to adjust. Read-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "focus": {"type": "string", "description": "A file, module or folder of the repository: show that part only."},
            "view": {"type": "string", "enum": ["overview", "module", "cycles", "hotspots"],
                     "description": "Default overview (or the focus when focus is given)."},
            "limit": {"type": "integer", "description": "Max items per section for hotspots (default 25), cycles (default 30), or module (default 40)."},
            "repo": {"type": "string", "description": "Absolute path of the project folder (git not required). Omit for the session folder."},
        },
    },
}

CODE_IMPACT = {
    "name": "code_impact",
    "description": (
        "Before changing a symbol (function, type, field, RPC ...) or a file: every place to look at, as file:line. "
        "Definitions and declarations, uses in code and in tests apart (hits in comments and strings left out), the "
        "files that include or import the defining files, files that changed together with them, marks that make it "
        "visible to other code, the engine, the editor or the network (exported, public header, virtual, serialized, "
        "Unreal UPROPERTY/UFUNCTION replication and RPC, Unity SerializeField, Godot @export), and related tests. "
        "Before a plan that removes several files or types: remove=[all of them] in one call gives what outside the list "
        "still uses them, the assets that use them (Unreal .uasset/.umap, Unity .prefab/.unity/.asset via .meta GUID, "
        "Godot .tscn/.tres/project.godot), suspected reflection/string loads, and an order of removal in which every build in between passes. Read-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "target": {"type": "string", "description": "A symbol (Name, Class::Name, Type.Name) or a tracked file path. Use this or remove."},
            "remove": {"type": "array", "items": {"type": "string"},
                       "description": "Everything that is to be removed together: file paths, folders or type names. Use this or target."},
            "limit": {"type": "integer", "description": "Most place lines to list; past that, counts per file. Default 35."},
            "repo": {"type": "string", "description": "Absolute path of the project folder (git not required). Omit for the session folder."},
        },
    },
}

SYMBOL_REFS = {
    "name": "symbol_refs",
    "description": (
        "Every place a name is referred to, so that 'unused', 'never called' and 'nothing references it' are checked, "
        "not guessed: definitions, uses in code and in tests (comments and strings left out), lines that include or import "
        "a file, and engine assets and data files (.uasset/.umap, Unity .prefab/.unity/.asset via .meta GUID, Godot "
        ".tscn/.tres/project.godot, json/ini/yaml). Several names in `targets` cost about as much as one and give one line each: use that instead of "
        "a loop or a script of your own. Give a folder or file as target to see what outside it uses the definitions "
        "inside (before deleting a Legacy folder). Ends with a conclusion. The result is recorded for review check. Read-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "target": {"type": "string", "description": "A symbol (Name, Class::Name), the name of a header or script (Name, Name.h), or a folder/file path inside the repository. Lists every place."},
            "targets": {"type": "array", "items": {"type": "string"},
                        "description": "Several symbols or paths at once (up to 40): one line per name. Use this or target."},
            "assets": {"type": "boolean", "description": "Also search asset and data files (default true)."},
            "full_assets": {"type": "boolean", "description": "Rarely needed. Default false, which already finds every Unreal asset "
                            "that uses a class, struct or enum. true also looks for text inside string values and HLSL; takes a minute."},
            "limit": {"type": "integer", "description": "Most lines per group for one target. Default 40."},
            "repo": {"type": "string", "description": "Absolute path of the project folder (git not required). Omit for the session folder."},
        },
    },
}

SHARED_STATE = {
    "name": "shared_state",
    "description": (
        "Who reads and who writes one variable, function by function: a table of file/function, reads, writes by kind "
        "(assign, increase, decrease, mutating call, by reference) with line numbers, and a note when two or more "
        "functions do the same kind of write (a timer decremented in two places, a counter two systems both reset). "
        "Call it for every member or global that more than one system touches before judging state-machine or timing "
        "code. The result is recorded for review check. Read-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "name": {"type": "string", "description": "The variable (Name or Class::Name)."},
            "where": {"type": "string", "description": "A file or folder to limit the search. Omit for the whole repository."},
            "repo": {"type": "string", "description": "Absolute path of the project folder (git not required). Omit for the session folder."},
        },
        "required": ["name"],
    },
}

UE_LOG_TAIL = {
    "name": "ue_log_tail",
    "description": (
        "Read-only compact extractor for Unreal Engine Saved/Logs/*.log and Saved/Crashes/*/CrashContext.runtime-xml. "
        "Reads only the tail of large logs (up to 512 KiB) and pulls Fatal error, Assertion failed, Ensure condition "
        "failed, ErrorMessage, and key callstack frames in ~25 lines so multi-MB logs never blow up context."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Unreal project folder, Saved/ folder, or specific .log / CrashContext.runtime-xml file. Omit for the session folder."},
            "lines": {"type": "integer", "description": "Max error lines to extract (default 25, max 60)."},
        },
    },
}

PLAN_CHECK = {
    "name": "plan_check",
    "description": (
        "Create or check a plan against the repository. With action='new' and title, creates a plan file in ~/.dev-kit "
        "without running a terminal command (avoids git checkpoint delays). With action='check' (default): pass `plan` "
        "(label or path) for the full 8-section dev-plan check, or pass `draft` (inline plan text) for a fast check of "
        "files, line quotes, unused/asset-referenced deletions, and removal build order without needing a saved file. "
        "ok=false means the plan must be fixed before coding or replying."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "action": {"type": "string", "enum": ["check", "new", "draft"],
                       "description": "Default check. Use new with title to create a plan file; use check/draft with draft text for inline validation."},
            "plan": {"type": "string", "description": "The plan's label (as plan new printed it) or the path of its file (for action=check)."},
            "title": {"type": "string", "description": "Task ID or plan title (for action=new)."},
            "draft": {"type": "string", "description": "Inline plan text to verify without saving a file or filling all 8 sections."},
            "text": {"type": "string", "description": "Alias for draft when action='draft'."},
            "repo": {"type": "string", "description": "Absolute path of the project folder (git not required). Omit for the session folder."},
        },
    },
}

UNITY_LOG_TAIL = {
    "name": "unity_log_tail",
    "description": (
        "Read-only compact extractor for Unity Editor.log, Player.log, crash stack traces, and Unity Test Framework "
        "NUnit 3 XML results (`-testResults *.xml`). Reads only the tail (512 KiB) of large logs and pulls CS compile "
        "errors, exceptions, crash frames, and failed test messages in ~25 lines."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "path": {"type": "string", "description": "Optional specific .log or NUnit .xml file, or folder. Omit for the OS default Unity Editor.log."},
            "lines": {"type": "integer", "description": "Max error lines to extract (default 25, max 60)."},
        },
    },
}

UNITY_API_LOOKUP = {
    "name": "unity_api_lookup",
    "description": (
        "Lightweight local lookup for Unity Engine C# APIs and installed project packages (no server/daemon). "
        "Searches the installed Unity Editor's XML docs (`Editor/Data/Managed/UnityEngine/*.xml`, `UnityEditor.xml`) "
        "and the project's `Library/PackageCache` / `Packages` C# sources to verify exact Unity 6 / package signatures "
        "(e.g. `FindFirstObjectByType`, `Rigidbody2D.linearVelocity`, `CinemachineCamera`, `UniTask`, `Addressables`). Read-only."
    ),
    "parameters": {
        "type": "object",
        "properties": {
            "query": {"type": "string", "description": "Class, method, or Owner.Member name (e.g. 'FindFirstObjectByType', 'Rigidbody2D.linearVelocity', 'CinemachineCamera')."},
            "scope": {"type": "string", "enum": ["all", "engine", "packages"], "description": "Default all."},
            "limit": {"type": "integer", "description": "Max results per source (default 10, max 30)."},
            "repo": {"type": "string", "description": "Absolute path of the Unity repo/project folder. Omit for the session folder."},
        },
        "required": ["query"],
    },
}
