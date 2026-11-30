#!/usr/bin/env bash
# Usage: scrub.sh <command> [args...]
# Runs the command with production credentials taken out of its environment, then `exec`s it. Defence in depth for an autonomous run, not isolation.
# Removed: variable names matching *_PROD*, *PRODUCTION*, VERCEL_TOKEN, FLY_API_TOKEN, NETLIFY_AUTH_TOKEN, CLOUDFLARE_API_TOKEN, an AWS_PROFILE that names a prod profile,
# and every name in the plan's `production.env` (read from changes/*/plan.md of the repo the command runs in; FACTORY_PRODUCTION_ENV adds more, comma separated).
# Pointed at an empty file or folder: AWS_SHARED_CREDENTIALS_FILE, AWS_CONFIG_FILE, GOOGLE_APPLICATION_CREDENTIALS, KUBECONFIG, DOCKER_CONFIG.
# Known limit: a tool that reads a credential from a fixed path under $HOME, not from a variable, is not affected; that needs a container.
# Used by hooks/guard-*.py (every Bash command of a factory run) and by task-step.py (its setup, builds and tests).
set -euo pipefail

if [ "$#" -eq 0 ]; then
  echo "usage: scrub.sh <command> [args...]" >&2
  echo "NEXT: FIX pass the command to run after scrub.sh" >&2
  exit 2
fi

extra="${FACTORY_PRODUCTION_ENV:-}"
top=$(git rev-parse --show-toplevel 2>/dev/null || true)
if [ -n "$top" ]; then
  plan_names=$(python3 - "$top" 2>/dev/null <<'PY' || true
import glob, json, re, sys
for f in glob.glob(sys.argv[1] + "/changes/*/plan.md"):
    m = re.search(r"```json factory\n(.*?)\n```", open(f, encoding="utf-8").read(), re.S)
    try:
        for n in json.loads(m.group(1)).get("production", {}).get("env", []):
            print(n)
    except (AttributeError, ValueError, TypeError):
        pass
PY
)
  extra="$extra,${plan_names//$'\n'/,}"
fi

IFS=, read -ra listed <<< "$extra"
for n in $(compgen -e); do
  case "$n" in
    *_PROD*|*PRODUCTION*|VERCEL_TOKEN|FLY_API_TOKEN|NETLIFY_AUTH_TOKEN|CLOUDFLARE_API_TOKEN) unset "$n" ;;
    AWS_PROFILE) case "${!n}" in *[Pp][Rr][Oo][Dd]*) unset "$n" ;; esac ;;
  esac
done
for n in ${listed[@]+"${listed[@]}"}; do
  [[ "$n" =~ ^[A-Za-z_][A-Za-z0-9_]*$ ]] && unset "$n" || true
done

dir="${TMPDIR:-/tmp}/factory-scrub-$(id -u)"
mkdir -p "$dir/empty-dir"
: > "$dir/empty"
for n in AWS_SHARED_CREDENTIALS_FILE AWS_CONFIG_FILE GOOGLE_APPLICATION_CREDENTIALS KUBECONFIG; do export "$n=$dir/empty"; done
export DOCKER_CONFIG="$dir/empty-dir"
exec "$@"
