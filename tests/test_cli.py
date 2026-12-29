"""Test the command line against temporary Git repositories."""

import json
import subprocess
import sys

import pytest

from tach_signatures.cli import main

FOO = """
class Foo:
    def __init__(self, value): pass
    def bar(self, value): pass
    def _bar(self, value): pass
    def other(self, value): pass
"""


def git(root, *args):
    """Run Git in a test repository."""
    return subprocess.run(
        ["git", "-C", str(root), *args], check=True, capture_output=True, text=True
    ).stdout.strip()


def write(root, name, text):
    """Write a file, creating its folders."""
    path = root / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")


def commit(root):
    """Commit everything and return the commit id."""
    git(root, "add", "-A")
    git(root, "commit", "-qm", "test snapshot")

    return git(root, "rev-parse", "HEAD")


def project(root, prefix="", version="1.2.0"):
    """Create a package with one public module."""
    write(
        root,
        prefix + "tach.toml",
        """
source_roots = ["src"]
[[interfaces]]
from = ["api"]
expose = ["send", "Client._send", "*Plugin.handle_*", "read_.*"]
""",
    )

    if version:
        manifest(root, prefix, version)

    write(root, prefix + "src/api.py", "def send(value): pass\n")


def manifest(root, prefix, version):
    """Write a package's ``pyproject.toml``."""
    write(root, prefix + "pyproject.toml", f'[project]\nversion = "{version}"\n')


@pytest.fixture
def repo(tmp_path):
    """Provide a repository with one committed project."""
    git(tmp_path, "init", "-q")
    git(tmp_path, "config", "user.name", "Regression tests")
    git(tmp_path, "config", "user.email", "tests@example.org")

    return tmp_path


# The output only exists after main() runs, so a caller cannot pass it in.
def check(repo, capsys, *args, base="HEAD", status=0):  # colint: ignore[API-002]
    """Run the ``git`` command and parse its JSON report."""
    assert main(["git", "--repo", str(repo), "--base", base, "--format", "json", *args]) == status

    return json.loads(capsys.readouterr().out)


@pytest.mark.parametrize(
    ("entry", "expected"),
    [
        ("Foo", {"__init__", "send"}),
        ("Foo.*", {"__init__", "send"}),
        (".*", {"__init__", "send"}),
        ("Foo.send", {"send"}),
        ("Foo._send", {"_send"}),
        ("_send", {"_send"}),
        ("Foo._*", {"__init__", "_send", "_reset"}),
        ("Foo._s*", {"_send"}),
        ("Other._*", set()),
    ],
)
def test_private_methods_require_an_explicit_selection(repo, capsys, entry, expected):
    """Change every signature and check exactly which changes reach the CLI."""
    project(repo)
    write(
        repo,
        "tach.toml",
        f"""source_roots = ["src"]
[[interfaces]]
from = ["api"]
expose = ["{entry}"]
""",
    )
    source = """
class Foo:
    def __init__(self, value): pass
    def send(self, value): pass
    def _send(self, value): pass
    @staticmethod
    def _reset(value): pass
"""
    write(repo, "src/api.py", source)
    commit(repo)
    write(repo, "src/api.py", source.replace("value", "value, required"))

    report = check(repo, capsys)
    findings = {item["symbol"] for unit in report["release_units"] for item in unit["findings"]}
    assert findings == {f"api.Foo.{name}" for name in expected}
    assert report["breaking"] == bool(expected)


def test_class_call_compatibility_in_enforce_mode(repo, capsys):
    """An existing caller may pass an optional argument or rely on how it binds."""
    project(repo)
    write(
        repo,
        "tach.toml",
        'source_roots = ["src"]\n[[interfaces]]\nfrom = ["api"]\nexpose = ["Client"]\n',
    )
    write(
        repo,
        "src/api.py",
        """
class Client:
    def __init__(self, host): pass
    def send(self, message): pass
    def read(self, size=1): pass
    def connect(self, host, /): pass
    def close(self, *, wait=True): pass
    def ping(self): pass
    def forward(self, key, /, **kwargs): pass
""",
    )
    commit(repo)
    write(
        repo,
        "src/api.py",
        """
class Client:
    def __init__(self, host, /): pass
    def send(self, *, message): pass
    def read(self): pass
    def connect(self, host): pass
    def close(self, wait=True): pass
    def ping(self, *, timeout=None): pass
    def forward(self, key, **kwargs): pass
""",
    )

    report = check(repo, capsys, "--mode", "enforce", status=1)
    (unit,) = report["release_units"]
    assert {
        "api.Client.__init__",  # Client(host="example")
        "api.Client.send",  # client.send("hello")
        "api.Client.read",  # client.read(size=2)
        "api.Client.forward",  # client.forward("route", key="payload")
    } == {item["symbol"] for item in unit["findings"] if item["breaking"]}


def expose(repo, *entries):
    """Write a config that exposes the entries from ``api``."""
    listed = ", ".join(f'"{entry}"' for entry in entries)
    write(
        repo,
        "tach.toml",
        f'source_roots = ["src"]\n[[interfaces]]\nfrom = ["api"]\nexpose = [{listed}]\n',
    )


@pytest.mark.parametrize("definition", ["api.py", "impl.py"])
@pytest.mark.parametrize(
    ("entries", "expected", "warned"),
    [
        (("Foo",), {"__init__", "bar", "other"}, False),
        (("Foo.bar",), {"bar"}, False),
        (("Foo", "Foo.bar"), {"bar"}, True),
        (("Foo", "Foo._bar"), {"_bar"}, True),
        (("Foo", "Foo.*"), {"__init__", "bar", "other"}, True),
    ],
)
def test_listed_methods_replace_the_class_and_warn(
    repo, capsys, definition, entries, expected, warned
):
    """A class defined or re-exported in ``api`` is narrowed, with a warning."""
    expose(repo, *entries)

    if definition != "api.py":
        write(repo, "src/api.py", "from impl import Foo\n")

    write(repo, f"src/{definition}", FOO)
    commit(repo)
    write(repo, f"src/{definition}", FOO.replace("value", "value, required"))

    assert 0 == main(["git", "--repo", str(repo), "--base", "HEAD", "--format", "json"])
    output = capsys.readouterr()
    units = json.loads(output.out)["release_units"]
    found = {item["symbol"] for unit in units for item in unit["findings"]}
    assert {f"api.Foo.{name}" for name in expected} == found
    assert warned == ('"Foo" is ignored' in output.err)


def test_ignored_class_warning_names_the_entries(repo, capsys):
    """The warning says which entries replaced the class, without failing."""
    expose(repo, "Foo", "Foo.bar", "Foo._bar")
    write(repo, "src/api.py", FOO)
    commit(repo)

    assert 0 == main(["git", "--repo", str(repo), "--base", "HEAD", "--mode", "enforce"])
    error = capsys.readouterr().err
    assert "src/api.py:2: warning [ignored-class] api.Foo" in error
    assert 'tach.toml: "Foo" is ignored because "Foo._bar", "Foo.bar"' in error


def test_narrowing_a_class_reports_the_dropped_methods(repo, capsys):
    """Methods that stop being public count as removed."""
    expose(repo, "Foo")
    write(repo, "src/api.py", FOO)
    commit(repo)
    expose(repo, "Foo", "Foo.bar")

    (unit,) = check(repo, capsys)["release_units"]
    removed = {item["symbol"] for item in unit["findings"] if item["code"] == "removed"}
    assert {"api.Foo", "api.Foo.__init__", "api.Foo.other"} == removed


def test_signature_detection_and_modes(repo, capsys):
    """Each mode exits according to the changes found."""
    project(repo)
    old = """
def send(value): pass
def read_text(path): pass
def hidden(a): pass
class Client:
    @classmethod
    def _send(cls, item): pass
    def unrelated(self, item): pass
class MyPlugin:
    @staticmethod
    def handle_file(path): pass
"""
    write(repo, "src/api.py", old)
    commit(repo)
    new = old.replace("send(value)", "send(value, /)", 1)
    new = new.replace("read_text(path)", "read_text(path, encoding=None)")
    new = new.replace("hidden(a)", "hidden(b)")
    new = new.replace("_send(cls, item)", "_send(cls, *, item)")
    new = new.replace("unrelated(self, item)", "unrelated(self)")
    new = new.replace("handle_file(path)", "handle_file()")
    write(repo, "src/api.py", new)
    report = check(repo, capsys)
    assert report["breaking"]
    (group,) = report["release_units"]
    assert {
        "api.send",
        "api.Client._send",
        "api.MyPlugin.handle_file",
    } == {item["symbol"] for item in group["findings"] if item["breaking"]}
    assert "insufficient" == group["decision"]["status"]
    check(repo, capsys, "--mode", "enforce", status=1)
    manifest(repo, "", "2.0.0")
    assert check(repo, capsys, "--mode", "enforce")["breaking"]
    check(repo, capsys, "--mode", "signal", status=1)


def test_monorepo_packages_can_share_config_and_module_name(repo, capsys):
    """Packages with the same module name stay separate."""
    for prefix in ("packages/alpha/", "packages/beta/"):
        project(repo, prefix)
        (repo / prefix / "tach.toml").unlink()

    write(
        repo,
        "tach.toml",
        """
source_roots = ["packages/alpha/src", "packages/beta/src"]
[[interfaces]]
from = ["api"]
expose = ["send"]
""",
    )
    base = commit(repo)

    for prefix in ("packages/alpha/", "packages/beta/"):
        write(repo, prefix + "src/api.py", "def send(): pass\n")

    manifest(repo, "packages/alpha/", "1.3.0")
    head = commit(repo)
    # A dirty worktree must not affect commit-to-commit comparisons.
    manifest(repo, "packages/beta/", "2.0.0")
    report = check(
        repo, capsys, "--head", head, "--mode", "enforce", "--bump", "minor", base=base, status=1
    )
    assert {
        "packages/alpha/pyproject.toml": "satisfied",
        "packages/beta/pyproject.toml": "insufficient",
    } == {group["head_manifest"]: group["decision"]["status"] for group in report["release_units"]}
    check(repo, capsys, "--mode", "enforce", "--bump", "minor", base=base)
    check(repo, capsys, "--mode", "enforce", base=base, status=1)


def test_discovery_and_explicit_project_selection(repo, capsys):
    """Configurations are discovered or chosen by path."""
    project(repo, "a/")
    project(repo, "b/")
    base = commit(repo)
    (repo / "a" / "tach.toml").unlink()
    write(repo, "b/src/api.py", "def send(value, priority): pass\n")
    assert [
        "a/tach.toml",
        "b/tach.toml",
    ] == [unit["config"] for unit in check(repo, capsys, base=base)["release_units"]]
    (unit,) = check(repo, capsys, "--tach-config", "a/tach.toml", base=base)["release_units"]
    (item,) = unit["findings"]
    assert "removed" == item["code"]
    assert item["new_line"] is None


def test_moving_the_source_root_preserves_an_unambiguous_import_path(repo, capsys):
    """Moving source files alone is not a removal."""
    project(repo)
    commit(repo)
    (repo / "src").rename(repo / "lib")
    config = repo / "tach.toml"
    config.write_text(config.read_text().replace('"src"', '"lib"'), encoding="utf-8")
    assert not check(repo, capsys)["breaking"]
    write(repo, "lib/api.py", "def send(): pass\n")
    (unit,) = check(repo, capsys)["release_units"]
    (item,) = unit["findings"]
    assert "src/api.py" == item["old_file"]
    assert "lib/api.py" == item["new_file"]


def test_overload_removal_is_detected_even_when_implementation_still_accepts_calls(repo, capsys):
    """Removing an overload is reported."""
    project(repo)
    annotated = """from typing import overload as variant

@variant
def send(value: int) -> int: ...

@variant
def send(value: str) -> str: ...

def send(value: int | str) -> int | str:
    return value
"""
    write(repo, "src/api.py", annotated)
    commit(repo)
    write(repo, "src/api.py", annotated.replace("@variant\ndef send(value: str) -> str: ...", ""))
    (unit,) = check(repo, capsys)["release_units"]
    (finding,) = unit["findings"]
    assert "send(value: str) -> str" == finding["old_signature"]


def test_default_roots_regex_module_glob_and_domain_interfaces(repo, capsys):
    """Default roots, globs and domain files select names."""
    write(
        repo,
        "tach.toml",
        r"""
[[interfaces]]
from = ["api"]
expose = ["from_privata"]
[[interfaces]]
from = ["pkg.**"]
expose = ['_\p{Greek}+', "C[12]._?"]
""",
    )
    write(repo, "src/api.py", "def from_privata(value): pass\n")
    write(repo, "pkg/deep/module.py", "def _λ(x): pass\nclass C2:\n    def _m(self, x): pass\n")
    write(
        repo,
        "pkg/tach.domain.toml",
        """
[[interfaces]]
from = ["", "service", "//external"]
expose = ["endpoint"]
""",
    )

    for file in ("pkg/__init__.py", "pkg/service.py", "external.py", "pkg/deep/other.py"):
        write(repo, file, "def endpoint(value): pass\n")

    commit(repo)

    for file in (
        "src/api.py",
        "pkg/deep/module.py",
        "pkg/__init__.py",
        "pkg/service.py",
        "external.py",
        "pkg/deep/other.py",
    ):
        write(repo, file, "")

    (unit,) = check(repo, capsys)["release_units"]
    assert {
        "src/api.py",
        "pkg/deep/module.py",
        "pkg/__init__.py",
        "pkg/service.py",
        "external.py",
    } == {item["old_file"] for item in unit["findings"]}
    assert 6 == len(unit["findings"])


def test_no_interfaces_and_no_package_imports(repo, capsys):
    """Without interfaces nothing is checked or imported."""
    write(repo, "tach.toml", 'source_roots = ["src"]\n')
    write(repo, "src/api.py", "raise AssertionError('never imported')\ndef send(x): pass\n")
    commit(repo)
    write(repo, "src/api.py", "def send(): pass\n")
    assert not check(repo, capsys, "--mode", "enforce")["breaking"]


def test_external_policy_can_approve_a_future_release(repo, capsys):
    """A version hook can accept a planned release."""
    project(repo, version=None)
    base = commit(repo)
    write(repo, "src/api.py", "def send(): pass\n")
    (unit,) = check(repo, capsys, "--mode", "enforce", status=1)["release_units"]
    assert "unknown" == unit["decision"]["status"]
    script = """
import json
import sys
from pathlib import Path

request = json.load(sys.stdin)
assert request['schema_version'] == 1
assert request['base']['version'] is None and request['head']['commit'] is None
assert request['base_manifest'] is None
assert request['findings'][0]['old_file'] == 'src/api.py'
assert Path(request['repository']) == Path.cwd()
assert request['base']['commit'] == sys.argv[1]
print(json.dumps({'status': 'satisfied', 'message': 'Breaking release queued remotely',
                  'base_version': 'external:current'}))
"""
    write(repo, "ci/policy.py", script)
    report = check(
        repo,
        capsys,
        "--mode",
        "enforce",
        "--version-hook",
        sys.executable,
        "--hook-arg",
        "ci/policy.py",
        "--hook-arg",
        base,
    )
    assert "Breaking release queued remotely" == report["release_units"][0]["decision"]["message"]


def test_hook_failure_is_distinct_from_findings(repo, capsys):
    """A failing hook is an error, not a finding."""
    project(repo)
    commit(repo)
    write(repo, "src/api.py", "def send(): pass\n")
    assert 2 == main(
        [
            "git",
            "--repo",
            str(repo),
            "--base",
            "HEAD",
            "--version-hook",
            sys.executable,
            "--hook-arg=-c",
            "--hook-arg=raise SystemExit(9)",
        ]
    )
    assert "version hook exited 9" in capsys.readouterr().err


def _assert_bad_ref(repo, capsys):
    assert 2 == main(["git", "--repo", str(repo), "--base", "HEAD"])
    assert "no tach.toml" in capsys.readouterr().err
    assert 2 == main(["git", "--repo", str(repo), "--base", "no-such-ref"])


def _assert_input_errors(repo, capsys):
    _assert_bad_ref(repo, capsys)
    assert "Needed a single revision" in capsys.readouterr().err


def test_missing_config_and_invalid_git_ref_are_errors(repo, capsys):
    """Bad input exits with an error."""
    write(repo, "readme", "hello\n")
    commit(repo)
    _assert_input_errors(repo, capsys)


def test_text_findings_go_to_stderr(repo, capsys):
    """Text reports leave standard output empty."""
    project(repo)
    commit(repo)
    write(repo, "src/api.py", "def send(): pass\n")
    assert 0 == main(["git", "--repo", str(repo), "--base", "HEAD"])
    output = capsys.readouterr()
    assert "" == output.out
    assert "warning [signature-changed] api.send" in output.err


def test_git_options_belong_to_git_subcommand(capsys):
    """Git options are rejected before the subcommand."""
    with pytest.raises(SystemExit) as top_help:
        main(["--help"])

    assert 0 == top_help.value.code
    top_output = capsys.readouterr().out
    assert "{git,griffe,pidiff}" in top_output
    assert "--base" not in top_output

    with pytest.raises(SystemExit) as git_help:
        main(["git", "--help"])

    assert 0 == git_help.value.code
    assert "--base" in capsys.readouterr().out

    with pytest.raises(SystemExit) as missing_command:
        main(["--base", "HEAD"])

    assert 2 == missing_command.value.code


@pytest.mark.parametrize("name", ["griffe", "pidiff"])
def test_optional_backend_cli(name):
    """Optional backends run through their own command lines."""
    pytest.importorskip("griffe" if name == "griffe" else "pidiff")
    result = subprocess.run(
        [sys.executable, "-m", "tach_signatures", name, "--help"],
        check=False,
        capture_output=True,
        text=True,
    )
    assert 0 == result.returncode, result.stderr
    assert name in result.stdout.lower()


def test_griffe_checks_a_package_without_tach(repo):
    """The Griffe backend works without a Tach file."""
    pytest.importorskip("griffe")
    write(repo, "src/api.py", "def send(value): pass\n")
    base = commit(repo)
    write(repo, "src/api.py", "def send(*, value): pass\n")
    result = subprocess.run(
        [
            sys.executable,
            "-m",
            "tach_signatures",
            "griffe",
            "check",
            "api",
            "--search",
            "src",
            "--against",
            base,
        ],
        cwd=repo,
        capture_output=True,
        text=True,
        check=False,
    )
    assert 1 == result.returncode, result.stderr
    assert "keyword-only" in result.stdout + result.stderr
