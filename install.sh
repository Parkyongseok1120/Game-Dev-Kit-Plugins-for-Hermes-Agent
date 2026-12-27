#!/usr/bin/env bash
# Hermes Game Dev-Kit Plugins Installer (macOS / Linux)
# One-liner:
#   curl -fsSL https://raw.githubusercontent.com/Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent/main/install.sh | bash
# Options:
#   --plugins calculator,fresh-facts,dev-kit[,unreal-autoindex]
#   --hermes-home PATH   --repo OWNER/REPO   --ref BRANCH_OR_TAG   --restart yes|no   --quiet
#   --lang ko|en           language of the dev-kit skills and messages (default: HERMES_PLUGINS_LANG, else the locale)
#   --lock-skills yes|no   stop Hermes from rewriting the dev-kit skills on its own (default: leave as is)
#   --checkpoints yes|no   set Hermes built-in checkpoints.enabled (default: leave as is)
set -euo pipefail

REPO="${HERMES_PLUGINS_REPO:-Parkyongseok1120/Game-Dev-Kit-Plugins-for-Hermes-Agent}"
REF="${HERMES_PLUGINS_REF:-main}"
HERMES_HOME_ARG="${HERMES_HOME:-$HOME/.hermes}"
PLUGINS_ARG="${HERMES_PLUGINS_SELECT:-calculator,fresh-facts,dev-kit}"
RESTART="no"
LOCK_SKILLS=""
CHECKPOINTS=""
QUIET=0
LANG_ARG="${HERMES_PLUGINS_LANG:-}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --plugins) PLUGINS_ARG="$2"; shift 2 ;;
    --hermes-home) HERMES_HOME_ARG="$2"; shift 2 ;;
    --repo) REPO="$2"; shift 2 ;;
    --ref) REF="$2"; shift 2 ;;
    --restart) RESTART="$2"; shift 2 ;;
    --lang) LANG_ARG="${2:-}"; shift 2 ;;
    --lock-skills)
      LOCK_SKILLS="${2:-}"
      [[ "$LOCK_SKILLS" == "yes" || "$LOCK_SKILLS" == "no" ]] || { echo "--lock-skills takes yes or no" >&2; exit 1; }
      shift 2 ;;
    --checkpoints)
      CHECKPOINTS="${2:-}"
      [[ "$CHECKPOINTS" == "yes" || "$CHECKPOINTS" == "no" ]] || { echo "--checkpoints takes yes or no" >&2; exit 1; }
      shift 2 ;;
    --quiet|-q) QUIET=1; shift ;;
    -h|--help)
      echo "Usage: install.sh [--plugins calculator,fresh-facts,dev-kit] [--hermes-home PATH] [--restart yes|no] [--lang ko|en] [--lock-skills yes|no] [--checkpoints yes|no] [--quiet]"
      exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

if [[ -z "$LANG_ARG" ]]; then
  case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in ko*|KO*) LANG_ARG=ko ;; *) LANG_ARG=en ;; esac
fi
[[ "$LANG_ARG" == "ko" || "$LANG_ARG" == "en" ]] || { echo "--lang takes ko or en" >&2; exit 1; }

CFG="$HERMES_HOME_ARG/config.yaml"
# hermes must act on the same home as this script, not on the default one
export HERMES_HOME="$HERMES_HOME_ARG"
HERMES_BIN="$(command -v hermes || true)"
if [[ -z "$HERMES_BIN" && -x "$HERMES_HOME_ARG/bin/hermes" ]]; then
  HERMES_BIN="$HERMES_HOME_ARG/bin/hermes"
fi
if [[ ! -f "$CFG" ]]; then
  echo "Error: Hermes config not found at $CFG. Install and run Hermes once first." >&2
  exit 1
fi
if [[ -z "$HERMES_BIN" ]]; then
  echo "Error: hermes CLI not found in PATH or $HERMES_HOME_ARG/bin/hermes." >&2
  exit 1
fi

if [[ "$PLUGINS_ARG" == "all" ]]; then
  SELECTED=(calculator fresh-facts dev-kit unreal-autoindex)
else
  IFS=', ' read -r -a SELECTED <<< "$PLUGINS_ARG"
fi

SCRIPT_DIR=""
if [[ -n "${BASH_SOURCE[0]:-}" && -f "${BASH_SOURCE[0]}" ]]; then
  SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
fi

TMP_DIR=""
cleanup() { if [[ -n "$TMP_DIR" && -d "$TMP_DIR" ]]; then rm -rf "$TMP_DIR"; fi; }
trap cleanup EXIT

if [[ -n "$SCRIPT_DIR" && -d "$SCRIPT_DIR/plugins" ]]; then
  SRC_PLUGINS="$SCRIPT_DIR/plugins"
  SRC_SKILLS="$SCRIPT_DIR/skills"
else
  TMP_DIR="$(mktemp -d)"
  if [[ "$REF" =~ ^v[0-9] ]]; then
    URL="https://github.com/$REPO/archive/refs/tags/$REF.tar.gz"
  else
    URL="https://github.com/$REPO/archive/refs/heads/$REF.tar.gz"
  fi
  echo "Downloading $URL..."
  curl -fsSL "$URL" | tar -xz -C "$TMP_DIR"
  TOP_DIR="$(find "$TMP_DIR" -mindepth 1 -maxdepth 1 -type d | head -n 1)"
  SRC_PLUGINS="$TOP_DIR/plugins"
  SRC_SKILLS="$TOP_DIR/skills"
fi

TS="$(date +%Y%m%d-%H%M%S)"
BACKUP="$HERMES_HOME_ARG/backups/plugin-installer-$TS"
N=2
while [[ -e "$BACKUP" ]]; do      # two runs in one second: never write over the earlier backup
  BACKUP="$HERMES_HOME_ARG/backups/plugin-installer-$TS-$N"; N=$((N + 1))
done
mkdir -p "$BACKUP/plugins" "$HERMES_HOME_ARG/plugins"
cp "$CFG" "$BACKUP/"
echo "Backup: $BACKUP"

for p in "${SELECTED[@]}"; do
  [[ -z "$p" ]] && continue
  if [[ ! -f "$SRC_PLUGINS/$p/plugin.yaml" ]]; then
    echo "Error: plugin not found in source: $p" >&2
    exit 1
  fi
  DST="$HERMES_HOME_ARG/plugins/$p"
  if [[ -d "$DST" ]]; then
    cp -R "$DST" "$BACKUP/plugins/$p"
    rm -rf "$DST"
  fi
  cp -R "$SRC_PLUGINS/$p" "$DST"
  find "$DST" -type d -name "__pycache__" -exec rm -rf {} + 2>/dev/null || true
  echo "Installed plugin: $p"
  if [[ "$p" == "dev-kit" || "$p" == "fresh-facts" || "$p" == "unreal-autoindex" ]]; then
    printf '%s' "$LANG_ARG" > "$DST/installed_lang"      # plugins speak this language (their own setting still wins)
  fi
  SHARED="$HERMES_HOME_ARG/toolkit/hcalc.py"
  if [[ "$p" == "calculator" && -f "$SHARED" ]]; then    # the calculator prefers this shared copy: an old one would stay in use
    mkdir -p "$BACKUP/toolkit"
    cp "$SHARED" "$BACKUP/toolkit/hcalc.py"
    cp "$DST/hcalc.py" "$SHARED"
    echo "Updated the shared calculator: $SHARED"
  fi
done

for p in "${SELECTED[@]}"; do
  if [[ "$p" == "dev-kit" ]]; then
    for skill in bug-verdict code-review dev-plan plan-preview; do
      if [[ -d "$SRC_SKILLS/$skill" ]]; then
        mkdir -p "$HERMES_HOME_ARG/skills/$skill"
        cp -R "$SRC_SKILLS/$skill/." "$HERMES_HOME_ARG/skills/$skill/"
        if [[ "$LANG_ARG" == "en" && -f "$SRC_SKILLS/$skill/SKILL.en.md" ]]; then
          cp "$SRC_SKILLS/$skill/SKILL.en.md" "$HERMES_HOME_ARG/skills/$skill/SKILL.md"
        fi
        rm -f "$HERMES_HOME_ARG/skills/$skill/SOUL-addition.md" "$HERMES_HOME_ARG/skills/$skill/SKILL.en.md"
        echo "Installed skill: $skill"
      fi
    done
    SOUL="$HERMES_HOME_ARG/SOUL.md"
    ADD_FILE="$SRC_SKILLS/bug-verdict/SOUL-addition.md"
    if [[ -f "$SOUL" && -f "$ADD_FILE" ]]; then
      ADD_LINE="$(cat "$ADD_FILE")"
      if grep -qF -- "$ADD_LINE" "$SOUL"; then
        :
      elif grep -q "JUDGE WORK BY EVIDENCE, NOT BY REPORTS." "$SOUL"; then
        cp "$SOUL" "$BACKUP/SOUL.md"
        grep -vF "JUDGE WORK BY EVIDENCE, NOT BY REPORTS." "$SOUL" > "$SOUL.tmp" && printf "\n%s\n" "$ADD_LINE" >> "$SOUL.tmp" && mv "$SOUL.tmp" "$SOUL"
        echo "Updated the SOUL.md verdict rule to the new wording"
      else
        cp "$SOUL" "$BACKUP/SOUL.md"
        printf "\n\n%s\n" "$ADD_LINE" >> "$SOUL"
        echo "Updated SOUL.md with evidence-based verdict rule"
      fi
    fi
  fi
done

for p in "${SELECTED[@]}"; do
  [[ -z "$p" ]] && continue
  "$HERMES_BIN" plugins enable "$p" </dev/null || true
done

if [[ -n "$CHECKPOINTS" ]]; then
  CP_VAL="false"; [[ "$CHECKPOINTS" == "yes" ]] && CP_VAL="true"
  if "$HERMES_BIN" config set checkpoints.enabled "$CP_VAL" </dev/null >/dev/null 2>&1; then
    echo "Set checkpoints.enabled = $CP_VAL"
  else
    echo "Warning: could not set checkpoints.enabled = $CP_VAL" >&2
  fi
fi

if [[ -n "$LOCK_SKILLS" && " ${SELECTED[*]} " == *" dev-kit "* ]]; then
  VERB="lock"; [[ "$LOCK_SKILLS" == "no" ]] && VERB="unlock"
  for skill in bug-verdict code-review dev-plan plan-preview; do
    if "$HERMES_BIN" curator "$VERB" "$skill" </dev/null >/dev/null 2>&1; then
      echo "Skill ${VERB}ed: $skill"
    else
      echo "Warning: could not $VERB skill $skill (an old Hermes has no skill lock; update it and run this again)" >&2
    fi
  done
fi

if [[ "$RESTART" == "yes" ]]; then
  "$HERMES_BIN" gateway restart </dev/null || echo "Note: restart Hermes gateway manually to apply plugins."
else
  echo "Done! Restart Hermes gateway ('hermes gateway restart') to load the new plugins."
fi
