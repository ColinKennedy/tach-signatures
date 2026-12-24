# PR checks and releases

The repository has local checks and a version policy, but GitHub currently
has no workflow to run them or publish a release. If a PR changes
`Client.send(item)` to `Client.send(*, item)` on a Tach-exposed interface,
the status check should fail until the same merge result moves the package
to a new major release line. Ordinary PRs should still pass.

Run validation on PRs targeting `master` before merge. Use the merge commit
GitHub constructs for testing so both the API and the version are evaluated
as they would land. Run publishing on pushes to `master`, which is how a
merged PR arrives there. Keep the project's own Tach interface empty because
it exposes a CLI. A Git fixture with a declared interface exercises the
version gate.

PR #1 initially ran the four linters and the API SemVer check. A dedicated
pytest job runs the offline suite on Python 3.11 and the latest stable Python
3 release for every PR targeting `master`. The stable job uses the
`actions/setup-python` range `3.x` with `check-latest` enabled. Both jobs
install the Griffe and pidiff extras so the backend tests run.

## Release setup

Configure a [PyPI Trusted Publisher](https://docs.pypi.org/trusted-publishers/)
for the `tach-signatures` project. Use repository owner `ColinKennedy`,
repository `tach-signatures`, workflow `release.yml`, and environment `pypi`.
Use a pending publisher for a first PyPI release.

The release runs on `push`, not `pull_request_target`, because
[PyPI rejects `pull_request_target` tokens](https://docs.pypi.org/trusted-publishers/troubleshooting/).
A direct push to `master` with a new version therefore also publishes.

The first `0.1.0` attempt used `pull_request_target` and failed before
uploading, after it had tagged `v0.1.0`. A version whose tag points at another
commit is skipped, so `0.1.1` is the first version published to PyPI.

The build checks out the pushed commit. The publishing job reserves
the version tag before the PyPI upload so another merge with the same version
cannot associate that release with a different commit. Rerunning the original
job can finish after a partial upload or an interrupted GitHub draft.

GitHub returned HTTP 403 for branch protection and repository rulesets on
this private repository's current plan. `API SemVer` reports a failed PR
check for a breaking API change with an insufficient bump. Requiring that
check for the merge button needs a plan or repository visibility that
supports branch protection.

## Verification

The four lint commands passed on Windows and on Linux with Python 3.11.
Mypy ran with strict mode and rejected implicit, imported, and explicit
`Any` types. All 38 offline tests passed. Actionlint accepted all three
workflows, and `uv build` created the wheel and source distribution.

A local Git fixture changed `send(item)` to `send(*, item)`. The PR check
failed for `1.2.0` to `1.3.0` and passed for `1.2.0` to `2.0.0`. The release
workflow's version and tag steps were exercised locally for a new version,
a retry on the same tagged commit, an unchanged version on a later commit,
and a GitHub draft retry. Actual publication requires a push to `master` and
the PyPI Trusted Publisher configuration.
