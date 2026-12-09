#!/usr/bin/env bash
# SPDX-FileCopyrightText: 2026 Solvetus
# SPDX-License-Identifier: LGPL-3.0-or-later
#
# The release-only branches the Odoo Apps store reads, one per Odoo series: 18.0, 19.0, 20.0.
#
#     tools/store-branches.sh v0.3.2              after the Release of v0.3.2 is out: build, push
#     tools/store-branches.sh --dry-run <commit>  build from any commit and show; no checks, no push
#
# Each branch holds what the series' package holds, unzipped (tools/build-release.sh --export, run
# from the tag's own tree), plus a README. A branch only moves forward and only at a released tag:
#   - the tag must be annotated, on origin at the same commit, with a GitHub Release;
#   - each new commit's parent is the branch's current head, and its stamped version must be higher;
#   - the push is atomic (all three or none) and never forced. A ruleset on GitHub also blocks
#     force pushes and deletion of these branches.
# Never edit these branches by hand: a fix is a new tag on main.
set -euo pipefail
cd "$(dirname "${BASH_SOURCE[0]}")/.."

SERIES=(18 19 20)
die() { echo "$*" >&2; exit 1; }
manifest_version() { sed -n 's/^ *"version": "\(.*\)",$/\1/p'; }

dry=""
if [ "${1:-}" = --dry-run ]; then dry=1; shift; fi
ref="${1:?usage: $0 v<version> | $0 --dry-run <commit>}"
commit="$(git rev-parse --verify "$ref^{commit}")"
version="$(git show "$commit:missivus_mail_graph/__manifest__.py" | manifest_version)"

if [ -z "$dry" ]; then
  [[ "$ref" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]] || die "Not a release tag: $ref"
  [ "$ref" = "v$version" ] || die "$ref holds version $version"
  [ "$(git cat-file -t "refs/tags/$ref")" = tag ] || die "$ref is not an annotated tag"
  [ "$(git ls-remote origin "refs/tags/$ref^{}" | cut -f1)" = "$commit" ] \
    || die "$ref is not on origin at $commit"
  gh release view "$ref" --json tagName > /dev/null || die "No GitHub Release for $ref"
fi

work="$(mktemp -d "${TMPDIR:-/tmp}/missivus-store.XXXXXX")"
cleanup() {
  git worktree remove --force "$work/src" > /dev/null 2>&1 || true
  rm -rf "$work"
}
trap cleanup EXIT
git worktree add --detach -q "$work/src" "$commit"
for series in "${SERIES[@]}"; do
  git fetch -q origin "+refs/heads/$series.0:refs/remotes/origin/$series.0" 2> /dev/null || true
done

updates=()
for series in "${SERIES[@]}"; do
  branch="$series.0"
  tree_dir="$work/$series"
  "$work/src/tools/build-release.sh" --export "$series" "$tree_dir" > /dev/null
  "$work/src/tools/store-check.sh" "$tree_dir" > /dev/null \
    || { "$work/src/tools/store-check.sh" "$tree_dir" || true; die "$branch fails the store check"; }
  cat > "$tree_dir/README.md" <<README
# Missivus for Odoo $branch

Release-only branch for the Odoo Apps store: the \`missivus_mail_graph\` package for Odoo $branch,
generated from tag \`v$version\` (commit \`${commit:0:7}\`) by \`tools/store-branches.sh\`.

Never edited by hand. Code, issues and pull requests go to the \`main\` branch:
https://github.com/Missivus/missivus-odoo
README

  index="$work/index-$series"
  GIT_INDEX_FILE="$index" git --work-tree="$tree_dir" add -A -f .
  tree="$(GIT_INDEX_FILE="$index" git write-tree)"
  stamped="$series.0.$version"
  parent="$(git rev-parse -q --verify "refs/remotes/origin/$branch^{commit}" || true)"
  if [ -n "$parent" ]; then
    if [ "$(git rev-parse "$parent^{tree}")" = "$tree" ]; then
      echo "$branch: already at $stamped (${parent:0:7}), nothing to do"
      continue
    fi
    old="$(git show "$parent:missivus_mail_graph/__manifest__.py" | manifest_version)"
    [ "$old" != "$stamped" ] && [ "$(printf '%s\n%s\n' "$old" "$stamped" | sort -V | tail -1)" = "$stamped" ] \
      || die "$branch holds $old; $stamped would not move it forward"
  fi
  date="$(git log -1 --format=%cI "$commit")"
  new="$(GIT_AUTHOR_DATE="$date" GIT_COMMITTER_DATE="$date" git commit-tree "$tree" \
    ${parent:+-p "$parent"} -m "missivus_mail_graph $stamped from v$version (${commit:0:7})")"
  echo "$branch: ${parent:-(new branch)} -> $new, $stamped, $(git ls-tree -r "$new" | wc -l | tr -d ' ') files"
  updates+=("$new:refs/heads/$branch")
done

if [ -n "$dry" ]; then
  echo "Dry run: nothing pushed."
  exit 0
fi
[ "${#updates[@]}" -gt 0 ] || { echo "Every branch is already at v$version."; exit 0; }
git push --atomic origin "${updates[@]}"
for update in "${updates[@]}"; do
  sha="${update%%:*}"
  ref_name="${update#*:}"
  [ "$(git ls-remote origin "$ref_name" | cut -f1)" = "$sha" ] || die "$ref_name is not at $sha on origin"
  echo "origin ${ref_name#refs/heads/} = $sha"
done
