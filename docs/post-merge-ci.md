# Notify downstream users after merge

Run `tach-signatures git` on pushes to the default branch. In `signal` mode
the linter exits 1 when a Tach-exposed API breaks, even if CI will assign the
next package version later. CI can use that result to notify downstream users
and keep the JSON report for the release job.

## Shared check script

Save this as `ci/check-api.sh`. In your project's `ci/notify-downstream`
script, read the top-level `release_units` array in the report. Route each
finding to the affected package's subscribers using the config and manifest
paths. Use the finding's source paths if several packages share a config or
manifest. Include the changed symbol, its old and new signatures when
available, and the merged commit. You can identify a notice by package and
head commit so a CI retry can reuse it.

```sh
#!/bin/sh
set -eu

status=0
tach-signatures git --base "$1" --head "$2" --mode signal \
  --format json > api-breaks.json || status=$?

case "$status" in
  0) ;;
  1)
    if [ "${NOTIFY_ON_MERGE:-1}" = 1 ]; then
      ./ci/notify-downstream api-breaks.json
    fi
    ;;
  *) exit "$status" ;;
esac
```

For example, a notice could say “`client` has a breaking API change in its
next release. Change `client.send(item)` to `client.send(item=item)`.
Release version pending.”

Set `TACH_SIGNATURES_REQUIREMENT` in your CI settings to a pinned pip
requirement from a package index or a Git commit. Use a runner with a Python
version that supports the project's source syntax.

## GitHub Actions

Save as `.github/workflows/api-breaks.yml`. Replace `main` with your default
branch. The workflow uses the branch tips before and after the push, and
skips initial branch creation when there is no previous tip.
[Push event fields](https://docs.github.com/en/webhooks/webhook-events-and-payloads#push).

```yaml
name: Check merged API changes
on:
  push:
    branches: [main]

jobs:
  api-breaks:
    if: ${{ !github.event.created }}
    runs-on: ubuntu-latest
    steps:
      - uses: actions/checkout@v7
        with:
          fetch-depth: 0
      - name: Check for API breaks
        env:
          BASE_SHA: ${{ github.event.before }}
          HEAD_SHA: ${{ github.event.after }}
          TACH_SIGNATURES_REQUIREMENT: ${{ vars.TACH_SIGNATURES_REQUIREMENT }}
        run: |
          python3 -m venv .ci-venv
          export PATH="$PWD/.ci-venv/bin:$PATH"
          python -m pip install "$TACH_SIGNATURES_REQUIREMENT"
          sh ci/check-api.sh "$BASE_SHA" "$HEAD_SHA"
      - uses: actions/upload-artifact@v7
        with:
          name: api-breaks
          path: api-breaks.json
```

The checkout fetches history so both Git refs are available. The upload
step stores the report for the release workflow.
[Checkout history](https://github.com/actions/checkout#fetch-all-history-for-all-tags-and-branches) ·
[Upload artifact](https://github.com/actions/upload-artifact#upload-an-individual-file-unzipped).

## GitLab CI

Add this job to `.gitlab-ci.yml`. It runs in default-branch push pipelines
with a known previous commit.
[Predefined GitLab variables](https://docs.gitlab.com/ci/variables/predefined_variables/).

```yaml
api-breaks:
  image: python:3.13-bookworm
  variables:
    GIT_DEPTH: "0"
  rules:
    - if: '$CI_PIPELINE_SOURCE == "push" && $CI_COMMIT_BRANCH == $CI_DEFAULT_BRANCH && $CI_COMMIT_BEFORE_SHA != "0000000000000000000000000000000000000000"'
  script:
    - python -m pip install "$TACH_SIGNATURES_REQUIREMENT"
    - sh ci/check-api.sh "$CI_COMMIT_BEFORE_SHA" "$CI_COMMIT_SHA"
  artifacts:
    paths:
      - api-breaks.json
```

`GIT_DEPTH: "0"` disables shallow history, and GitLab saves the report as a
job artifact. [Git history depth](https://docs.gitlab.com/ci/pipelines/settings/#limit-how-much-git-history-gitlab-cicd-fetches) ·
[Job artifacts](https://docs.gitlab.com/ci/jobs/job_artifacts/).

## Notify when a version is published

Set `NOTIFY_ON_MERGE=0` on the check job to collect the report and defer
notification. After publication, have the release job read the artifact,
join findings to the published versions by package, and include those
versions in the notices. When a release includes multiple merges, compare
each package's previous published Git ref with its new release commit and
route the findings for that package. A version-only commit's push comparison
may have an empty report even when the release includes earlier API breaks.
