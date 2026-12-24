# Initial linter implementation

[Tach-selected signature checks](../designs/tach-signature-checks.md) defines
the public surface, compatibility rules, and release policy. Work lives on
`feat/tach-signatures` for a later PR.

## Deliverables

- [x] Create the standalone CLI package. Its Tach interface exports no
  Python symbols.
- [x] Read both Git snapshots without checking out source. Discover nested
  configs and support explicit config paths and shared monorepo configs.
- [x] Resolve lapsed module patterns, bare regex and qualified member globs,
  domain-relative declarations, and privata's literal interface pairs.
- [x] Report removed callables and incompatible function and method
  signatures. Cover compatible additions and preserve distinct symbols in
  independently versioned packages.
- [x] Provide advisory, signal, and enforcement modes. Read static package
  versions by default and let external hooks evaluate versions or a release
  approval when versions are assigned later.
- [x] Make native Griffe and pidiff workflows opt-in through independent
  install extras. Keep both outside the default install.
- [x] Put Git snapshot options under `tach-signatures git` and document
  post-merge notifications for GitHub Actions and GitLab CI.
- [x] Verify the branch on Python 3.11 and the current Python, run the style
  checks, and build the distribution.

## Acceptance checks

Run `uv run --all-extras pytest` for Git snapshot cases, signature
compatibility, and backend dispatch. Run
`uv run --isolated --python 3.11 --all-extras pytest` to check the minimum
interpreter. Run `uv run ruff check`, `uv run ruff format --check`, and
`uv build`. A static `1.2.0` to `1.3.0` bump must pass minor enforcement and
fail major enforcement. In a monorepo, bumping one package must never
satisfy an affected sibling's release requirement.
