"""Evaluate a version bump for each affected release unit."""

import json
import subprocess
from collections import defaultdict
from dataclasses import asdict, dataclass
from pathlib import PurePosixPath

from packaging.version import InvalidVersion, Version

from .check import Finding
from .git import CheckError, Snapshot
from .tach import table


@dataclass(frozen=True)
class _Decision:
    # These fields are read through the serialized report.
    status: str  # noqa: DC06
    message: str
    base_version: str | None = None  # noqa: DC06
    head_version: str | None = None  # noqa: DC06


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
        project = data.get("project", {})
        version = project.get("version") if isinstance(project, dict) else None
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
    old_line, new_line = (before.major,), (after.major,)
    if bump == "minor":
        old_line += (before.minor,)
        new_line += (after.minor,)
    if before.epoch == after.epoch and new_line > old_line:
        return _Decision("satisfied", f"The {bump} release line increased.", old, new)
    return _Decision("insufficient", f"Increase the {bump} release line.", old, new)


def _hook_policy(command: list[str], base: Snapshot, request: dict) -> _Decision:
    try:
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
        data = json.loads(result.stdout)
        if not isinstance(data, dict) or data.get("status") not in (
            "satisfied",
            "insufficient",
            "unknown",
        ):
            raise CheckError("version hook must return status satisfied, insufficient, or unknown")
        message = data.get("message")
        old, new = data.get("base_version"), data.get("head_version")
        if not isinstance(message, str) or any(
            value is not None and not isinstance(value, str) for value in (old, new)
        ):
            raise CheckError("version hook must return a message and optional version strings")
        return _Decision(data["status"], message, old, new)
    except (OSError, UnicodeError, ValueError) as error:
        raise CheckError(f"version hook: {error}") from error


def release_reports(
    base: Snapshot,
    head: Snapshot,
    findings: list[Finding],
    bump: str,
    hook: list[str],
) -> list[dict]:
    groups = defaultdict(list)
    for change in findings:
        old_manifest = _nearest_manifest(base, change.old_file, change.config)
        new_manifest = _nearest_manifest(head, change.new_file or change.old_file, change.config)
        # The Tach config is the fallback unit for projects with external version sources.
        groups[change.config, old_manifest, new_manifest].append(change)
    reports = []
    for (config, old_manifest, new_manifest), changes in groups.items():
        old, new = _manifest_version(base, old_manifest), _manifest_version(head, new_manifest)
        group = {
            "config": config,
            "base_manifest": old_manifest,
            "head_manifest": new_manifest,
            "findings": [asdict(change) for change in changes],
        }
        if hook:
            decision = _hook_policy(
                hook,
                base,
                {
                    "schema_version": 1,
                    "repository": str(base.root),
                    "base": {"ref": base.ref, "commit": base.commit, "version": old},
                    "head": {"ref": head.ref, "commit": head.commit, "version": new},
                    "suggested_bump": bump,
                    **group,
                },
            )
        else:
            decision = _default_policy(old, new, bump)
        reports.append({**group, "decision": asdict(decision)})
    return reports
