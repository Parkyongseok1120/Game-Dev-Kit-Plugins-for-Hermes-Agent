#!/usr/bin/env bash
# Hermes Game Dev-Kit Plugins Uninstaller (macOS / Linux)
# Options:
#   --plugins calculator,fresh-facts,dev-kit,unreal-autoindex
#   --hermes-home PATH   --restart yes|no   --lang ko|en
set -euo pipefail

HERMES_HOME_ARG="${HERMES_HOME:-$HOME/.hermes}"
PLUGINS_ARG="calculator,fresh-facts,dev-kit,unreal-autoindex"
RESTART="no"
LANG_ARG="${HERMES_PLUGINS_LANG:-}"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --plugins) PLUGINS_ARG="$2"; shift 2 ;;
    --hermes-home) HERMES_HOME_ARG="$2"; shift 2 ;;
    --restart) RESTART="$2"; shift 2 ;;
    --lang) LANG_ARG="${2:-}"; shift 2 ;;
    -h|--help)
      echo "Usage: uninstall.sh [--plugins calculator,fresh-facts,dev-kit,unreal-autoindex] [--hermes-home PATH] [--restart yes|no] [--lang ko|en]"
      exit 0 ;;
    *) echo "Unknown option: $1" >&2; exit 1 ;;
  esac
done

if [[ -z "$LANG_ARG" ]]; then
  case "${LC_ALL:-${LC_MESSAGES:-${LANG:-}}}" in ko*|KO*) LANG_ARG=ko ;; *) LANG_ARG=en ;; esac
fi
[[ "$LANG_ARG" == "ko" || "$LANG_ARG" == "en" ]] || { echo "--lang takes ko or en" >&2; exit 1; }
say() { if [[ "$LANG_ARG" == "ko" ]]; then echo "$1"; else echo "$2"; fi; }

# hermes must act on the same home as this script, not on the default one
export HERMES_HOME="$HERMES_HOME_ARG"
HERMES_BIN="$(command -v hermes || true)"
if [[ -z "$HERMES_BIN" && -x "$HERMES_HOME_ARG/bin/hermes" ]]; then
  HERMES_BIN="$HERMES_HOME_ARG/bin/hermes"
fi

IFS=', ' read -r -a SELECTED <<< "$PLUGINS_ARG"
TS="$(date +%Y%m%d-%H%M%S)"
BACKUP="$HERMES_HOME_ARG/backups/plugin-uninstaller-$TS"
N=2
while [[ -e "$BACKUP" ]]; do      # two runs in one second: never write over the earlier backup
  BACKUP="$HERMES_HOME_ARG/backups/plugin-uninstaller-$TS-$N"; N=$((N + 1))
done
mkdir -p "$BACKUP/plugins"
[[ -f "$HERMES_HOME_ARG/config.yaml" ]] && cp "$HERMES_HOME_ARG/config.yaml" "$BACKUP/"

for p in "${SELECTED[@]}"; do
  [[ -z "$p" ]] && continue
  if [[ "$p" == "unreal-autoindex" && -n "$HERMES_BIN" && -d "$HERMES_HOME_ARG/plugins/unreal-autoindex" ]]; then
    "$HERMES_BIN" unreal remove </dev/null || true
  fi
  [[ -n "$HERMES_BIN" ]] && "$HERMES_BIN" plugins disable "$p" </dev/null || true
  if [[ -d "$HERMES_HOME_ARG/plugins/$p" ]]; then
    cp -R "$HERMES_HOME_ARG/plugins/$p" "$BACKUP/plugins/$p"
    rm -rf "$HERMES_HOME_ARG/plugins/$p"
    say "플러그인 제거됨: $p" "Removed plugin: $p"
  fi
  if [[ "$p" == "dev-kit" ]]; then
    for skill in bug-verdict code-review dev-plan plan-preview; do
      if [[ -d "$HERMES_HOME_ARG/skills/$skill" ]]; then
        # a leftover lock record would lock any later skill of the same name
        if [[ -n "$HERMES_BIN" ]] && grep -Eq '"locked": *true' "$HERMES_HOME_ARG/skills/.usage.json" 2>/dev/null; then
          "$HERMES_BIN" curator unlock "$skill" </dev/null >/dev/null 2>&1 || true
        fi
        mkdir -p "$BACKUP/skills"
        cp -R "$HERMES_HOME_ARG/skills/$skill" "$BACKUP/skills/$skill"
        rm -rf "$HERMES_HOME_ARG/skills/$skill"
        say "스킬 제거됨: $skill" "Removed skill: $skill"
      fi
    done
  fi
done

if [[ "$RESTART" == "yes" && -n "$HERMES_BIN" ]]; then
  "$HERMES_BIN" gateway restart </dev/null || true
fi
say "제거 완료. 백업 위치: $BACKUP" "Uninstall complete. Backup saved to $BACKUP"
