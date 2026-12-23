# Repository fixtures for the CLI

The initial suite covers signature shapes and builds small Git trees inline.
It leaves the full repository and release workflows hard to see in one place.
For example, a PR can break interfaces in two packages sharing a Tach config.
A major bump for the client must leave the events package's check failing.

Keep a conventional Python package and a monorepo in
[`tests/fixtures/repositories`](../../tests/fixtures/repositories/README.md).
Copy a fixture into a fresh Git repository for each case. Run the installed
CLI against commits and assert stderr, JSON, and exit status as applicable.

## Workflow cases

| Repository | Case | Expected CI behavior |
| --- | --- | --- |
| Standalone | The same exposed method breaks in all three modes | Warn succeeds with a diagnostic. Signal and enforcement fail with exit 1. |
| Standalone | Patch, minor, or major version bump accompanies a break | The configured bump policy decides whether enforcement passes. |
| Standalone | A private helper changes, or an optional argument is added | Enforcement passes without a version bump. |
| Standalone | An export is removed, or only the worktree changes | A removed export is a break. The selected Git snapshot determines whether an uncommitted edit is visible. |
| Standalone | A checked module contains invalid Python | The check returns exit 2, including in warning mode. |
| Monorepo | Two packages share a config and break in one commit | Each needs its own sufficient bump. Signal mode still reports a break after both bumps pass. |
| Monorepo | A nested config exposes a method through a domain selector | Discovery finds the nested config. Explicit selection from a package subdirectory scopes the report. |
| Monorepo | The release service assigns a version after merge | Signal works before the version exists. Enforcement accepts a hook's approval and fails for a pending or insufficient decision. |
| Proposed merge | The target branch already increased its major version | The new breaking change requires another major bump from the target branch's current release line. |

These cases supplement the small signature and pattern tests. They cover the
paths and release data that a caller supplies to the CLI.
