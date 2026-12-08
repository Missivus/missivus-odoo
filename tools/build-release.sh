#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# Builds dist/missivus_mail_graph-<version>.zip from the last commit, in Docker, and prints its path:
# the addon folder without its tests, plus the licence. .github/workflows/release.yml runs it for
# every tag; it works the same on a laptop.
#
#     tools/build-release.sh 0.2.1
#
# It refuses if the manifest in the package is not 19.0.<version>. One commit always gives the same
# bytes, so the SHA-256 of a dry run is the SHA-256 of the release.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

# The image is only a toolbox here: it has bash and zip. Pinned by digest.
image=composer:2@sha256:faffbcaa22e8687143d4d26d474105f78a9ab13cd2835e3292b52d2768d75e50

version="${1:?usage: $0 <version>}"
package="dist/missivus_mail_graph-$version.zip"
stamp="$(TZ=UTC0 git log -1 --format=%cd --date=format-local:%Y%m%d%H%M.%S)"

work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/missivus-release.XXXXXX")"
trap 'rm -rf "$work"' EXIT
git archive HEAD missivus_mail_graph LICENSE | tar -xf - -C "$work"
rm -r "$work/missivus_mail_graph/tests"
mv "$work/LICENSE" "$work/missivus_mail_graph/"

docker run --rm --network none --user "$(id -u):$(id -g)" -e STAMP="$stamp" -v "$work:/app" -w /app "$image" \
  bash -euo pipefail -c '
    chmod -R u=rwX,go=rX missivus_mail_graph
    find missivus_mail_graph -exec touch -t "$STAMP" {} +
    find missivus_mail_graph | LC_ALL=C sort | zip -qX package.zip -@' >&2

inside="$(unzip -p "$work/package.zip" missivus_mail_graph/__manifest__.py | sed -n 's/^ *"version": "\(.*\)",$/\1/p')"
[ "$inside" = "19.0.$version" ] || { echo "The manifest says $inside, not 19.0.$version" >&2; exit 1; }

mkdir -p dist
cp "$work/package.zip" "$package"
echo "$package"
