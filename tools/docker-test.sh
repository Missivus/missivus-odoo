#!/usr/bin/env sh
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# Runs the unit test suite in Docker against one Odoo series, with the images pinned in
# tools/images.env. Nothing is installed on the host.
#   tools/docker-test.sh 19            # tests the working tree
#   TEST_LOG=out.log tools/docker-test.sh 18
set -eu
series="${1:?usage: tools/docker-test.sh <18|19|20> [odoo options]}"; shift
root="$(cd "$(dirname "$0")/.." && pwd)"
. "$root/tools/images.env"
eval "odoo_image=\${ODOO_${series}:?unknown series ${series}}"
name="missivus-test-${series}-$$"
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
status=0
docker run --rm --network "${name}" -v "${root}:/mnt/repo:ro" \
  -e ADDONS_DIR=/mnt/repo -e DB_HOST=db --entrypoint sh "${odoo_image}" \
  /mnt/repo/tools/run-tests.sh "$@" >"${TEST_LOG:-/dev/stdout}" 2>&1 || status=$?
exit "${status}"
