"""Evaluate a version bump for each affected release unit."""

import json
import subprocess
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath
from typing import cast

from packaging.version import InvalidVersion, Version

from .check import Finding
from .git import CheckError, Snapshot
from .tach import table


@dataclass(frozen=True)
class _Decision:
    status: str
    message: str
    # The version fields are read through the serialized report.
    base_version: str | None = None  # noqa: DC06
    head_version: str | None = None  # noqa: DC06


@dataclass(frozen=True)
class _ReleaseUnit:
    config: str
    base_manifest: str | None  # noqa: DC06 - serialized in the hook and report
    head_manifest: str | None
    findings: list[Finding]

    def as_json(self) -> dict[str, object]:
        data: dict[str, object] = asdict(self)

        return data


@dataclass(frozen=True)
class ReleaseReport(_ReleaseUnit):
    """The changes in one release unit and the decision about its version."""

    decision: _Decision


def _nearest_manifest(tree: Snapshot, source: str, config: str) -> str | None:
    for file in (source, config):
        for directory in PurePosixPath(file).parents:
            candidate = str(directory / "pyproject.toml")

            if candidate in tree.files:
                return candidate

    return None


def _manifest_version(tree: Snapshot, manifest: str | None) -> str | None:
    if manifest:
        data = table(tree, manifest)
        project = data.get("project")

        if isinstance(project, dict):
            version = cast(dict[object, object], project).get("version")

            if isinstance(version, str):
                return version

    return None


def _default_policy(old: str | None, new: str | None, bump: str) -> _Decision:
    if old is None or new is None:
        return _Decision(
            "unknown", "Version unavailable. Plan a breaking release or supply a hook.", old, new
        )

    try:
        before, after = Version(old), Version(new)
    except InvalidVersion:
        return _Decision("unknown", "Versions need a custom policy hook.", old, new)

    old_line = (before.major, before.minor) if bump == "minor" else (before.major,)
    new_line = (after.major, after.minor) if bump == "minor" else (after.major,)

    if before.epoch == after.epoch and new_line > old_line:
        return _Decision("satisfied", f"The {bump} release line increased.", old, new)

    return _Decision("insufficient", f"Increase the {bump} release line.", old, new)


def _hook_policy(command: list[str], base: Snapshot, request: dict[str, object]) -> _Decision:
    try:
        return _hook_decision(_run_hook(command, base, request))
    except (OSError, UnicodeError, ValueError) as error:
        raise CheckError(f"version hook: {error}") from error


def _run_hook(command: list[str], base: Snapshot, request: dict[str, object]) -> object:
    result = subprocess.run(
        command,
        cwd=base.root,
        input=json.dumps(request),
        text=True,
        encoding="utf-8",
        capture_output=True,
        check=False,
    )

    if result.returncode != 0:
        detail = result.stderr.strip()

        raise CheckError(f"version hook exited {result.returncode}: {detail}")

    data: object = json.loads(result.stdout)

    return data


def _hook_status(fields: dict[object, object]) -> str:
    status = fields.get("status")

    if not isinstance(status, str) or status not in ("satisfied", "insufficient", "unknown"):
        raise CheckError("version hook must return status satisfied, insufficient, or unknown")

    return status


def _hook_decision(data: object) -> _Decision:
    if not isinstance(data, dict):
        raise CheckError("version hook must return a JSON object")

    fields = cast(dict[object, object], data)
    status = _hook_status(fields)

    message = fields.get("message")
    old, new = fields.get("base_version"), fields.get("head_version")

    if (
        not isinstance(message, str)
        or (old is not None and not isinstance(old, str))
        or (new is not None and not isinstance(new, str))
    ):
        raise CheckError("version hook must return a message and optional version strings")

    return _Decision(status, message, old, new)


def release_reports(
    base: Snapshot,
    head: Snapshot,
    findings: list[Finding],
    bump: str,
    hook: list[str],
) -> list[ReleaseReport]:
    """Group changes by release unit and judge each version bump."""
    groups = defaultdict(list)

    for change in findings:
        old_manifest = _nearest_manifest(base, change.old_file, change.config)
        new_manifest = _nearest_manifest(head, change.new_file or change.old_file, change.config)
        # The Tach config is the fallback unit for projects with external version sources.
        groups[change.config, old_manifest, new_manifest].append(change)

    reports = []

    for (config, old_manifest, new_manifest), changes in groups.items():
        old, new = _manifest_version(base, old_manifest), _manifest_version(head, new_manifest)

        if not any(change.breaking for change in changes):
            decision = _Decision("satisfied", "Only compatible API changes.", old, new)
        elif hook:
            group = _ReleaseUnit(config, old_manifest, new_manifest, changes)
            decision = _hook_policy(
                hook,
                base,
                {
                    "schema_version": 1,
                    "repository": str(base.root),
                    "base": {"ref": base.ref, "commit": base.commit, "version": old},
                    "head": {"ref": head.ref, "commit": head.commit, "version": new},
                    "suggested_bump": bump,
                    **group.as_json(),
                },
            )
        else:
            decision = _default_policy(old, new, bump)

        reports.append(ReleaseReport(config, old_manifest, new_manifest, changes, decision))

    return reports
