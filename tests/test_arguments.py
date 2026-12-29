"""Adding an optional argument passes. Removing one, or restricting how to pass one, fails."""

import json

import pytest
from test_cli import commit, git, project, write

from tach_signatures.cli import main
from tach_signatures.signatures import differences
from tach_signatures.surface import extract
from tach_signatures.tach import Interface, Selection


def reasons(old, new):
    """List why changing one signature to another breaks callers."""
    selection = Selection(".", "api", (Interface(None, ("f",)),), frozenset())
    before, after = (
        dict(extract(f"def f({args}): pass".encode(), "api.py", selection))["f"]
        for args in (old, new)
    )

    return differences(before, after)


# Each pair is a signature and the same signature with one more optional argument.
OPTIONAL = [
    ("", "a=1"),
    ("a", "a, b=1"),
    ("a", "a, b: int = 1"),
    ("a, /", "a, b=1, /"),
    ("a, /", "a, /, b=1"),
    ("a", "a, *, b=1"),
    ("*, a", "*, a, b=1"),
    ("*, a", "*, b=1, a"),
    ("a", "a, *args"),
    ("a", "a, **kwargs"),
]


@pytest.mark.parametrize(("without", "with_optional"), OPTIONAL)
def test_adding_an_optional_argument_passes(without, with_optional):
    """A new argument with a default is compatible."""
    assert not reasons(without, with_optional)


@pytest.mark.parametrize(("without", "with_optional"), OPTIONAL)
def test_removing_an_optional_argument_fails(without, with_optional):
    """Removing an argument breaks callers that pass it."""
    assert reasons(with_optional, without)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("a", "a, /"),
        ("a=1", "a=1, /"),
        ("a, b", "a, /, b"),
        ("a", "*, a"),
        ("a=1", "*, a=1"),
        ("a, b=1", "a, *, b=1"),
        ("a, *args, b=1", "a, /, *args, b=1"),
    ],
)
def test_adding_a_slash_or_star_fails(old, new):
    """Restricting how an argument is passed is breaking."""
    assert reasons(old, new)


@pytest.mark.parametrize(
    ("old", "new"),
    [("a, /", "a"), ("*, a", "a"), ("a, /, b", "a, b"), ("a, *, b=1", "a, b=1")],
)
def test_removing_a_slash_or_star_passes(old, new):
    """Allowing more ways to pass an argument is compatible."""
    assert not reasons(old, new)


def _versions(template, adding):
    optional = "    b: int = 1\n" if "dataclass" in template else ", b=1"
    versions = [template.format(""), template.format(optional)]

    return versions if adding else versions[::-1]


@pytest.mark.parametrize(("adding", "status"), [(True, 0), (False, 1)])
@pytest.mark.parametrize(
    ("symbol", "template"),
    [
        ("api.send", "def send(value{}): pass\n"),
        ("api.Client.run", "class Client:\n    def run(self{}): pass\n"),
        ("api.Client.run", "class Client:\n    @staticmethod\n    def run(value{}): pass\n"),
        ("api.Client.__init__", "class Client:\n    def __init__(self{}): pass\n"),
        (
            "api.Client.__init__",
            "from dataclasses import dataclass\n@dataclass\nclass Client:\n    a: int\n{}",
        ),
    ],
)
def test_enforce_mode(tmp_path, capsys, symbol, template, adding, status):
    """Enforce mode exits according to the kind of change."""
    old, new = _versions(template, adding)
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Regression tests")
    git(tmp_path, "config", "user.email", "tests@example.org")
    project(tmp_path)
    write(
        tmp_path,
        "tach.toml",
        'source_roots = ["src"]\n[[interfaces]]\nfrom = ["api"]\nexpose = ["send", "Client"]\n',
    )
    write(tmp_path, "src/api.py", old)
    commit(tmp_path)
    write(tmp_path, "src/api.py", new)

    command = ["git", "--repo", str(tmp_path), "--base", "HEAD", "--mode", "enforce"]
    assert main([*command, "--format", "json"]) == status
    report = json.loads(capsys.readouterr().out)
    assert report["breaking"] is not adding
    broken = {
        finding["symbol"]
        for unit in report["release_units"]
        for finding in unit["findings"]
        if finding["breaking"]
    }
    expected = {symbol}

    if "dataclass" in template:
        # A dataclass field is an attribute as well as a constructor argument.
        expected.add("api.Client.b")

    assert broken == (set() if adding else expected)
