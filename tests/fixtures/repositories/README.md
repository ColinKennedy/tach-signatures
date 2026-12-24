# Repository fixtures

`standalone` is a single Python package with a static version, a `src`
layout, and explicit function and method selectors in `tach.toml`.

The monorepo fixtures use the same three packages to compare two layouts.

- `monorepo-shared` has one root `tach.toml` covering every package.
- `monorepo-per-project` has one `tach.toml` in each package and no root
  Tach config. The plugins package uses a domain-relative interface.

Client and events have their own static versions. A release system assigns
the plugins version outside Git. In both layouts, the fixture hook reads a
local release-state file supplied by the test in place of that system.

The tests copy these baseline files into temporary Git repositories and
commit the proposed changes. They run the CLI in a subprocess and check its
reports and exit codes.
