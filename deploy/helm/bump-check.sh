#!/usr/bin/env bash
# bump.sh: every edit of a chart release, on copies of the files it touches.
# Expected versions are derived from the chart as it is now, so the test holds
# after every release. check.sh runs it after its `helm dependency update`,
# which the `helm unittest` of a bumped copy needs.
#   ./deploy/helm/bump-check.sh
set -euo pipefail
here=$(cd "$(dirname "$0")" && pwd)
repo=$(cd "$here/../.." && pwd)
fail() { echo "FAIL: $*" >&2; exit 1; }
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT

chart_rel=deploy/helm/goat
docs_en=apps/docs/docs/self_hosting/kubernetes.md
docs_de=apps/docs/i18n/de/docusaurus-plugin-content-docs/current/self_hosting/kubernetes.md

field() { awk -v k="$1:" 'index($0, k) == 1 {gsub(/"/, "", $2); print $2; exit}' "$2"; }
cur_ver=$(field version "$repo/$chart_rel/Chart.yaml")
cur_app=$(field appVersion "$repo/$chart_rel/Chart.yaml")
[[ $cur_ver =~ ^([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || fail "Chart.yaml version $cur_ver is not MAJOR.MINOR.PATCH"
cv=("${BASH_REMATCH[@]:1}")
[[ $cur_app =~ ^v([0-9]+)\.([0-9]+)\.([0-9]+)$ ]] || fail "Chart.yaml appVersion $cur_app is not vMAJOR.MINOR.PATCH"
ca=("${BASH_REMATCH[@]:1}")

patch_tag="v${ca[0]}.${ca[1]}.$((ca[2] + 1))"
minor_tag="v${ca[0]}.$((ca[1] + 1)).0"
major_tag="v$((ca[0] + 1)).0.0"
if [ "${ca[2]}" -gt 0 ]; then lower_tag="v${ca[0]}.${ca[1]}.$((ca[2] - 1))"
elif [ "${ca[1]}" -gt 0 ]; then lower_tag="v${ca[0]}.$((ca[1] - 1)).0"
else lower_tag="v$((ca[0] - 1)).0.0"
fi
patch_ver="${cv[0]}.${cv[1]}.$((cv[2] + 1))"
minor_ver="${cv[0]}.$((cv[1] + 1)).0"
explicit_ver="$((cv[0] + 1)).0.0"

# The docs pages are missing in a sparse checkout of deploy/helm (the pull
# request job); stand-ins with the two lines bump.sh edits take their place.
docs_real=true
[ -f "$repo/$docs_en" ] && [ -f "$repo/$docs_de" ] || docs_real=false

# A copy of every file bump.sh touches, plus the rest of the chart so
# `helm show chart` and `helm unittest` run on it. $1: with or without an
# "Unreleased" row in the README's version history. Runs in a command
# substitution, which does not inherit errexit.
fixture() {
  set -e
  local d readme
  d=$(mktemp -d "$work/case.XXXXXX")
  mkdir -p "$d/deploy/helm" "$(dirname "$d/$docs_en")" "$(dirname "$d/$docs_de")"
  cp -R "$repo/$chart_rel" "$d/$chart_rel"
  if $docs_real; then
    cp "$repo/$docs_en" "$d/$docs_en"
    cp "$repo/$docs_de" "$d/$docs_de"
  else
    printf 'This page describes chart version **%s**, which installs GOAT **%s** by default.\n\n  --version %s \\\n' \
      "$cur_ver" "$cur_app" "$cur_ver" > "$d/$docs_en"
    printf 'Diese Seite beschreibt die Chart-Version **%s**, die standardmäßig GOAT **%s** installiert.\n\n  --version %s \\\n' \
      "$cur_ver" "$cur_app" "$cur_ver" > "$d/$docs_de"
  fi
  readme="$d/$chart_rel/README.md"
  grep -v '^| Unreleased |' "$readme" > "$readme.tmp" || true
  if [ "$1" = unreleased ]; then
    awk '!done && /^\| `[0-9]/ {print "| Unreleased | `test.value` for the test | Test note |"; done = 1} {print}' \
      "$readme.tmp" > "$readme"
    rm "$readme.tmp"
  else
    mv "$readme.tmp" "$readme"
  fi
  echo "$d"
}

bump() { BUMP_ROOT="$1" "$here/bump.sh" "${@:2}"; }

# Asserts the files in $1 after a bump to chart version $2, GOAT tag $3.
# $4: the README had an "Unreleased" row.
check_bumped() {
  local d=$1 ver=$2 tag=$3 had_unreleased=$4 chart readme tests shown
  chart="$d/$chart_rel/Chart.yaml"
  readme="$d/$chart_rel/README.md"
  tests="$d/$chart_rel/tests"

  shown=$(helm show chart "$d/$chart_rel") || fail "$ver: Chart.yaml no longer parses"
  [ "$(field version /dev/stdin <<< "$shown")" = "$ver" ] || fail "$ver: chart version"
  [ "$(field appVersion /dev/stdin <<< "$shown")" = "$tag" ] || fail "$ver: appVersion"
  grep -q "^appVersion: \"$tag\"   # GOAT release every image defaults to" "$chart" || fail "$ver: appVersion comment lost"
  grep -q "^  - Tracks GOAT $tag\.$" "$chart" || fail "$ver: description bullet"
  new_block=$(grep -n "^  v$ver:$" "$chart" | cut -d: -f1)
  old_block=$(grep -n "^  v$cur_ver:$" "$chart" | cut -d: -f1)
  [ -n "$new_block" ] && [ -n "$old_block" ] && [ "$new_block" -lt "$old_block" ] \
    || fail "$ver: description block missing or below v$cur_ver"
  if [ "$had_unreleased" = yes ]; then
    grep -q "version history" "$chart" || fail "$ver: description does not point to the version history"
  fi

  grep -q "^## Scope (v$ver)$" "$readme" || fail "$ver: README scope heading"
  grep -q "^  --version $ver \\\\$" "$readme" || fail "$ver: README install command"
  ! grep -q '^| Unreleased |' "$readme" || fail "$ver: README still has an Unreleased row"
  if [ "$had_unreleased" = yes ]; then
    grep -qF "| \`$ver\` | GOAT $tag: \`test.value\` for the test | Test note |" "$readme" \
      || fail "$ver: README Unreleased row not released"
  else
    grep -qF "| \`$ver\` | GOAT $tag | |" "$readme" || fail "$ver: README row"
  fi
  # the new row is the newest one, directly above the previous release's
  awk '/^\| `[0-9]/ && ++n == 2 {print; exit}' "$readme" | grep -qF "| \`$cur_ver\` |" \
    || fail "$ver: README row not above $cur_ver"

  grep -q "^  - it: default image tag follows appVersion $tag$" "$tests/_helpers_test.yaml" \
    || fail "$ver: test title"
  grep -q "value: ghcr.io/plan4better/goat/core:$tag$" "$tests/_helpers_test.yaml" \
    || fail "$ver: default image tag test"
  if [ "$tag" != "$cur_app" ]; then
    ! grep -rq "plan4better/goat/[a-z-]*:$cur_app" "$tests" || fail "$ver: a test still expects $cur_app"
  fi

  grep -qF "chart version **$ver**, which installs GOAT **$tag** by default." "$d/$docs_en" \
    || fail "$ver: English docs sentence"
  grep -qF "Chart-Version **$ver**, die standardmäßig GOAT **$tag** installiert." "$d/$docs_de" \
    || fail "$ver: German docs sentence"
  grep -q "^  --version $ver \\\\$" "$d/$docs_en" || fail "$ver: English docs install command"
  grep -q "^  --version $ver \\\\$" "$d/$docs_de" || fail "$ver: German docs install command"
}

# A refused bump exits non-zero, says why ($3, in its output) and changes
# nothing.
check_refused() {
  local name=$1 kind=$2 want=$3 d pristine out
  shift 3
  d=$(fixture "$kind")
  pristine=$(mktemp -d "$work/pristine.XXXXXX")
  cp -R "$d/." "$pristine/"
  if out=$(bump "$d" "$@" 2>&1); then fail "$name: accepted"; fi
  grep -qF -- "$want" <<< "$out" || fail "$name: message lacks '$want': $out"
  diff -r "$pristine" "$d" >/dev/null || fail "$name: changed files"
  rm -rf "$d" "$pristine"
}

passed=0
pass() { passed=$((passed + 1)); }

# GOAT patch release: chart patch bump. The chart's unit tests pass on it.
d=$(fixture none)
out=$(bump "$d" "$patch_tag") || fail "patch bump: $out"
check_bumped "$d" "$patch_ver" "$patch_tag" no
grep -q "check.sh" <<< "$out" || fail "patch bump: no next steps"
helm unittest "$d/$chart_rel" >/dev/null || fail "patch bump: helm unittest fails on the bumped chart"
rm -rf "$d"; pass

# GOAT minor release, with an Unreleased row: chart minor bump, the row released
d=$(fixture unreleased)
bump "$d" "$minor_tag" >/dev/null || fail "minor bump"
check_bumped "$d" "$minor_ver" "$minor_tag" yes
rm -rf "$d"; pass

# GOAT major release: chart minor bump
d=$(fixture none)
bump "$d" "$major_tag" >/dev/null || fail "major bump"
check_bumped "$d" "$minor_ver" "$major_tag" no
rm -rf "$d"; pass

# explicit chart version
d=$(fixture none)
bump "$d" "$patch_tag" "$explicit_ver" >/dev/null || fail "explicit version"
check_bumped "$d" "$explicit_ver" "$patch_tag" no
rm -rf "$d"; pass

# chart-only release: same GOAT tag, an Unreleased row to release
d=$(fixture unreleased)
bump "$d" "$cur_app" >/dev/null || fail "chart-only release"
check_bumped "$d" "$patch_ver" "$cur_app" yes
rm -rf "$d"; pass

check_refused "no arguments" none "Usage"; pass
check_refused "tag without v" none "vMAJOR.MINOR.PATCH" "${patch_tag#v}"; pass
check_refused "pre-release tag" none "vMAJOR.MINOR.PATCH" "$patch_tag-rc.1"; pass
check_refused "same tag, nothing unreleased" none "nothing to release" "$cur_app"; pass
check_refused "lower tag" unreleased "lower than" "$lower_tag"; pass
check_refused "explicit version not semver" none "MAJOR.MINOR.PATCH" "$patch_tag" 7.0; pass
check_refused "explicit version not higher" none "not higher than" "$patch_tag" "$cur_ver"; pass

# a file without the expected line fails the bump, names the file and leaves
# every file as it was
d=$(fixture none)
grep -v -- "--version" "$d/$docs_de" > "$d/$docs_de.tmp" && mv "$d/$docs_de.tmp" "$d/$docs_de"
pristine=$(mktemp -d "$work/pristine.XXXXXX"); cp -R "$d/." "$pristine/"
if out=$(bump "$d" "$patch_tag" 2>&1); then fail "missing line: accepted"; fi
grep -qF "$docs_de" <<< "$out" || fail "missing line: message does not name the file: $out"
diff -r "$pristine" "$d" >/dev/null || fail "missing line: files changed"
rm -rf "$d" "$pristine"; pass

$docs_real || echo "bump-check: docs pages not checked out, used stand-ins"
echo "bump-check: PASS ($passed cases)"
