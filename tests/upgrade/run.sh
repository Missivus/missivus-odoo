#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# Upgrade test: install Missivus <from> on Odoo <series>, store the error texts it wrote, upgrade
# to the working tree (or MISSIVUS_TREE=<ref>), check the 0.3.0 migration. Docker only.
#   tests/upgrade/run.sh 19 v0.2.1
set -euo pipefail
series="${1:?usage: tests/upgrade/run.sh <series> <from-ref>}"
from="${2:?usage: tests/upgrade/run.sh <series> <from-ref>}"
root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
. "$root/tools/images.env"
image_var="ODOO_${series}"; image="${!image_var:?no image for Odoo $series}"
name="missivus-upgrade-$series-$$"
work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/missivus-upgrade.XXXXXX")"
cleanup() {
  docker rm -f "$name-db" >/dev/null 2>&1 || true
  docker network rm "$name" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
mkdir -p "$work/old" "$work/new"
git -C "$root" archive "$from" missivus_mail_graph | tar -xf - -C "$work/old"
if [ "${MISSIVUS_TREE:-worktree}" = worktree ]; then
  cp -R "$root/missivus_mail_graph" "$work/new/"
else
  git -C "$root" archive "$MISSIVUS_TREE" missivus_mail_graph | tar -xf - -C "$work/new"
fi
rm -rf "$work/old/missivus_mail_graph/tests" "$work/new/missivus_mail_graph/tests"
cp "$root/tests/upgrade/seed.py" "$root/tests/upgrade/check.py" "$work/"
chmod -R a+rX "$work"
docker network create --internal "$name" >/dev/null
docker run -d --name "$name-db" --network "$name" --network-alias db -e POSTGRES_USER=odoo \
  -e POSTGRES_PASSWORD=odoo -e POSTGRES_DB=postgres --tmpfs /var/lib/postgresql/data "$POSTGRES" >/dev/null
until docker exec "$name-db" pg_isready -U odoo -q 2>/dev/null; do sleep 1; done
odoo() {
  local tree="$1"; shift
  docker run --rm -i --network "$name" -v "$work:/w:ro" --entrypoint odoo "$image" "$@" \
    --db_host=db --db_user=odoo --db_password=odoo -d up --data-dir=/tmp/odoo-data \
    --addons-path="/usr/lib/python3/dist-packages/odoo/addons,/w/$tree"
}
echo "Install $from on Odoo $series"
odoo old -i missivus_mail_graph --stop-after-init --log-level=warn
# The filestore lives in the container: the shell does not need it, the upgrade recreates assets.
odoo old shell --no-http --log-level=warn < "$work/seed.py" | grep -q SEEDED
echo "Upgrade to ${MISSIVUS_TREE:-the working tree}"
log="$(odoo new -u missivus_mail_graph --stop-after-init --log-level=info 2>&1)" \
  || { tail -40 <<< "$log"; echo "UPGRADE FAILED: odoo -u failed"; exit 1; }
grep -E "Missivus 0.3.0|migrat|ERROR|CRITICAL" <<< "$log" | sed "s/^[0-9-]* [0-9:,]* [0-9]* //" || true
result="$(odoo new shell --no-http --log-level=warn < "$work/check.py")"
echo "$result" | grep -A20 "UPGRADE"
grep -q "UPGRADE PASSED" <<< "$result"
