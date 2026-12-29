"""Test whole workflows on copies of the fixture repositories."""

import json
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

import pytest

FIXTURES = Path(__file__).parent / "fixtures" / "repositories"
STANDALONE_API = "src/relay_client/api.py"
CLIENT_API = f"packages/client/{STANDALONE_API}"
EVENTS_API = "packages/events/src/relay_events/publisher.py"
PLUGINS_API = "packages/plugins/src/relay_plugins/tools/registry.py"
CLIENT_MANIFEST = "packages/client/pyproject.toml"
EVENTS_MANIFEST = "packages/events/pyproject.toml"
PLUGINS_MANIFEST = "packages/plugins/pyproject.toml"


@dataclass(frozen=True)
class Checkout:
    """A temporary Git copy of one fixture repository."""

    root: Path

    def git(self, *args: str) -> str:
        """Run Git in the checkout."""
        result = subprocess.run(
            ["git", *args], cwd=self.root, check=True, capture_output=True, text=True
        )

        return result.stdout.strip()

    def commit(self, message: str) -> str:
        """Commit everything and return the commit id."""
        self.git("add", "--all")
        self.git("commit", "-qm", message)

        return self.git("rev-parse", "HEAD")

    def replace(self, path: str, old: str, new: str) -> None:
        """Replace text in a file."""
        file = self.root / path
        text = file.read_text(encoding="utf-8")
        assert 1 == text.count(old), (path, old)
        file.write_text(text.replace(old, new), encoding="utf-8")

    def run(self, *args: str, cwd: str = ".") -> subprocess.CompletedProcess[str]:
        """Run the checker on the checkout."""
        return subprocess.run(
            [sys.executable, "-m", "tach_signatures", "git", *args],
            cwd=self.root / cwd,
            check=False,
            capture_output=True,
            encoding="utf-8",
        )

    def report(self, *args: str, status: int = 0, cwd: str = ".") -> dict:
        """Run the checker and parse its JSON report."""
        result = self.run("--format", "json", *args, cwd=cwd)
        assert result.returncode == status, result.stderr
        assert "" == result.stderr

        return json.loads(result.stdout)


def make_checkout(tmp_path: Path, layout: str) -> Checkout:
    """Provide a factory that copies a fixture repository."""
    root = tmp_path / layout
    shutil.copytree(FIXTURES / layout, root, ignore=shutil.ignore_patterns("__pycache__"))
    checkout = Checkout(root)
    checkout.git("init", "-q", "--initial-branch=master")
    checkout.git("config", "user.name", "Release fixture")
    checkout.git("config", "user.email", "test@example.org")
    checkout.commit("Add the released API")
    checkout.git("tag", "released")

    return checkout


@pytest.fixture
def standalone(tmp_path: Path) -> Checkout:
    """Provide the single-package repository."""
    return make_checkout(tmp_path, "standalone")


@pytest.fixture(params=["monorepo-shared", "monorepo-per-project"])
def monorepo(tmp_path: Path, request: pytest.FixtureRequest) -> Checkout:
    """Provide each kind of multi-package repository."""
    return make_checkout(tmp_path, request.param)


def package_config(layout: str, package: str) -> str:
    """Name the Tach file that covers a package."""
    if layout == "monorepo-shared":
        return "tach.toml"

    return f"packages/{package}/tach.toml"


def _assert_signatures_reported(result):
    assert "old: _send(self, message:" in result.stderr
    assert "new: _send(self, *, message:" in result.stderr
    assert "pyproject.toml: Increase the major release line." in result.stderr


def _assert_location_reported(result, exit_code, level):
    assert result.returncode == exit_code
    assert "" == result.stdout
    assert f"{STANDALONE_API}:8: {level} [signature-changed] relay_client.api.Client._send" in (
        result.stderr
    )


def _assert_break_reported(result, exit_code, level):
    _assert_location_reported(result, exit_code, level)
    _assert_signatures_reported(result)


@pytest.mark.parametrize(
    ("mode", "exit_code", "level"),
    [("warn", 0, "warning"), ("signal", 1, "warning"), ("enforce", 1, "error")],
    ids=["review-warning", "notification-signal", "hard-block"],
)
def test_standalone_pr_modes(standalone: Checkout, mode: str, exit_code: int, level: str):
    """Each mode reports a breaking pull request."""
    standalone.replace(STANDALONE_API, "self, message: str, *,", "self, *, message: str,")
    standalone.commit("Require a keyword for the exposed send method")

    result = standalone.run("--base", "released", "--head", "HEAD", "--mode", mode)

    _assert_break_reported(result, exit_code, level)


def _assert_connect_in_manifest(unit, finding):
    assert "relay_client.api.connect" == finding["symbol"]
    assert unit["base_manifest"] == unit["head_manifest"] == "pyproject.toml"
    assert "1.4.2" == unit["decision"]["base_version"]


def _assert_compared_commits(standalone, report, head):
    assert report["base"]["commit"] == standalone.git("rev-parse", "released")
    assert report["head"]["commit"] == head
    assert report["breaking"] is True


def _assert_release_decision(standalone, report, head, version, status):
    _assert_compared_commits(standalone, report, head)
    (unit,) = report["release_units"]
    (finding,) = unit["findings"]
    _assert_connect_in_manifest(unit, finding)
    assert unit["decision"]["head_version"] == version
    assert unit["decision"]["status"] == ("satisfied" if status == 0 else "insufficient")


@pytest.mark.parametrize(
    ("version", "bump", "status"),
    [
        ("1.4.3", "major", 1),
        ("1.5.0", "major", 1),
        ("1.5.0", "minor", 0),
        ("2.0.0", "major", 0),
    ],
    ids=["patch-blocked", "minor-blocked", "minor-policy", "major-approved"],
)
def test_standalone_release_policy(standalone: Checkout, version: str, bump: str, status: int):
    """Only a large enough bump satisfies enforce mode."""
    standalone.replace(
        STANDALONE_API, "endpoint: str, timeout: float", "endpoint: str, *, wait: float"
    )
    standalone.replace("pyproject.toml", '"1.4.2"', f'"{version}"')
    head = standalone.commit(f"Rename the connection timeout for release {version}")

    report = standalone.report(
        "--base", "released", "--head", head, "--mode", "enforce", "--bump", bump, status=status
    )

    _assert_release_decision(standalone, report, head, version, status)


def test_standalone_private_and_compatible_edits_pass(standalone: Checkout):
    """Private and compatible edits are accepted."""
    standalone.replace(STANDALONE_API, "timeout: float = 5.0", "timeout: float = 5.0, *, tls=True")
    standalone.replace(
        STANDALONE_API, "_record_metrics(self, duration: float)", "_record_metrics(self)"
    )
    standalone.replace(STANDALONE_API, "return duration", "return 0.0")
    standalone.commit("Add an optional connection flag and simplify internal metrics")

    report = standalone.report("--base", "released", "--head", "HEAD", "--mode", "enforce")
    assert report["breaking"] is False
    (unit,) = report["release_units"]
    assert "satisfied" == unit["decision"]["status"]
    assert not any(finding["breaking"] for finding in unit["findings"])


def test_standalone_glob_exposure_in_worktree_only(standalone: Checkout):
    """Uncommitted files matched by a glob are checked."""
    standalone.replace(STANDALONE_API, "self, channel: str, *,", "self, *, channel: str,")

    committed = standalone.report("--base", "released", "--head", "HEAD", "--mode", "signal")
    assert committed["breaking"] is False
    working = standalone.report("--base", "released", "--mode", "signal", status=1)
    assert {"ref": "WORKTREE", "commit": None} == working["head"]
    (unit,) = working["release_units"]
    (finding,) = unit["findings"]
    assert "relay_client.api.Client.stream_messages" == finding["symbol"]
    assert finding["new_file"] == STANDALONE_API


def _assert_old_definition(finding):
    assert "removed" == finding["code"]
    assert "relay_client.api.connect" == finding["symbol"]
    assert finding["old_file"] == STANDALONE_API


def _assert_connect_removed(report):
    (unit,) = report["release_units"]
    (finding,) = unit["findings"]
    _assert_old_definition(finding)
    assert finding["new_signature"] is None


def test_standalone_removing_a_tach_export_is_a_break(standalone: Checkout):
    """Dropping a name from Tach counts as removing it."""
    standalone.replace("tach.toml", '"connect", ', "")
    standalone.commit("Remove connect from the public interface")

    report = standalone.report(
        "--base", "released", "--head", "HEAD", "--mode", "enforce", status=1
    )
    _assert_connect_removed(report)


def _assert_parse_message(result):
    assert 2 == result.returncode
    assert "" == result.stdout
    assert STANDALONE_API in result.stderr


def _assert_syntax_error(result):
    _assert_parse_message(result)
    assert "invalid syntax" in result.stderr


def test_standalone_bad_source_is_a_check_error_even_in_warn_mode(standalone: Checkout):
    """Unreadable source is an error in every mode."""
    standalone.replace(STANDALONE_API, "def connect(endpoint:", "def connect(:")
    standalone.commit("Introduce a syntax error in the exposed API module")

    result = standalone.run(
        "--base", "released", "--head", "HEAD", "--mode", "warn", "--format", "json"
    )
    _assert_syntax_error(result)


def _report_split_bumps(monorepo):
    monorepo.replace(CLIENT_API, "_send(self, message:", "_send(self, *, message:")
    monorepo.replace(EVENTS_API, "topic: str, payload:", "topic: str, *, payload:")
    monorepo.replace(CLIENT_MANIFEST, '"1.4.2"', '"2.0.0"')
    monorepo.replace(EVENTS_MANIFEST, '"7.2.0"', '"7.3.0"')
    monorepo.commit("Break client and events APIs with separate release versions")

    return monorepo.report(
        "--base", "released", "--head", "HEAD", "--mode", "enforce", status=1, cwd="packages/client"
    )


def _split_release_units(monorepo):
    report = _report_split_bumps(monorepo)
    units = {unit["head_manifest"]: unit for unit in report["release_units"]}
    assert {CLIENT_MANIFEST, EVENTS_MANIFEST} == set(units)

    return units[CLIENT_MANIFEST], units[EVENTS_MANIFEST]


def _assert_client_passes_alone(client, events):
    assert "satisfied" == client["decision"]["status"]
    assert "insufficient" == events["decision"]["status"]
    assert ["relay_client.api.Client._send"] == [item["symbol"] for item in client["findings"]]


def _assert_independent_decisions(monorepo, client, events):
    assert client["config"] == package_config(monorepo.root.name, "client")
    assert events["config"] == package_config(monorepo.root.name, "events")
    _assert_client_passes_alone(client, events)


def test_monorepo_packages_need_independent_bumps(monorepo: Checkout):
    """Each package needs its own version bump."""
    client, events = _split_release_units(monorepo)
    _assert_independent_decisions(monorepo, client, events)
    assert [
        "relay_events.publisher.publish_event",
    ] == [item["symbol"] for item in events["findings"]]

    minor_policy = monorepo.report(
        "--base", "released", "--head", "HEAD", "--mode", "enforce", "--bump", "minor"
    )
    assert all(unit["decision"]["status"] == "satisfied" for unit in minor_policy["release_units"])

    monorepo.replace(EVENTS_MANIFEST, '"7.3.0"', '"8.0.0"')
    monorepo.commit("Align events version with the breaking API change")
    approved = monorepo.report("--base", "released", "--head", "HEAD", "--mode", "enforce")
    assert all(unit["decision"]["status"] == "satisfied" for unit in approved["release_units"])
    notified = monorepo.report("--base", "released", "--head", "HEAD", "--mode", "signal", status=1)
    assert notified["breaking"] is True
    assert notified["release_units"] == approved["release_units"]


def test_monorepo_discovery_and_explicit_config_selection(monorepo: Checkout):
    """Every configuration is checked unless one is chosen."""
    expected_configs = {
        package_config(monorepo.root.name, package) for package in ("client", "events", "plugins")
    }
    assert {
        config.relative_to(monorepo.root).as_posix() for config in monorepo.root.rglob("tach.toml")
    } == expected_configs

    monorepo.replace(CLIENT_API, "_send(self, message:", "_send(self, *, message:")
    monorepo.replace(PLUGINS_API, "self, handle: Callable", "self, *, handle: Callable")
    monorepo.replace(PLUGINS_API, "None], *, topic", "None], topic")
    monorepo.commit("Require keywords in the client and plugin registry")

    report = monorepo.report("--base", "released", "--head", "HEAD", "--mode", "signal", status=1)
    units = {unit["head_manifest"]: unit for unit in report["release_units"]}
    assert {CLIENT_MANIFEST, PLUGINS_MANIFEST} == set(units)
    assert units[CLIENT_MANIFEST]["config"] == package_config(monorepo.root.name, "client")
    plugin = units[PLUGINS_MANIFEST]
    assert plugin["config"] == package_config(monorepo.root.name, "plugins")
    assert "unknown" == plugin["decision"]["status"]
    (finding,) = plugin["findings"]
    assert "relay_plugins.tools.registry.PluginRegistry._register" == finding["symbol"]
    assert finding["new_file"] == PLUGINS_API

    scoped = monorepo.report(
        "--base",
        "released",
        "--head",
        "HEAD",
        "--tach-config",
        plugin["config"],
        cwd="packages/client",
    )
    expected = report["release_units"] if monorepo.root.name == "monorepo-shared" else [plugin]
    assert scoped["release_units"] == expected


def _assert_plugin_unit(monorepo, unit):
    assert unit["decision"]["head_version"] is None
    assert "unknown" == unit["decision"]["status"]
    assert unit["head_manifest"] == PLUGINS_MANIFEST


def _assert_awaiting_decision(monorepo, unit):
    _assert_plugin_unit(monorepo, unit)
    assert unit["config"] == package_config(monorepo.root.name, "plugins")


def _assert_hook_decision(unit, decision):
    assert unit["decision"]["status"] == decision
    assert unit["decision"]["head_version"] is None

    if decision == "satisfied":
        assert "2026.12" == unit["decision"]["base_version"]


@pytest.mark.parametrize(
    ("approved_bump", "decision", "status"),
    [(None, "unknown", 1), ("minor", "insufficient", 1), ("major", "satisfied", 0)],
    ids=["awaiting-release", "smaller-release-blocked", "major-release-queued"],
)
def test_monorepo_package_with_external_release_decision(
    monorepo: Checkout, tmp_path: Path, approved_bump: str | None, decision: str, status: int
):
    """A hook can decide for a package."""
    monorepo.replace(PLUGINS_API, "handle: Callable", "handler: Callable")
    monorepo.replace(PLUGINS_API, "handle.__name__", "handler.__name__")
    head = monorepo.commit("Rename an exposed plugin registration argument")
    args = ("--base", "released", "--head", head)

    signal = monorepo.report(*args, "--mode", "signal", status=1)
    (unit,) = signal["release_units"]
    _assert_awaiting_decision(monorepo, unit)

    state = tmp_path / "release-service.json"
    confirmed = (
        {head: {"bump": approved_bump, "published_version": "2026.12"}} if approved_bump else {}
    )
    state.write_text(json.dumps({PLUGINS_MANIFEST: confirmed}), encoding="utf-8")
    enforced = monorepo.report(
        *args,
        "--mode",
        "enforce",
        "--version-hook",
        sys.executable,
        "--hook-arg",
        "ci/release_policy.py",
        "--hook-arg",
        str(state),
        status=status,
    )
    (unit,) = enforced["release_units"]
    _assert_hook_decision(unit, decision)


def test_pr_merge_uses_target_branch_version_as_baseline(standalone: Checkout):
    """The target branch supplies the old version."""
    standalone.git("switch", "-q", "-c", "feature")
    standalone.replace(STANDALONE_API, "self, channel: str, *,", "self, *, channel: str,")
    standalone.commit("Break the stream API in a pull request")
    standalone.git("switch", "-q", "master")
    standalone.replace("pyproject.toml", '"1.4.2"', '"2.0.0"')
    target = standalone.commit("Release another major change on the target branch")
    standalone.git("merge", "--no-ff", "--quiet", "feature", "-m", "Proposed merge")
    merged = standalone.git("rev-parse", "HEAD")

    report = standalone.report("--base", target, "--head", merged, "--mode", "enforce", status=1)
    (unit,) = report["release_units"]
    assert report["base"]["commit"] == target
    assert report["head"]["commit"] == merged
    assert unit["decision"]["base_version"] == unit["decision"]["head_version"] == "2.0.0"
