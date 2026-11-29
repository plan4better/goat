#!/usr/bin/env bash
# Every edit of a Helm chart release, in one command:
#   goat/Chart.yaml       version, appVersion and a description block
#   goat/README.md        scope heading, install command, version history row
#   goat/tests/           the default image tag the unit tests expect
#   apps/docs/.../self_hosting/kubernetes.md, English and German: the chart
#                         and GOAT versions and the install command
# It commits, pushes and tags nothing: review the diff, run check.sh and open
# a pull request. Merging it into main publishes the chart (helm.yml).
#   ./deploy/helm/bump.sh <goat-tag> [<chart-version>]
#   ./deploy/helm/bump.sh v3.2.1
# Without <chart-version>: a GOAT release with the current appVersion's
# major.minor raises the chart's patch version, any other release its minor
# version. The current appVersion as <goat-tag> releases only the README's
# "Unreleased" row (a chart-only release), as a patch version.
# BUMP_ROOT points it at another copy of the repository (bump-check.sh).
set -euo pipefail

root=${BUMP_ROOT:-$(cd "$(dirname "$0")/../.." && pwd)}
chart="$root/deploy/helm/goat"
die() { echo "bump.sh: $*" >&2; exit 1; }

[ $# -ge 1 ] && [ $# -le 2 ] \
  || die "Usage: deploy/helm/bump.sh <goat-tag> [<chart-version>], e.g. deploy/helm/bump.sh v3.2.1"
tag=$1

# vercmp A B, both MAJOR.MINOR.PATCH: prints -1, 0 or 1
vercmp() {
  local IFS=. a b i
  read -r -a a <<< "$1"
  read -r -a b <<< "$2"
  for i in 0 1 2; do
    if [ "${a[i]}" -lt "${b[i]}" ]; then echo -1; return; fi
    if [ "${a[i]}" -gt "${b[i]}" ]; then echo 1; return; fi
  done
  echo 0
}
field() { awk -v k="$1:" 'index($0, k) == 1 {gsub(/"/, "", $2); print $2; exit}' "$chart/Chart.yaml"; }

[ -f "$chart/Chart.yaml" ] || die "deploy/helm/goat/Chart.yaml not found under $root"
[ -f "$chart/README.md" ] || die "deploy/helm/goat/README.md not found under $root"
cur_ver=$(field version)
cur_app=$(field appVersion)
semver='^[0-9]+\.[0-9]+\.[0-9]+$'

[[ ${tag#v} =~ $semver && $tag == v* ]] || die "GOAT tag $tag is not vMAJOR.MINOR.PATCH (e.g. v3.2.1)"
[[ ${cur_app#v} =~ $semver && $cur_app == v* ]] \
  || die "Chart.yaml's appVersion $cur_app is not vMAJOR.MINOR.PATCH: edit it by hand"
unreleased=$(grep -c '^| Unreleased |' "$chart/README.md" || true)
[ "$unreleased" -le 1 ] || die "deploy/helm/goat/README.md has $unreleased \"Unreleased\" rows, expected at most one"

case $(vercmp "${tag#v}" "${cur_app#v}") in
  -1) die "GOAT tag $tag is lower than Chart.yaml's appVersion $cur_app" ;;
  0) [ "$unreleased" = 1 ] \
       || die "the chart already installs $tag and its README has no \"Unreleased\" row: nothing to release" ;;
esac

if [ $# -eq 2 ]; then
  new_ver=$2
  [[ $new_ver =~ ^[0-9]+\.[0-9]+\.[0-9]+(-[0-9A-Za-z.-]+)?$ ]] \
    || die "chart version $new_ver is not MAJOR.MINOR.PATCH (with an optional -suffix)"
  if [ "$new_ver" = "$cur_ver" ] || [ "$(vercmp "${new_ver%%-*}" "${cur_ver%%-*}")" = -1 ]; then
    die "chart version $new_ver is not higher than Chart.yaml's version $cur_ver"
  fi
else
  [[ $cur_ver =~ $semver ]] || die "Chart.yaml's version $cur_ver is a pre-release: pass the chart version"
  IFS=. read -r major minor patch <<< "$cur_ver"
  IFS=. read -r tag_major tag_minor _ <<< "${tag#v}"
  IFS=. read -r app_major app_minor _ <<< "${cur_app#v}"
  if [ "$tag_major.$tag_minor" = "$app_major.$app_minor" ]; then
    new_ver="$major.$minor.$((patch + 1))"
  else
    new_ver="$major.$((minor + 1)).0"
  fi
fi

# The edits. Each expected line must be found exactly once; nothing is
# written until every file's edit succeeded.
ROOT=$root OLD_VER=$cur_ver NEW_VER=$new_ver OLD_APP=$cur_app TAG=$tag UNRELEASED=$unreleased \
  python3 - <<'PY'
import os
import re
import sys
from pathlib import Path

root = Path(os.environ["ROOT"])
old_ver, new_ver = os.environ["OLD_VER"], os.environ["NEW_VER"]
old_app, tag = os.environ["OLD_APP"], os.environ["TAG"]
had_unreleased = os.environ["UNRELEASED"] == "1"
chart = "deploy/helm/goat"
docs = (
    "apps/docs/docs/self_hosting/kubernetes.md",
    "apps/docs/i18n/de/docusaurus-plugin-content-docs/current/self_hosting/kubernetes.md",
)
edits = {}


def fail(rel: str, what: str) -> None:
    sys.exit(f"bump.sh: {rel}: {what}. Nothing was changed.")


def load(rel: str) -> str:
    path = root / rel
    if not path.is_file():
        fail(rel, "file not found")
    return path.read_bytes().decode("utf-8")


def sub_once(rel: str, text: str, pattern: str, repl, what: str) -> str:
    new, n = re.subn(pattern, repl, text, flags=re.M)
    if n != 1:
        fail(rel, f"expected one {what}, found {n}")
    return new


v_old, a_old = re.escape(old_ver), re.escape(old_app)
install = (rf"^  --version {v_old} \\$", lambda m: f"  --version {new_ver} \\", f'"  --version {old_ver} \\" line')

# Chart.yaml: version, appVersion (its comment stays), a description block
# above the newest one.
rel = f"{chart}/Chart.yaml"
t = load(rel)
t = sub_once(rel, t, rf"^version: *{v_old} *$", lambda m: f"version: {new_ver}", f'"version: {old_ver}" line')
t = sub_once(rel, t, rf'^appVersion: *"?{a_old}"?', lambda m: f'appVersion: "{tag}"', f'"appVersion: {old_app}" line')
if re.search(rf"^  v{re.escape(new_ver)}:$", t, re.M):
    fail(rel, f'the description already has a "v{new_ver}:" block')
newest = re.search(r"^  v\d+\.\d+\.\d+\S*:$", t, re.M)
if not newest:
    fail(rel, 'no "  v<version>:" block in the description')
block = f"  v{new_ver}:\n\n  - Tracks GOAT {tag}.\n"
if had_unreleased:
    block += '  - Changes: see "Compatibility / version history" in the README.\n'
edits[rel] = t[: newest.start()] + block + "\n" + t[newest.start() :]

# Chart README: scope heading, install command, version history.
rel = f"{chart}/README.md"
t = load(rel)
t = sub_once(rel, t, rf"^## Scope \(v{v_old}\)$", lambda m: f"## Scope (v{new_ver})", f'"## Scope (v{old_ver})" heading')
t = sub_once(rel, t, *install)
head = re.search(r"^## Compatibility / version history$", t, re.M)
if not head:
    fail(rel, 'no "## Compatibility / version history" section')
end = re.compile(r"^## ", re.M).search(t, head.end())
end = end.start() if end else len(t)
history = t[head.end() : end]
if re.search(rf"^\| `{re.escape(new_ver)}` \|", history, re.M):
    fail(rel, f"the version history already has a row for {new_ver}")
if had_unreleased:
    # "| Unreleased | <adds> | <notes> |" -> "| `<new>` | GOAT <tag>: <adds> | <notes> |"
    history = sub_once(
        rel,
        history,
        r"^\| Unreleased \| *(\|)?",
        lambda m: f"| `{new_ver}` | GOAT {tag} |" if m[1] else f"| `{new_ver}` | GOAT {tag}: ",
        '"| Unreleased |" row in the version history',
    )
else:
    newest = re.search(r"^\| `\d", history, re.M)
    if not newest:
        fail(rel, "no version row in the version history")
    history = history[: newest.start()] + f"| `{new_ver}` | GOAT {tag} | |\n" + history[newest.start() :]
edits[rel] = t[: head.end()] + history + t[end:]

# Unit tests: the default image tag and the test titles that name it.
images = 0
for path in sorted((root / chart / "tests").glob("*_test.yaml")):
    rel = str(path.relative_to(root))
    t = load(rel)
    t, n = re.subn(rf"(plan4better/goat/[a-z0-9-]+):{a_old}(?![\w.-])", lambda m: f"{m[1]}:{tag}", t)
    t, _ = re.subn(rf"(appVersion ){a_old}(?![\w.-])", lambda m: f"{m[1]}{tag}", t)
    images += n
    edits[rel] = t
if images == 0:
    fail(f"{chart}/tests", f"no unit test expects a default image tag :{old_app}")

# Kubernetes docs: the sentence naming both versions, the install command.
for rel in docs:
    t = load(rel)
    t = sub_once(
        rel,
        t,
        rf"^(.*)\*\*{v_old}\*\*(.*)\*\*{a_old}\*\*(.*)$",
        lambda m: f"{m[1]}**{new_ver}**{m[2]}**{tag}**{m[3]}",
        f"line naming **{old_ver}** and **{old_app}**",
    )
    edits[rel] = sub_once(rel, t, *install)

for rel, text in edits.items():
    path = root / rel
    if path.read_bytes().decode("utf-8") != text:
        path.write_bytes(text.encode("utf-8"))
        print(f"  updated {rel}")
PY

cat <<EOF

Chart $new_ver for GOAT $tag (was $cur_ver for $cur_app). Next:
  1. Review the diff; add detail to Chart.yaml's v$new_ver block and the README row where useful.
  2. ./deploy/helm/check.sh
  3. Commit on a branch ("chore(helm): chart $new_ver for GOAT $tag") and open a pull request.
Merging it into main publishes the chart, once the GOAT $tag images are on ghcr.io.
EOF
