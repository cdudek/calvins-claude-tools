#!/usr/bin/env bash
# Owner wizard for one owner-action or credential item. Run it yourself, in a terminal:
#   bash changes/<slug>/wizards/<item-id>.sh
# Secrets are typed hidden, never echoed, never written to a log, never seen by Claude.
# Safe to run again: each stage checks first and skips what is already done.
# The agent that writes this file copies .factory/wizard.sh, fills ITEM and CLOSE, edits only below STAGES, then runs `bash -n` (and `shellcheck` when installed). It never runs the script.
set -euo pipefail
case $- in *x*) set +x ;; esac # tracing would print secrets
umask 077

ITEM="<item-id>"
CLOSE="python3 .factory/task-step.py resolve changes/<slug>/plan.md ${ITEM} --approved <sha>" # the exact command that closes the item
TTY_IN="${WIZARD_TTY:-/dev/tty}"                                                              # prompts read here, so a piped secret never answers a question
STAGES=0
DONE=""

die() { printf '\n%s\n' "$*" >&2; exit 1; }

# check "what" "command that must succeed" "one copy-paste fix": a failed check prints the fix and stops before any stage runs.
FAILED=0
check() {
  if ! bash -c "$2" >/dev/null 2>&1; then
    printf 'MISSING: %s\n  fix: %s\n' "$1" "$3" >&2
    FAILED=1
  fi
}
preflight_done() { [ "$FAILED" -eq 0 ] || die "Fix the lines above, then run this script again."; }

stage() {
  STAGES=$((STAGES + 1))
  printf '\n== Stage %s: %s ==\n' "$STAGES" "$1"
  DONE="${DONE}${STAGES}. $1"$'\n'
}

# already "what" CMD...: true (and says so) when CMD succeeds quietly, so the stage can be skipped.
already() {
  local what="$1"
  shift
  if "$@" >/dev/null 2>&1; then
    printf 'already done: %s\n' "$what"
    return 0
  fi
  return 1
}

open_url() {
  printf 'Open: %s\n' "$1"
  if command -v open >/dev/null 2>&1; then open "$1" || true
  elif command -v xdg-open >/dev/null 2>&1; then xdg-open "$1" >/dev/null 2>&1 || true
  fi
}

# ask VAR "prompt": a visible answer.
ask() {
  local __v
  IFS= read -r -p "$2 " __v <"$TTY_IN" || die "No answer read."
  printf -v "$1" '%s' "$__v"
}

# ask_secret VAR "prompt": hidden, never echoed, never logged.
ask_secret() {
  local __v
  IFS= read -r -s -p "$2 " __v <"$TTY_IN" || die "No answer read."
  printf '\n'
  [ -n "$__v" ] || die "An empty value is not accepted."
  printf -v "$1" '%s' "$__v"
}

confirm() {
  local a
  IFS= read -r -p "$1 [y/N] " a <"$TTY_IN" || return 1
  case "$a" in y | Y | yes | YES) return 0 ;; *) return 1 ;; esac
}

# run CMD...: shows the command, asks, runs it. A no stops the wizard; run it again later.
run() {
  printf '  $'
  printf ' %q' "$@"
  printf '\n'
  confirm "Run this?" || die "Stopped. Run the script again when ready; finished stages are skipped."
  "$@"
}

# write_env FILE KEY VAR: set KEY to the value of $VAR in a git-ignored env file (replace the line or append it). Refuses a tracked or unignored file.
write_env() {
  local file="$1" key="$2" var="$3" dir tmp
  dir="$(dirname "$file")"
  if git -C "$dir" ls-files --error-unmatch -- "$(basename "$file")" >/dev/null 2>&1; then
    die "$file is tracked by git: a secret never goes into a tracked file."
  fi
  git -C "$dir" check-ignore -q -- "$(basename "$file")" || die "$file is not git-ignored: add it to .gitignore first."
  [ -f "$file" ] || : >"$file"
  tmp="$(mktemp "$file.XXXXXX")"
  VALUE="${!var}" awk -v k="$key" 'BEGIN { v = ENVIRON["VALUE"] } index($0, k "=") == 1 { print k "=" v; seen = 1; next } { print } END { if (!seen) print k "=" v }' "$file" >"$tmp"
  chmod 600 "$tmp"
  mv "$tmp" "$file"
  printf 'wrote %s to %s\n' "$key" "$file"
}

# set_secret CMD...: pipe the value in, never put it in an argument:  printf %s "$TOKEN" | set_secret gcloud secrets versions add NAME --data-file=-
set_secret() {
  printf '  (value from stdin) $'
  printf ' %q' "$@"
  printf '\n'
  confirm "Send the value with this command?" || die "Stopped. Run the script again when ready; finished stages are skipped."
  "$@"
}

finish() {
  printf '\nDone:\n%s\nClose the item with:\n  %s\n' "$DONE" "$CLOSE"
}

# ---- STAGES ----
# Preflight first: one check per tool or login, each with its one copy-paste fix.
#   check "gh is signed in" "gh auth status" "gh auth login"
#   check "terraform is installed" "command -v terraform" "brew install terraform"
preflight_done

# One stage per human step, in order, each idempotent. Example:
#   stage "Register the app"
#   open_url "https://example.com/apps/new"
#   ask CLIENT_ID "Paste the client id:"
#   ask_secret CLIENT_SECRET "Paste the client secret (hidden):"
#   write_env .env APP_CLIENT_ID CLIENT_ID
#   already "secret exists" gcloud secrets describe app-client-secret || printf %s "$CLIENT_SECRET" | set_secret gcloud secrets versions add app-client-secret --data-file=-

finish
