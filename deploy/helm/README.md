# GOAT Helm chart

The chart itself, with every value and the upgrade notes, is in
[`goat/`](goat/) ([README](goat/README.md)). It is published as
`oci://ghcr.io/plan4better/charts/goat`:

```bash
helm install goat oci://ghcr.io/plan4better/charts/goat \
  --namespace goat --create-namespace --values your-values.yaml --wait --timeout 25m
```

The [Kubernetes page](https://goat.plan4better.de/docs/self_hosting/kubernetes)
of the documentation summarises what the chart includes and what you provide.

## Checks

```bash
./deploy/helm/check.sh       # helm lint, helm unittest, render + kubeconform every goat/ci/values-*.yaml fixture
./deploy/helm/smoke-k3d.sh   # install on a throwaway k3d cluster, upgrade, check every service
```

[`goat/ci/sandbox-probe-job.yaml`](goat/ci/sandbox-probe-job.yaml) checks the sandbox of the
tools workers on a running release; the file says how to run it.

`check.sh` needs Helm 3.20, the helm-unittest plugin 1.1 and kubeconform, the
versions CI pins in [`.github/actions/helm-tools`](../../.github/actions/helm-tools/action.yml),
and python3.
It runs on every pull request that touches `deploy/helm/` and on every push to
`main`, and includes [`bump-check.sh`](bump-check.sh), the test of `bump.sh`.
The smoke test builds a cluster and pulls every GOAT image, so CI runs it only
before publishing a chart and when the
[Helm chart workflow](../../.github/workflows/helm.yml) is started by hand
(*Actions → Helm chart → Run workflow*, on any branch).

## Releases

The chart has its own version (`version` in [`goat/Chart.yaml`](goat/Chart.yaml)),
separate from the GOAT release it installs (`appVersion`, the default tag of
every GOAT image). Changes collect in an "Unreleased" row of the version history
in the [chart README](goat/README.md) until the next chart release.

1. On a branch, run [`bump.sh`](bump.sh) with the GOAT release to install:

   ```bash
   ./deploy/helm/bump.sh v3.2.1          # chart version by rule
   ./deploy/helm/bump.sh v3.2.1 1.0.0    # or a chart version of your choice
   ./deploy/helm/bump.sh v3.2.0          # same GOAT release: the Unreleased row alone
   ```

   It sets `version` and `appVersion`, adds a block to `Chart.yaml`'s
   description, turns the Unreleased row into the new version's row (or adds
   one), and updates the README's install command and the unit tests' default
   image tag. The documentation's Kubernetes page names no version, so a chart
   release leaves it alone. Without a chart version, a GOAT release with the
   same major.minor as the current `appVersion` raises the chart's patch
   version (0.9.0 → 0.9.1), any other its minor version (0.9.3 → 0.10.0). It
   refuses a tag lower than `appVersion`, and the current one when nothing is
   unreleased, and fails without changing anything when a file lacks a line it
   expects.
2. Review the diff, add detail to the description block and the README row
   where useful, run `./deploy/helm/check.sh` and open a pull request.
3. Merge it. The push to `main` finds no tag `helm-<version>` for the new
   version, so the workflow runs the checks, checks that the GOAT images of
   `appVersion` are on ghcr.io and runs the smoke test; only when all pass it
   pushes the package to ghcr.io, signs it with cosign (keyless) and tags the
   commit `helm-<version>`.

A failed run publishes nothing, and the version stays unpublished until a run
passes: re-run it, or merge a fix into `main`. A chart merged before the GOAT
release's images are pushed fails at the image check: re-run the workflow once
[`release.yml`](../../.github/workflows/release.yml) has pushed them.

A GOAT release (`v*` tag) that differs from the chart's `appVersion` at its
commit starts the chart's release by itself, in `release.yml`:

- With the release bot set up and the tag on `main`, it runs `bump.sh` for the
  tag and opens the pull request of steps 1 and 2 (branch
  `chore/helm-chart-<tag>`) as the bot and asks the person who pushed the tag
  for the review; review, extend and merge it. A bump of an earlier release
  that was never merged is closed in favour of the new one. The
  bot is a GitHub App installed on this repository with write access to
  contents and pull requests: its client ID is the variable
  `RELEASE_BOT_CLIENT_ID`, its private key the secret
  `RELEASE_BOT_PRIVATE_KEY`, both of the environment `release-bot`. The
  workflow makes a token from them for the one run, so nothing expires. A pull
  request opened with the workflow's own token would get no checks, hence the
  app. The environment must allow only tags `v*` (deployment branches and
  tags: selected, one rule of type tag), which only organization admins can
  create: as a repository secret the key would be readable by a workflow on
  any branch, and its holder can act as the app.
- Without the bot, for a tag on a side branch, or when one of its steps fails,
  it opens an issue "Release the Helm chart for <tag>" as a reminder.

A chart from a commit that is not on `main` (e.g. a hotfix branch) is
published by pushing its tag by hand, e.g.
`git tag -s helm-0.9.2 -m "helm 0.9.2" && git push origin helm-0.9.2`: the
workflow checks that the tag matches `Chart.yaml` and then runs the same steps.
A chart release creates no GitHub release: the repository's releases are GOAT
releases, and the chart's changes are in the version history of its README.
Every published version is listed on the
[package page](https://github.com/orgs/plan4better/packages/container/package/charts%2Fgoat).

To verify a chart's signature (a chart published from `main` is signed by the
workflow's run on `refs/heads/main`, one published from a tag by its run on
`refs/tags/helm-<version>`):

```bash
cosign verify ghcr.io/plan4better/charts/goat:<version> \
  --certificate-identity-regexp '^https://github.com/plan4better/goat/.github/workflows/helm.yml@refs/(heads/main|tags/helm-)' \
  --certificate-oidc-issuer https://token.actions.githubusercontent.com
```

Chart versions up to 0.5.1 were released from the
[plan4better/charts](https://github.com/plan4better/charts) repository (tags
`goat-<version>`) and are signed by its workflow: use
`--certificate-identity-regexp '^https://github.com/plan4better/charts/.github/workflows/release.yml@'`
for those.
