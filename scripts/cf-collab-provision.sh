#!/usr/bin/env bash
# Collaborator (PRO) — one-shot Cloudflare provisioning + deploy for the
# `pentool-license` Worker (D1 database `pentool-collab`, binding COLLAB_DB).
#
# Run from anywhere; the script cd's into pentool-backend/worker itself.
#
#   export CLOUDFLARE_API_TOKEN=...      # Workers Scripts:Edit, D1:Edit, Account:Read
#   bash pentool/scripts/cf-collab-provision.sh
#
# The token is read from the environment ONLY. It is never echoed, never written
# to a file, and never passed on a command line (so it stays out of logs and out
# of shell history). Nothing here prints a secret.
#
# Every step is idempotent: re-running is safe. `--dry` shows what would happen
# without touching Cloudflare.
#
# Owner of this script: DevOps. It performs deploy actions, so it is only ever
# run by the human (agents are prohibited from deploying).
set -euo pipefail

DRY=0
[[ "${1:-}" == "--dry" ]] && DRY=1

WORKER_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")/../../pentool-backend/worker" && pwd)"
cd "$WORKER_DIR"

DB_NAME="pentool-collab"
SCHEMA="src/collab/schema.sql"
TOML="wrangler.toml"

log()  { printf '\n== %s\n' "$*"; }
fail() { printf 'FAIL: %s\n' "$*" >&2; exit 1; }

# --- 0. preconditions -------------------------------------------------------
log "0. preconditions (workdir: $WORKER_DIR)"
[[ -f "$TOML" ]] || fail "$TOML not found in $WORKER_DIR"
[[ -f "$SCHEMA" ]] || fail "$SCHEMA not found in $WORKER_DIR"
if [[ -z "${CLOUDFLARE_API_TOKEN:-}" ]]; then
  cat >&2 <<'EOF'
FAIL: CLOUDFLARE_API_TOKEN is not set in this shell.

Wrangler cannot authenticate without it (there is no cached `wrangler login`).
Export the token you already have (permissions: Workers Scripts:Edit, D1:Edit,
Account Settings:Read) and re-run. Do NOT paste the value into a file or a repo:

    export CLOUDFLARE_API_TOKEN='<your token>'      # PowerShell: $env:CLOUDFLARE_API_TOKEN = '...'
    bash pentool/scripts/cf-collab-provision.sh
EOF
  exit 2
fi
command -v npx >/dev/null || fail "npx not on PATH (Node.js is required)"
echo "CLOUDFLARE_API_TOKEN is set (value not printed)"

log "0b. auth check"
npx --yes wrangler whoami || fail "wrangler whoami failed — token rejected or lack of permissions"

# --- 1. D1 database ---------------------------------------------------------
log "1. D1 database '$DB_NAME'"
# `d1 create` fails when the database already exists; that is not an error for
# us, we just need the id. `d1 list --json` is the id source in both cases.
if [[ $DRY -eq 1 ]]; then
  echo "DRY: would run: npx --yes wrangler d1 create $DB_NAME"
else
  npx --yes wrangler d1 create "$DB_NAME" || echo "(already exists — continuing)"
fi

DB_ID=""
if [[ $DRY -eq 0 ]]; then
  DB_ID="$(npx --yes wrangler d1 list --json 2>/dev/null \
    | tr -d ' \n' \
    | sed -n "s/.*\"uuid\":\"\([0-9a-f-]\{36\}\)\",\"name\":\"$DB_NAME\".*/\1/p" | head -n1)"
  # `d1 list` field order is not guaranteed; fall back to a looser match.
  [[ -n "$DB_ID" ]] || DB_ID="$(npx --yes wrangler d1 list --json 2>/dev/null \
    | python3 -c 'import json,sys
db=json.load(sys.stdin)
for d in db:
    if d.get("name")=="pentool-collab": print(d.get("uuid",""))' 2>/dev/null | head -n1)"
  [[ -n "$DB_ID" ]] || fail "could not read the database id of '$DB_NAME' from 'wrangler d1 list --json'"
  echo "database_id = $DB_ID"
fi

# --- 2. schema --------------------------------------------------------------
log "2. apply $SCHEMA to the remote database"
if [[ $DRY -eq 1 ]]; then
  echo "DRY: would run: npx --yes wrangler d1 execute $DB_NAME --file=$SCHEMA --remote"
else
  npx --yes wrangler d1 execute "$DB_NAME" --file="$SCHEMA" --remote
  echo "tables now present:"
  npx --yes wrangler d1 execute "$DB_NAME" --remote \
    --command "SELECT name FROM sqlite_master WHERE type='table' ORDER BY name"
fi
echo "expected tables: events, room_members, rooms"

# --- 3. bind COLLAB_DB in wrangler.toml ------------------------------------
log "3. wire the COLLAB_DB binding into $TOML"
if grep -q '^\[\[d1_databases\]\]' "$TOML"; then
  echo "binding block already present — leaving $TOML untouched"
elif [[ $DRY -eq 1 ]]; then
  echo "DRY: would uncomment the [[d1_databases]] block and set database_id = $DB_ID"
else
  python3 - "$TOML" "$DB_ID" <<'PY'
import re, sys
path, db_id = sys.argv[1], sys.argv[2]
src = open(path, encoding="utf-8").read()
block = (
    "[[d1_databases]]\n"
    'binding = "COLLAB_DB"' + "\n"
    'database_name = "pentool-collab"' + "\n"
    f'database_id = "{db_id}"\n'
)
# Replace the commented-out skeleton (3 commented lines) with the live block.
pattern = re.compile(
    r"# \[\[d1_databases\]\]\n# binding = \"COLLAB_DB\"\n"
    r"# database_name = \"pentool-collab\"\n# database_id = \"[^\"]*\"\n"
)
if pattern.search(src):
    src = pattern.sub(block, src, count=1)
else:
    src = src.rstrip("\n") + "\n\n" + block
open(path, "w", encoding="utf-8", newline="\n").write(src)
print("wrote [[d1_databases]] binding COLLAB_DB ->", db_id)
PY
fi

# --- 4. typecheck -----------------------------------------------------------
log "4. typecheck (tsc --noEmit)"
if [[ -d node_modules/typescript ]]; then
  npx --no-install tsc --noEmit -p tsconfig.json
else
  npx --yes --package typescript@5.4.5 tsc --noEmit -p tsconfig.json || {
    echo "NOTE: typecheck needs worker devDependencies (@cloudflare/workers-types)."
    echo "      Run 'npm ci' in $WORKER_DIR first, then re-run this script."
    fail "typecheck could not run"
  }
fi

# --- 5. deploy --------------------------------------------------------------
log "5. deploy the worker"
if [[ $DRY -eq 1 ]]; then
  echo "DRY: would run: npx --yes wrangler deploy --minify"
else
  npx --yes wrangler deploy --minify
fi

# --- 6. verify --------------------------------------------------------------
log "6. verification (read-only probes, no token involved)"
if [[ $DRY -eq 1 ]]; then
  echo "DRY: would curl collab.pentool.pro and license.pentool.pro"
  exit 0
fi
sleep 10
probe() { # probe <method> <url> <expected-code> [data]
  local method="$1" url="$2" want="$3" data="${4:-}"
  local code
  if [[ -n "$data" ]]; then
    code="$(curl -sS -o /dev/null -w '%{http_code}' -X "$method" "$url" \
      -H 'Content-Type: application/json' -d "$data")"
  else
    code="$(curl -sS -o /dev/null -w '%{http_code}' -X "$method" "$url")"
  fi
  printf '%-6s %-52s -> %s (want %s)%s\n' "$method" "$url" "$code" "$want" \
    "$([[ "$code" == "$want" ]] && echo ' OK' || echo ' MISMATCH')"
}
probe POST  https://collab.pentool.pro/api/collab/rooms 401 '{}'
probe GET   https://collab.pentool.pro/api/collab/rooms 401
probe OPTIONS https://collab.pentool.pro/api/collab/rooms 204
probe GET   https://collab.pentool.pro/ 404
probe GET   https://license.pentool.pro/api/pro/version 200
probe POST  https://license.pentool.pro/api/validate 200 '{"key":"SMOKE-0000","machine_id":"ci"}'

cat <<'EOF'

Done. `503 {"error":"collab_not_configured"}` on the collab probe means the
COLLAB_DB binding did not reach the deployed worker (re-check step 3 and
re-deploy). Anything else, see pentool/develop/devops/collab-deploy.md §8 rollback
and §10 escalation. Rollback of the Worker version:
    npx --yes wrangler deployments list
    npx --yes wrangler rollback <version-id>
EOF
