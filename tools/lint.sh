#!/usr/bin/env sh
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# ruff check and ruff format --check, in Docker (the pinned Odoo 19 image as a Python toolbox).
# The ruff version is pinned on purpose: bump it deliberately.
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
. "$root/tools/images.env"
RUFF_VERSION=0.17.6
exec docker run --rm --user root -e RUFF_VERSION="$RUFF_VERSION" -v "$root:/src:ro" -w /src \
  --entrypoint sh "$ODOO_19" -euc '
python3 -m venv --without-pip --system-site-packages /tmp/ruff
/tmp/ruff/bin/python3 -m pip install -q --disable-pip-version-check "ruff==$RUFF_VERSION" 2>/dev/null
/tmp/ruff/bin/ruff check --no-cache .
/tmp/ruff/bin/ruff format --no-cache --check .
'
