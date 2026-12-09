#!/usr/bin/env sh
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# The Odoo Apps store's rules (tools/store_check.py), in Docker with the pinned Odoo 19 image as a
# Python toolbox. Checks the working tree, or the directory given: an exported release-only branch.
#   tools/store-check.sh
#   tools/store-check.sh /some/export/dir
set -eu
root="$(cd "$(dirname "$0")/.." && pwd)"
dir="$(cd "${1:-$root}" && pwd)"
. "$root/tools/images.env"
exec docker run --rm --network none -v "$root/tools:/tools:ro" -v "$dir:/check:ro" \
  --entrypoint python3 "$ODOO_19" -I /tools/store_check.py /check
