# Repository fixture tests

[Repository fixtures for the CLI](../designs/repository-fixtures.md) defines
the layouts and coverage gaps.

- Add checked-in fixtures for a standalone package and a monorepo with
  shared and nested Tach configs.
- Cover advisory, signal, and enforcement decisions with actual Git refs.
- Exercise independently versioned packages and releases that assign
  versions after merge.
- Verify the expanded suite in both PR test jobs.
