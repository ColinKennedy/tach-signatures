# Working on tach-signatures

Write all feature designs and ideas as individual Markdown files under
[docs/designs](docs/designs/README.md). Record the intended behavior, examples,
and decisions there as the design changes.

Keep implementation plans and planning information in
[docs/plans](docs/plans/README.md). Link a plan to its design when one exists.

The supported interface is the CLI. Keep the Python API empty in
[`tach.toml`](tach.toml).

Run `uv run pytest` for the offline suite. Run `uv run --all-extras pytest`
to exercise the optional package backends too.

Run `uv run --locked ruff check .`, `uv run --locked mypy --strict`,
`uv run --locked privata`,
`uv run --locked deadcode src --tach-config tach.toml`, and
`uv run --locked colint src tests/*.py` before opening a PR.
The mypy configuration rejects `Any` in application code.
