# Repository fixtures

`standalone` is a single Python package with a static version, a `src`
layout, and explicit function and method selectors in `tach.toml`.

`monorepo` has a shared Tach config covering independently versioned client
and events packages. The plugins package has its own Tach config and a
domain-relative interface. Its release system assigns the version outside
the repository. The fixture's hook reads a local release-state file supplied
by each test in place of that system.

The tests copy these baseline files into temporary Git repositories and
commit the proposed changes. They run the CLI in a subprocess and check its
reports and exit codes.
