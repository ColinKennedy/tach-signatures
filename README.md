# tach-signatures

Detect breaking changes to Python functions and methods declared in
`tach.toml`. Use the result as a review warning, a CI signal, or a requirement
to make a breaking release. The supported interface is the CLI.

## Compare two snapshots

Install from this checkout with `uv tool install .` or `pip install .`.
Git and Python 3.11 or newer are required. Run with a Python version that can
parse the source grammar used by the project being checked.

```sh
tach-signatures git --base v1.4.0
tach-signatures git --base origin/main --head HEAD --mode enforce
tach-signatures git --base origin/main --head HEAD --mode signal --format json
```

`--base` is the old commit, branch, or tag. `--head` defaults to the working
tree, including tracked edits, deletions and unignored new files. Pass an
explicit commit for reproducible CI. For PR-only changes, use the PR merge
base as `--base`. For release checks, use the previous release ref. The command
reads Git objects directly and does not check out code or import target modules.

Configs named `tach.toml` are discovered at any depth in either snapshot.
Repeat `--tach-config path/to/tach.toml` to select particular projects or a
custom filename. Paths are relative to the Git root. Use `--repo` to run from
another directory. A config removed in the new snapshot still has its old
interface checked. Source roots can point to sibling projects in the same
Git repository.

## Declare the public callables

```toml
source_roots = ["src"]

[[interfaces]]
from = ["example.api", "example.plugins.**"]
expose = ["send", "_build", "read_.*", "Client._send", "*Plugin.handle_*"]
```

The match rules follow lapsed's `deadcode --tach-config` and include privata's
literal module/name pairs. The most specific source root wins in lapsed's
module lookup. With no configured roots, lapsed uses the config directory
and privata also looks for literal pairs under `src` when present.

- `from` selects dotted modules. `*` stays within a single component and
  `**` can cross dots. `example.**` matches descendants of `example`. Omit
  `from` to match all modules.
- Bare `expose` entries use anchored Rust regex, so `read_.*` matches names
  beginning with `read_`. `Class.member` entries also match case-sensitive
  shell globs on each half, including `*`, `?` and character classes.
- Under a source root, `tach.domain.toml` can add interfaces. Its `from`
  selectors are domain-relative. `""` selects the domain itself and
  `//module.path` selects an absolute module.
- Any matched name is public, including underscore-prefixed functions and
  methods. To expose methods, match the methods themselves, such as
  `Client.*`. Listing a class alone leaves its methods outside the interface.
  A module's `unchecked` flag does not override declared exposure.

The linter reports removal, previously accepted calls that can fail or bind
to a different argument, changed defaults, annotations or generic parameters,
and changes to method binding or sync/async/generator kind. A new optional
parameter is compatible when existing calls keep their bindings. Changed
annotation expressions and defaults are treated conservatively. The check
works on Python source definitions, including overloads and methods of nested
classes. It does not resolve imported re-exports, inherited or generated
methods, arbitrary decorator effects, type equivalence, or changes within the
body. Use a package backend when its inspection model better fits your API.

## CI and version policy

| Mode | Exit 0 | Exit 1 |
| --- | --- | --- |
| `warn` (default) | Findings are advisory | |
| `signal` | No breaking changes | Any breaking change, regardless of version |
| `enforce` | No breaking changes or every release unit meets policy | Any insufficient or unknown release decision |

Invalid inputs, unreadable snapshots and failed hooks return 2 in every mode.
Human-readable findings go to stderr. `--format json` writes a single
versioned JSON report on stdout. CI can use `breaking` or exit 1 in signal mode
to route a notification, and review can use warning mode even if versions will
only exist after merge.

For monorepos that assign versions after merging, see the
[GitHub Actions and GitLab CI notification examples](docs/post-merge-ci.md).
They show how to notify package subscribers on the merge or after publication.

By default the check finds the nearest `pyproject.toml` for each affected
file in each snapshot and reads `[project].version`. Independently versioned
packages in a monorepo are checked separately. The first numeric component
must increase with `--bump major`. Use `--bump minor` if a change to the second
component can also mark a breaking release. It accepts a major increase too.
An unchanged release line, including a patch-only change, is insufficient.
Missing or unsupported versions leave the decision unknown and produce a
release recommendation. Use a hook for a different version convention.

### Provide version discovery and a custom policy

```sh
tach-signatures git --base origin/main --head HEAD --mode enforce \
  --version-hook python --hook-arg ci/release_policy.py
```

The executable runs from the Git root without shell expansion. Pass arguments
individually with `--hook-arg`, using `--hook-arg=--flag` for values that start
with a dash. It receives a JSON object on stdin once per affected config and
manifest pair. If no manifest exists, the config is the release unit. The
hook can use finding paths to apply a repository-specific package layout.

| Request field | Value |
| --- | --- |
| `schema_version` | Protocol version, currently `1` |
| `repository` | Absolute repository path |
| `base`, `head` | Objects with `ref`, resolved `commit`, and discovered `version`; the last two can be null |
| `config` | Repository-relative path to the Tach config |
| `base_manifest`, `head_manifest` | Repository-relative version file paths or null |
| `suggested_bump` | The requested `major` or `minor` policy |
| `findings` | Symbol, config, reasons, and old/new file, line and signature for each change |

Return exit 0 with one JSON object on stdout containing a `status` and
`message`. Optionally include string-valued `base_version` and `head_version`.
Use `satisfied` if the release policy is met, `insufficient` if it fails, or
`unknown` if the hook cannot decide. A hook can read Git tags or release
metadata, enforce a checked release marker before the next version is
assigned, or leave the recommendation for review. Run a trusted hook from
the CI configuration when checking changes from contributors.

## Optional package backends

```sh
uv tool install '.[griffe,pidiff]'
tach-signatures griffe check example --against v1.4.0
tach-signatures pidiff -r example .
```

Install either extra independently. These subcommands forward arguments,
output and exit status to the installed backend, using its package-selection
and reporting rules. They can run without a Tach config.
Run pidiff on a POSIX system such as Linux or WSL. Its package comparison
uses POSIX virtual environment paths and installs the packages being checked.
[Griffe checks package APIs](https://mkdocstrings.github.io/griffe/latest/guide/users/checking/).
[pidiff checks the SemVer impact for pip-installable packages](https://rohanpm.github.io/pidiff/).

Run the linter's offline regression tests with `uv run pytest`.

## Repository checks and releases

PRs targeting `master` run pytest with both optional backends on Python 3.11
and the latest stable Python 3 release. They also run Ruff, strict mypy,
privata, deadcode, and `tach-signatures git --mode enforce --bump major`.
The API check compares the base with GitHub's proposed merge. A breaking
change to an exposed callable requires a higher major version in
`pyproject.toml`.

When a PR merges into `master`, the resulting push runs the release workflow,
which builds the wheel and source distribution from that commit. For a new
version, it tags that commit as `v<version>`, publishes the distributions to
PyPI, then creates a GitHub release with the same files. If publishing fails after the tag is
created, rerun the original release workflow to continue publishing that
version. [PR checks and release setup](docs/designs/pr-checks-and-releases.md).
