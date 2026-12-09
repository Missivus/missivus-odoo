#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# The negative gate: a real Odoo with website, portal and sign-up, a mock Microsoft that fails in
# every way we know, and a search for canaries everywhere an error could surface. Docker is the
# only dependency.
#
#     tests/gate/run.sh <18|19|20>
#     GATE_LANG=fr_FR tests/gate/run.sh 19     # the same gate, with the users in French
#
# MISSIVUS_TREE picks the addon: a commit or tag (default HEAD), or "worktree" for uncommitted
# files. GATE_EVIDENCE=<dir> keeps every captured response, the logs and the mock's journals.
set -euo pipefail
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
series="${1:?usage: $0 <18|19|20>}"
set -a
# shellcheck source=../../tools/images.env
. "$repo_root/tools/images.env"
set +a
image_var="ODOO_${series}"
ODOO_IMAGE="${!image_var:?no image for Odoo $series}"
tree="${MISSIVUS_TREE:-HEAD}"

GATE_WORK="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/missivus-gate.XXXXXX")"
export GATE_WORK ODOO_IMAGE POSTGRES GATE_LANG="${GATE_LANG:-}"
project="missivus-gate-$series-$$"
compose() { docker compose -p "$project" -f "$repo_root/tests/gate/compose.yml" "$@"; }
cleanup() {
  # Evidence is kept whatever the outcome, a broken run included; read through the mock, which
  # shares /shared and is still up when Odoo has stopped.
  if [ -n "${GATE_EVIDENCE:-}" ]; then
    mkdir -p "$GATE_EVIDENCE"
    for f in odoo.log install.log journal elsewhere evidence; do
      compose cp "mock:/shared/$f" "$GATE_EVIDENCE/" >/dev/null 2>&1 || true
    done
    cp "$GATE_WORK/containers.log" "$GATE_EVIDENCE/" 2>/dev/null || true
  fi
  compose down -v --remove-orphans >/dev/null 2>&1 || true
  rm -rf "$GATE_WORK"
}
trap cleanup EXIT

mkdir -p "$GATE_WORK/addons"
if [ "$tree" = worktree ]; then
  cp -R "$repo_root/missivus_mail_graph" "$GATE_WORK/addons/"
else
  git -C "$repo_root" archive "$tree" missivus_mail_graph | tar -xf - -C "$GATE_WORK/addons"
fi
rm -rf "$GATE_WORK/addons/missivus_mail_graph/tests"
cp -R "$repo_root/tests/gate" "$GATE_WORK/gate"

# New canaries every run. Letters and digits only, so no encoding can hide one.
random() { od -An -N"$1" -tx1 /dev/urandom | tr -d ' \n'; }
guid() { local r; r="$(random 16)"; echo "${r:0:8}-${r:8:4}-4${r:13:3}-a${r:17:3}-${r:20:12}"; }
cat > "$GATE_WORK/gate/gate.json" <<JSON
{"tenant":"$(guid)","client":"$(guid)","mailbox":"msvbox$(random 5)@sender.test",
 "secret":"MSVSECA$(random 8)~MSVSECB$(random 8)","body":"MSVBODY$(random 8)",
 "token":"MSVTOK$(random 12)","correlation":"$(guid)","jsonkey":"msvjson$(random 6)"}
JSON
chmod -R a+rX "$GATE_WORK"

echo "Missivus $( [ "$tree" = worktree ] && echo worktree || git -C "$repo_root" rev-parse --short "$tree^{commit}"), Odoo $series ($ODOO_IMAGE)${GATE_LANG:+, users in $GATE_LANG}"
compose up -d --quiet-pull odoo > "$GATE_WORK/up.log" 2>&1 || { cat "$GATE_WORK/up.log"; exit 2; }

# Install, then wait for the server to answer. A failed install stops the Odoo container, so its
# flag and log are read through the mock, which shares /shared.
ready=""
for _ in $(seq 1 300); do
  if compose exec -T mock test -e /shared/install-failed 2>/dev/null; then
    echo "GATE BROKE: the addon did not install on Odoo $series"
    compose exec -T mock sh -c 'grep -E "ERROR|CRITICAL" /shared/install.log | tail -5'
    exit 2
  fi
  if compose exec -T odoo python3 -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:8069/web/login", timeout=2)' >/dev/null 2>&1; then
    ready=1; break
  fi
  sleep 2
done
[ -n "$ready" ] || { echo "GATE BROKE: Odoo never answered"; exit 2; }

status=0
compose exec -T odoo python3 /gate/gate.py || status=$?

# What the containers printed outside the log file.
compose logs --no-log-prefix odoo mock elsewhere > "$GATE_WORK/containers.log" 2>&1 || true
python3_scan='import json,sys
g=json.load(open(sys.argv[1])); t=open(sys.argv[2],errors="replace").read().lower()
n=[g["secret"].split("~")[0],g["secret"].split("~")[1],g["token"],g["body"],g["tenant"],g["client"],g["correlation"],g["jsonkey"]]
bad=[x for x in n if x.lower() in t]
print("GATE FAILED: a canary is in the containers output" if bad else "containers output clean"); sys.exit(1 if bad else 0)'
compose exec -T odoo python3 -c "$python3_scan" /gate/gate.json /dev/stdin < "$GATE_WORK/containers.log" || status=1

exit "$status"
