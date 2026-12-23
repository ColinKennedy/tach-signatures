# PR checks and releases

See [PR checks and releases](../designs/pr-checks-and-releases.md) for the
event and version policy.

- [x] Run privata, deadcode, Ruff, and strict mypy on PRs targeting `master`.
- [x] Run pytest with both optional backends on Python 3.11 and the latest
  stable Python 3 release on PRs targeting `master`.
- [x] Run the CLI's major-version enforcement against the proposed merge.
- [x] Add the workflow that builds and publishes new versions to PyPI and
  GitHub after merge.
- [x] Verify workflows, lint and type checks, and the major-bump gate locally.
