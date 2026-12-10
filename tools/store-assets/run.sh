#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# Renders the Odoo Apps store images into missivus_mail_graph/static/description/: the icon and the
# cover from HTML, and the two screenshots from a real Odoo 19 in Docker (the working tree's addon,
# example values only: no real tenant, application, mailbox or secret is ever involved).
#
#     tools/store-assets/run.sh          icon, cover and screenshots
#     tools/store-assets/run.sh art      icon and cover only
#
# Needs Fraunces 600 and 400 from missivus-COM-www, or MISSIVUS_FONTS pointing at a folder holding
# fraunces-latin-600-normal.woff2 and fraunces-latin-400-normal.woff2. The font is used to render;
# it is not published.
set -euo pipefail
repo_root="$(cd "$(dirname "${BASH_SOURCE[0]}")/../.." && pwd)"
. "$repo_root/tools/images.env"
fonts="${MISSIVUS_FONTS:-$repo_root/../missivus-COM-www/public/fonts}"
for w in 600 400; do
  [ -f "$fonts/fraunces-latin-$w-normal.woff2" ] || { echo "No fraunces-latin-$w-normal.woff2 in $fonts" >&2; exit 2; }
done
out="$repo_root/missivus_mail_graph/static/description"
mkdir -p "$out"

work="$(mktemp -d "${TMPDIR:-/tmp}/missivus-assets.XXXXXX")"
name="missivus-assets-$$"
cleanup() {
  docker rm -f "$name-odoo" "$name-db" >/dev/null 2>&1 || true
  docker network rm "$name" >/dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT

# The npm package, once, with a network; everything else runs without one.
mkdir -m 777 "$work/node"
docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp -v "$work/node:/node" -w /node "$PLAYWRIGHT" \
  npm install --no-audit --no-fund --silent playwright-core@1.63.0
pw() {
  docker run --rm -u "$(id -u):$(id -g)" -e HOME=/tmp "$@"
}
assets=(-v "$work/node:/node:ro" -v "$repo_root/tools/store-assets:/assets:ro" -v "$fonts:/fonts:ro" -v "$out:/out")

pw --network none "${assets[@]}" "$PLAYWRIGHT" node /assets/capture.mjs art
if [ "${1:-}" = art ]; then ls -l "$out"; exit 0; fi

mkdir -p "$work/addons"
cp -R "$repo_root/missivus_mail_graph" "$work/addons/"
rm -rf "$work/addons/missivus_mail_graph/tests"
chmod -R a+rX "$work/addons"
docker network create --internal "$name" >/dev/null
docker run -d --name "$name-db" --network "$name" --network-alias db \
  -e POSTGRES_USER=odoo -e POSTGRES_PASSWORD=odoo -e POSTGRES_DB=postgres \
  --tmpfs /var/lib/postgresql/data "$POSTGRES" >/dev/null
until docker exec "$name-db" pg_isready -U odoo -q 2>/dev/null; do sleep 1; done
odoo_args=(--db_host=db --db_user=odoo --db_password=odoo -d store
  --addons-path=/usr/lib/python3/dist-packages/odoo/addons,/mnt/addons --data-dir=/tmp/odoo-data)
docker run -d --name "$name-odoo" --network "$name" -v "$work/addons:/mnt/addons:ro" \
  -v "$repo_root/tools/store-assets:/assets:ro" --entrypoint sh "$ODOO_19" -euc '
odoo "$@" -i missivus_mail_graph --without-demo=all --stop-after-init --log-level=warn
odoo shell "$@" --no-http --log-level=warn < /assets/seed.py > /tmp/seeded
touch /tmp/ready
exec odoo "$@" --log-level=warn --http-interface=127.0.0.1 --http-port=8069' sh "${odoo_args[@]}" >/dev/null
for _ in $(seq 1 180); do
  docker exec "$name-odoo" test -e /tmp/ready 2>/dev/null \
    && docker exec "$name-odoo" python3 -c 'import urllib.request as u; u.urlopen("http://127.0.0.1:8069/web/login", timeout=2)' >/dev/null 2>&1 \
    && break
  sleep 2
done
ids="$(docker exec "$name-odoo" cat /tmp/seeded | sed -n 's/^SEEDED //p')"
[ -n "$ids" ] || { docker logs "$name-odoo" | tail -20; echo "Odoo never got ready" >&2; exit 2; }
read -r out_id in_id <<< "$ids"

pw --network "container:$name-odoo" "${assets[@]}" "$PLAYWRIGHT" node /assets/capture.mjs form \
  "/odoo/action-base.action_ir_mail_server_list/$out_id" outgoing_screenshot.png
pw --network "container:$name-odoo" "${assets[@]}" "$PLAYWRIGHT" node /assets/capture.mjs form \
  "/odoo/action-mail.action_email_server_tree/$in_id" incoming_screenshot.png

ls -l "$out"
