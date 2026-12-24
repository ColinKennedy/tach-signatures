# Repository fixture tests

[Repository fixtures for the CLI](../designs/repository-fixtures.md) defines
the layouts and coverage gaps.

- Add checked-in fixtures for a standalone package and two monorepos. Give
  one monorepo a single root Tach config and the other a config per package.
- Cover advisory, signal, and enforcement decisions with actual Git refs.
- Exercise independently versioned packages and releases that assign
  versions after merge.
- Verify the expanded suite in both PR test jobs.
