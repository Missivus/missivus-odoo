#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# One code base, one package per supported Odoo series. Built in Docker from the last commit.
#
#     tools/build-release.sh 0.3.0
#         Builds dist/missivus_mail_graph-<series>-0.3.0.zip for every series below and prints
#         their paths, one per line. .github/workflows/release.yml runs it for every tag and
#         attaches every zip it prints; it works the same on a laptop.
#
#     tools/build-release.sh --export 19 /some/empty/dir
#         Writes the same tree as the 19 package, unzipped, into the directory: the content of a
#         release-only branch "19.0" (for the Odoo Apps store), generated from the tag, never
#         edited by hand.
#
# Each package holds the addon folder without its tests, plus the licence. In git the manifest
# says the plain version (0.3.0), which every series accepts; in the package it is stamped
# <series>.0.<version> (19.0.0.3.0). The build refuses if the manifest in git is not <version>.
# One commit always gives the same bytes, so the SHA-256 of a dry run is the SHA-256 of the
# release.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

SERIES=(18 19 20)

# The image is only a toolbox here: it has bash, sed and zip. Pinned by digest.
image=composer:2@sha256:faffbcaa22e8687143d4d26d474105f78a9ab13cd2835e3292b52d2768d75e50

usage() { echo "usage: $0 <version> | $0 --export <series> <dir>" >&2; exit 2; }

manifest_version() {
  sed -n 's/^ *"version": "\(.*\)",$/\1/p' "$1"
}

# build_tree <series> <dest>: the package tree for one series, stamped, with fixed modes and times.
build_tree() {
  local series="$1" dest="$2" stamp
  stamp="$(TZ=UTC0 git log -1 --format=%cd --date=format-local:%Y%m%d%H%M.%S)"
  git archive HEAD missivus_mail_graph LICENSE | tar -xf - -C "$dest"
  rm -r "$dest/missivus_mail_graph/tests"
  mv "$dest/LICENSE" "$dest/missivus_mail_graph/"
  docker run --rm --network none --user "$(id -u):$(id -g)" \
    -e STAMP="$stamp" -e SERIES="$series" -v "$dest:/app" -w /app "$image" \
    bash -euo pipefail -c '
      sed -i "s/^\( *\"version\": \"\)\([0-9][0-9.]*\)\",\$/\1${SERIES}.0.\2\",/" \
        missivus_mail_graph/__manifest__.py
      chmod -R u=rwX,go=rX missivus_mail_graph
      find missivus_mail_graph -exec touch -t "$STAMP" {} +' >&2
}

check_stamp() {
  local series="$1" version="$2" inside="$3"
  [ "$inside" = "$series.0.$version" ] \
    || { echo "The $series package's manifest says $inside, not $series.0.$version" >&2; exit 1; }
}

if [ "${1:-}" = --export ]; then
  series="${2:-}"; dest="${3:-}"
  [ -n "$series" ] && [ -n "$dest" ] || usage
  [[ " ${SERIES[*]} " == *" $series "* ]] || { echo "Not a supported series: $series" >&2; exit 1; }
  mkdir -p "$dest"
  [ -z "$(ls -A "$dest")" ] || { echo "$dest is not empty" >&2; exit 1; }
  dest="$(cd "$dest" && pwd)"
  version="$(git show HEAD:missivus_mail_graph/__manifest__.py | sed -n 's/^ *"version": "\(.*\)",$/\1/p')"
  build_tree "$series" "$dest"
  check_stamp "$series" "$version" "$(manifest_version "$dest/missivus_mail_graph/__manifest__.py")"
  echo "$dest/missivus_mail_graph"
  exit 0
fi

version="${1:-}"
[[ "$version" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]] || usage
in_git="$(git show HEAD:missivus_mail_graph/__manifest__.py | sed -n 's/^ *"version": "\(.*\)",$/\1/p')"
[ "$in_git" = "$version" ] || { echo "The manifest in git says $in_git, not $version" >&2; exit 1; }

work="$(mktemp -d "${RUNNER_TEMP:-${TMPDIR:-/tmp}}/missivus-release.XXXXXX")"
trap 'rm -rf "$work"' EXIT
mkdir -p dist
for series in "${SERIES[@]}"; do
  dest="$work/$series"
  mkdir -p "$dest"
  build_tree "$series" "$dest"
  docker run --rm --network none --user "$(id -u):$(id -g)" -v "$dest:/app" -w /app "$image" \
    bash -euo pipefail -c 'find missivus_mail_graph | LC_ALL=C sort | zip -qX package.zip -@' >&2
  check_stamp "$series" "$version" \
    "$(unzip -p "$dest/package.zip" missivus_mail_graph/__manifest__.py | sed -n 's/^ *"version": "\(.*\)",$/\1/p')"
  package="dist/missivus_mail_graph-$series.0-$version.zip"
  cp "$dest/package.zip" "$package"
  echo "$package"
done
