#!/usr/bin/env sh
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# Checks the translations against one Odoo series, in Docker, with the images pinned in
# tools/images.env: Odoo's own exporter writes this series' .pot from the working tree, then
# tools/i18n_check.py compares it with the committed files and loads every .po into Odoo.
#   tools/i18n-check.sh 19
#   I18N_EXPORT=/some/dir tools/i18n-check.sh 19    # also keeps the exported .pot there
set -eu
series="${1:?usage: tools/i18n-check.sh <18|19|20>}"
root="$(cd "$(dirname "$0")/.." && pwd)"
. "$root/tools/images.env"
eval "odoo_image=\${ODOO_${series}:?unknown series ${series}}"
name="missivus-i18n-${series}-$$"
out="${I18N_EXPORT:-}"
[ -z "$out" ] || { mkdir -p "$out"; out="$(cd "$out" && pwd)"; }
cleanup() {
  docker rm -f "${name}-db" >/dev/null 2>&1 || true
  docker network rm "${name}" >/dev/null 2>&1 || true
}
trap cleanup EXIT INT TERM
docker network create --internal "${name}" >/dev/null
docker run -d --name "${name}-db" --network "${name}" --network-alias db \
  -e POSTGRES_USER=odoo -e POSTGRES_PASSWORD=odoo -e POSTGRES_DB=postgres \
  --tmpfs /var/lib/postgresql/data "${POSTGRES}" >/dev/null
until docker exec "${name}-db" pg_isready -U odoo -q 2>/dev/null; do sleep 1; done
docker run --rm --network "${name}" -v "${root}:/mnt/repo:ro" ${out:+-v "${out}:/out"} \
  -e SERIES="${series}" --entrypoint sh "${odoo_image}" -euc '
cat > /tmp/odoo.conf <<CONF
[options]
db_host = db
db_user = odoo
db_password = odoo
addons_path = /usr/lib/python3/dist-packages/odoo/addons,/mnt/repo
data_dir = /tmp/odoo-data
CONF
odoo -c /tmp/odoo.conf -d i18n -i missivus_mail_graph --without-demo=all --stop-after-init \
  --log-level=warn
# Odoo 18 has the --i18n-export option; 19 and later replaced it with "odoo i18n export".
if [ "$SERIES" -lt 19 ]; then
  odoo -c /tmp/odoo.conf -d i18n --modules=missivus_mail_graph --stop-after-init \
    --log-level=warn --i18n-export=/tmp/export.pot
else
  odoo i18n export -c /tmp/odoo.conf -d i18n -o /tmp/export.pot missivus_mail_graph
fi
[ ! -d /out ] || cp /tmp/export.pot /out/missivus_mail_graph.pot
odoo shell -c /tmp/odoo.conf -d i18n --no-http --log-level=warn < /mnt/repo/tools/i18n_check.py
'
