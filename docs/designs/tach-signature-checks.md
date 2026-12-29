# Tach-selected API checks

See the [implementation plan](../plans/initial-linter.md).

Changing `def _send(self, item)` to `def _send(self, *, item)` breaks a
downstream positional call when an interface exposes `Client._send`. The
starting workflow runs privata and deadcode on one revision at a time. Those
checks do not compare the Python call contract or require a release bump.
A useful check finds the same declared callables across Git snapshots, reports
what changed, and can verify or recommend a release bump for each affected
package without assuming how that package gets its version.

## Interface selection

Inspected privata at `16cc3f8` and lapsed at `0836db6`. Privata uses literal
module/name pairs and falls back to `src` when source roots are omitted.
Lapsed uses dotted module patterns, anchored Rust regex for bare names,
class/member globs, domain-relative selectors and the longest source root.
The check will cover both selection rules, including their different default
roots. See [class members](#class-members) for what listing a class covers.

## Argument compatibility

Adding `/` or `*` breaks compatibility when it restricts an existing argument.
Removing either marker is safe if previously valid calls keep their bindings.
Adding an optional argument follows the same rule. Removing one breaks callers
that supply it. For example, `read(size=2)` fails after `read(size=1)` becomes
`read()`. The [CLI examples](../../tests/test_cli.py) exercise these cases on
one exposed class, including a positional-only name also used in `**kwargs`.

## Class members

Version 0.1 checked a method only when an entry matched the method itself. A
project that listed `Client` could add a required argument to
`Client.__init__` or `Client.send` and pass. Listing the class now covers its
constructor, public methods and public nested classes. Private members need an
entry, so internal refactoring does not demand a release bump. A private
method needs an exact name (`Client._send` or bare `_send`) or a member
glob beginning with an underscore (`Client._*` or `Client._send_*`).
Neither `Client.*` nor the bare regex `.*` opts into private methods.
`__init__`, `__new__` and `__call__` remain public.
[Listing a method](class-method-selection.md) replaces the class entry.

Dataclass, `NamedTuple` and `TypedDict` constructors have no `def` in the
source, so they are built from the annotated fields. A class with no
`__init__` whose bases can all be read is treated as taking no arguments, which
makes adding a required one visible. Where the source does not say what the
constructor is (bases outside the source roots, protocols, unknown class
decorators) nothing is guessed.

## Changes beyond call shape

The check stays static: it parses Git blobs and imports nothing. Re-exported
names, base classes, class attributes, enum members and type aliases are part
of what a caller depends on, so they are followed and compared too.

Every difference is reported. Differences that cannot break a caller are notes
and need no version bump.

An exception a function raises is part of its API. Only the function's own
`raise` statements count. Following calls would report changes in code the
function merely uses. A newly raised class is breaking even when it subclasses
one raised before; comparing hierarchies is left until that proves noisy.

Projects that list classes get more findings than before, so this is 0.2.0.

## Existing options

Griffe statically checks packages for API breakage. pidiff compares installable
packages and checks SemVer. Neither tool's documented workflow selects API
through Tach or provides this project's release hook. Keep those workflows
available as optional CLI backends and keep their dependencies out of the
default install.

## Implementation

Read Git blobs and working-tree files without checking out revisions. Match
exposure independently in both snapshots so removing a public symbol from
its interface is visible. Repository fixtures exercise one config, separate
package configs, and a shared config with independently versioned packages.

The default policy uses the nearest package manifest on each side. A hook
can replace that policy and use external versions or release decisions.
Advisory, signal and enforcement modes use the same findings.

The CLI uses `tach-signatures git` for Git snapshots, so `--base` and `--head`
belong to the command that compares Git refs. The
[post-merge CI guide](../post-merge-ci.md)
shows how CI can use signal mode to notify downstream users before a version
exists or attach the findings to a published release.

The first 33 offline tests passed, including command dispatch to both optional
backends. Review of the first implementation found two potential false
positives. Moving a unique import path between source roots looked like a
removal, and renaming a positional-only parameter while allowing a keyword
looked like incompatible rebinding. The updated comparison covers both
cases with regression tests.

The Rust regex binding `regex-rs` failed to build locally because its source
distribution was missing project version metadata. The working implementation
uses `regexrs-py` for the same underlying Rust regex syntax lapsed uses.

## Verified behavior

The original 37 tests passed on Python 3.11 and 3.14. Ruff, privata,
`deadcode src --tach-config tach.toml`, and `uv build` passed. A default
install contained neither optional backend. See the
[implementation plan](../plans/initial-linter.md#acceptance-checks) for the
verification commands.

Griffe detected a positional-to-keyword-only change in a package with no
Tach config. On Linux under WSL, pidiff detected a removed argument between
local wheels versioned `1.0.0` and `1.0.1`, proposed `2.0.0`, and its exit
status `99` was preserved. pidiff 1.x uses POSIX virtual environment paths
and needs `pkg_resources` in the environments it creates. The optional
backend seeds a compatible setuptools version for that workflow.

After moving snapshot options to the `git` subcommand, all 38 tests passed
on Python 3.14. Both documented CI examples parsed as YAML. A Linux smoke
test ran their shared script against real Git commits and verified no
notification on a clean comparison, immediate notification on a break,
deferred notification with a saved JSON report, and error propagation for
an invalid ref.
