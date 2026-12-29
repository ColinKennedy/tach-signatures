"""Parse the command line and report API changes."""

import argparse
import json
import os
import subprocess
import sys
from importlib.metadata import PackageNotFoundError, distribution
from pathlib import Path

from .check import Finding, IgnoredEntry, compare
from .git import CheckError, repository, snapshot
from .policy import ReleaseReport, release_reports
from .tach import config_path


class _GitOptions(argparse.Namespace):
    repo: Path
    base: str
    head: str
    tach_config: list[str]
    mode: str
    bump: str
    version_hook: str | None
    hook_arg: list[str]
    format: str


def _add_git_arguments(git: argparse.ArgumentParser) -> None:
    git.add_argument("--repo", type=Path, default=Path.cwd(), help="Git repository directory")
    git.add_argument("--base", required=True, help="previous Git commit, branch, or tag")
    git.add_argument("--head", default="WORKTREE", help="new Git ref (default: WORKTREE)")
    empty: list[str] = []
    git.add_argument(
        "--tach-config",
        action="append",
        default=empty,
        metavar="PATH",
        help="repository-relative config path, repeatable (default: discover)",
    )
    git.add_argument(
        "--mode",
        choices=("warn", "signal", "enforce"),
        default="warn",
        help="warn only, signal all breakages, or require a sufficient bump",
    )
    git.add_argument(
        "--bump",
        choices=("major", "minor"),
        default="major",
        help="minimum acceptable numeric release-line bump (default: major)",
    )
    git.add_argument(
        "--version-hook",
        metavar="COMMAND",
        help="executable that reads a JSON request and returns a version decision",
    )
    git.add_argument(
        "--hook-arg",
        action="append",
        default=empty,
        metavar="ARG",
        help="argument to the version hook, repeatable",
    )
    git.add_argument("--format", choices=("text", "json"), default="text")


def _parser() -> argparse.ArgumentParser:
    cli = argparse.ArgumentParser(
        prog="tach-signatures",
        description="Check Python APIs for breaking changes.",
    )
    commands = cli.add_subparsers(dest="command", required=True)
    git = commands.add_parser(
        "git",
        help="compare Tach interfaces across Git snapshots",
        description="Check Python call signatures exposed by Tach interfaces across Git snapshots.",
    )
    commands.add_parser("griffe", help="run the optional Griffe package checker")
    commands.add_parser("pidiff", help="run the optional pidiff package checker")
    _add_git_arguments(git)

    return cli


def _run_backend(name: str, args: list[str]) -> int:
    try:
        package = distribution(name)
    except PackageNotFoundError as error:
        raise CheckError(f"install tach-signatures[{name}] to use the {name} backend") from error

    # Griffe 2 ships its executable through the griffecli dependency.
    if name == "griffe" and not any(ep.name == name for ep in package.entry_points):
        package = distribution("griffecli")

    script = next(
        (ep for ep in package.entry_points if ep.group == "console_scripts" and ep.name == name),
        None,
    )

    if script is None:
        raise CheckError(f"the installed {name} backend has no {name} console script")

    # Use the backend from this interpreter's environment even when another
    # installation of the same tool appears earlier on PATH.
    runner = (
        "import sys; from importlib.metadata import distribution; "
        "package, name, *args = sys.argv[1:]; sys.argv = [name, *args]; "
        "entry = next(e for e in distribution(package).entry_points "
        "if e.group == 'console_scripts' and e.name == name); "
        "sys.exit(entry.load()())"
    )
    env = None

    if name == "pidiff":
        env = os.environ.copy()
        # pidiff resolves virtualenv on PATH, even when launched from a tool shim.
        env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")
        # pidiff 1.x imports pkg_resources inside each inspection environment.
        env.setdefault("VIRTUALENV_SETUPTOOLS", "80.9.0")

    return subprocess.run(
        [sys.executable, "-c", runner, package.metadata["Name"], name, *args],
        env=env,
        check=False,
    ).returncode


def _report_findings(findings: list[Finding], level: str) -> None:
    for item in findings:
        severity = level if item.breaking else "note"
        file = item.new_file or item.old_file
        line = item.new_line or item.old_line
        print(f"{file}:{line}: {severity} [{item.code}] {item.symbol}", file=sys.stderr)

        for reason in item.reasons:
            print(f"  {reason}", file=sys.stderr)

        if item.old_signature is not None:
            print(f"  old: {item.old_signature}", file=sys.stderr)

        if item.new_signature is not None:
            print(f"  new: {item.new_signature}", file=sys.stderr)


def _report_ignored(entries: tuple[IgnoredEntry, ...]) -> None:
    for entry in entries:
        item = entry.ignored
        name = item.name.rpartition(".")[2]
        listed = ", ".join(f'"{value}"' for value in item.entries)
        print(
            f"{item.file}:{item.line}: warning [ignored-class] {item.name}\n"
            f'  {entry.config}: "{name}" is ignored because {listed} '
            "listed methods of it; only listed members are public",
            file=sys.stderr,
        )


def _report_text(reports: list[ReleaseReport], mode: str) -> None:
    for group in reports:
        decision = group.decision
        level = "error" if mode == "enforce" and decision.status != "satisfied" else "warning"

        _report_findings(group.findings, level)

        manifest = group.head_manifest or group.config
        print(f"{manifest}: {decision.message}", file=sys.stderr)


def _run(args: _GitOptions) -> int:
    if args.base == "WORKTREE":
        raise CheckError("--base must be a Git commit, branch, or tag")

    if args.hook_arg and not args.version_hook:
        raise CheckError("--hook-arg requires --version-hook")

    root = repository(args.repo)
    base, head = snapshot(root, args.base), snapshot(root, args.head)
    configs = [config_path(".", config) for config in args.tach_config]
    comparison = compare(base, head, configs)
    findings = comparison.findings
    _report_ignored(comparison.ignored)
    hook = [args.version_hook, *args.hook_arg] if args.version_hook else []
    reports = release_reports(base, head, findings, args.bump, hook)
    breaking = any(item.breaking for item in findings)

    if args.format == "json":
        base_ref: dict[str, str | None] = {"ref": base.ref, "commit": base.commit}
        head_ref: dict[str, str | None] = {"ref": head.ref, "commit": head.commit}
        data: dict[str, object] = {
            "schema_version": 1,
            "base": base_ref,
            "head": head_ref,
            "mode": args.mode,
            "suggested_bump": args.bump,
            "breaking": breaking,
            "release_units": [report.as_json() for report in reports],
        }
        print(json.dumps(data, indent=2))
    else:
        _report_text(reports, args.mode)

    if args.mode == "signal":
        return int(breaking)

    if args.mode == "enforce":
        return int(any(group.decision.status != "satisfied" for group in reports))

    return 0


def main(argv: list[str] | None = None) -> int:
    """Run the command line and return its exit code."""
    args = sys.argv[1:] if argv is None else argv

    try:
        if args and args[0] in {"griffe", "pidiff"}:
            return _run_backend(args[0], args[1:])

        options = _GitOptions()
        _parser().parse_args(args, namespace=options)

        return _run(options)
    except (CheckError, OSError, PackageNotFoundError) as error:
        print(f"tach-signatures: {error}", file=sys.stderr)

        return 2
