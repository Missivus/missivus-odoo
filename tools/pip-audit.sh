#!/usr/bin/env sh
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# pip-audit inside one pinned Odoo image (tools/images.env); nothing is installed on the host.
#   tools/pip-audit.sh 19
# Fails on any advisory in the HTTP stack Missivus uses (requests, urllib3, idna, certifi,
# charset-normalizer, chardet) that tools/pip-audit-reviewed.json does not list, or when the
# image's Ubuntu packages differ from the reviewed versions. Advisories in the rest of the image's
# Python packages are printed for information only: Missivus does not import them.
set -eu
series="${1:?usage: tools/pip-audit.sh <18|19|20>}"
root="$(cd "$(dirname "$0")/.." && pwd)"
. "$root/tools/images.env"
eval "odoo_image=\${ODOO_${series}:?unknown series ${series}}"
PIP_AUDIT_VERSION=2.10.1
exec docker run --rm --user root -e PIP_AUDIT_VERSION="$PIP_AUDIT_VERSION" \
  -v "$root/tools:/tools:ro" --entrypoint sh "$odoo_image" -euc '
python3 -m venv --without-pip --system-site-packages /tmp/pa
/tmp/pa/bin/python3 -m pip install -q --disable-pip-version-check "pip-audit==$PIP_AUDIT_VERSION" 2>/dev/null
python3 - > /tmp/all.txt <<EOF
import importlib.metadata as m
seen = set()
for d in m.distributions(path=["/usr/lib/python3/dist-packages"]):
    name = (d.metadata["Name"] or "").strip()
    if name and name.lower() not in seen:
        seen.add(name.lower())
        print(f"{name}=={d.version}")
EOF
# One run over every Python package of the image; the checker splits the result.
/tmp/pa/bin/pip-audit --no-deps --disable-pip --progress-spinner off -r /tmp/all.txt -f json \
  -o /tmp/audit.json >/dev/null 2>/tmp/audit.err || true
[ -s /tmp/audit.json ] || { cat /tmp/audit.err >&2; echo "pip-audit produced no report" >&2; exit 2; }
dpkg-query -W -f "\${Package}\t\${Version}\n" > /tmp/dpkg.txt
python3 /tools/pip_audit_check.py /tmp/audit.json /tmp/dpkg.txt /tools/pip-audit-reviewed.json
'
