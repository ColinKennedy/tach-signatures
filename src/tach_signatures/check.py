"""Find breaking changes in the Tach-selected callable surface."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from .git import CheckError, Snapshot
from .signatures import Signature, differences
from .surface import IgnoredClass, Lookup, extract
from .tach import Selection, selections


@dataclass(frozen=True)
class Finding:
    """One change to a public name between two snapshots."""

    config: str
    symbol: str
    code: str
    reasons: list[str]
    old_file: str
    old_line: int
    old_signature: str | None
    new_file: str | None = None
    new_line: int | None = None
    new_signature: str | None = None
    breaking: bool = True


@dataclass(frozen=True)
class IgnoredEntry:
    """A class entry in one config that had no effect."""

    config: str
    ignored: IgnoredClass


@dataclass(frozen=True)
class Comparison:
    """The changes between two snapshots, and problems with the new configs."""

    findings: list[Finding]
    ignored: tuple[IgnoredEntry, ...]


@dataclass(frozen=True)
class _Surface:
    signatures: dict[tuple[str, str, str], list[Signature]]
    ignored: tuple[IgnoredClass, ...]


def _config_files(base: Snapshot, head: Snapshot, specified: list[str]) -> list[str]:
    files = base.files.keys() | head.files.keys()

    if specified:
        if missing := sorted(set(specified) - files):
            raise CheckError(f"configuration absent from both snapshots: {', '.join(missing)}")

        return sorted(set(specified))

    found = sorted(file for file in files if PurePosixPath(file).name == "tach.toml")

    if not found:
        raise CheckError("no tach.toml found in either snapshot")

    return found


def _lookup(tree: Snapshot, roots: list[str]) -> Lookup:
    def find(module: str) -> tuple[str, bytes] | None:
        path = module.replace(".", "/")

        for root in roots:
            prefix = "" if root == "." else f"{root}/"

            for file in (f"{prefix}{path}.py", f"{prefix}{path}/__init__.py"):
                if file in tree.files:
                    tree.load([file])

                    return file, tree.read(file)

        return None

    return find


def _surface(tree: Snapshot, config: str) -> _Surface:
    selected = selections(tree, config)
    tree.load(list(selected))

    return _signatures(tree, selected)


def _signatures(tree: Snapshot, selected: dict[str, Selection]) -> _Surface:
    result = defaultdict(list)
    ignored: list[IgnoredClass] = []
    lookup = _lookup(tree, sorted({selection.root for selection in selected.values()}))

    for file, selection in selected.items():
        for qualified, signature in extract(
            tree.read(file), file, selection, lookup, ignored.append
        ):
            result[selection.root, selection.module, qualified].append(signature)

    return _Surface(result, tuple(ignored))


def _closest(before: Signature, candidates: list[Signature]) -> Signature:
    """Pick the candidate with the fewest breaking differences, preferring the first."""

    def change_count(after: Signature) -> int:
        return len(differences(before, after))

    return min(candidates, key=change_count)


def compare(base: Snapshot, head: Snapshot, configs: list[str]) -> Comparison:
    """Find public API changes between two snapshots."""
    findings = []
    ignored: list[IgnoredEntry] = []

    for config in _config_files(base, head, configs):
        previous_surface, new_surface = _surface(base, config), _surface(head, config)
        old, new = previous_surface.signatures, new_surface.signatures
        ignored.extend(IgnoredEntry(config, item) for item in new_surface.ignored)
        old_counts = Counter((module, name) for _, module, name in old)
        new_counts = Counter((module, name) for _, module, name in new)
        relocated = {
            (module, name): signatures
            for (_, module, name), signatures in new.items()
            if old_counts[module, name] == new_counts[module, name] == 1
        }

        for (root, module, qualified), previous in sorted(old.items()):
            candidates = new.get((root, module, qualified)) or relocated.get(
                (module, qualified), []
            )
            symbol = f"{module}.{qualified}" if module else qualified
            new_overloads = [item for item in candidates if item.overload]
            new_implementations = [item for item in candidates if not item.overload]
            was_overloaded = any(item.overload for item in previous)

            for before in previous:
                if not candidates:
                    findings.append(
                        Finding(
                            config,
                            symbol,
                            "removed",
                            ["callable removed from the Tach interface"],
                            before.file,
                            before.line,
                            before.display,
                        )
                    )

                    continue

                if before.overload:
                    groups = [new_overloads or new_implementations]
                elif new_overloads and not was_overloaded:
                    groups = [new_implementations, new_overloads]
                else:
                    groups = [new_implementations]

                for group in groups:
                    if group:
                        after = _closest(before, group)
                        reasons = differences(before, after)
                    else:
                        after = candidates[0]
                        reasons = ["implementation signature removed"]

                    breaking = bool(reasons)

                    if not reasons and before.contract() not in {
                        item.contract() for item in candidates
                    }:
                        dropped = set(before.raises) - {
                            name for item in candidates for name in item.raises
                        }
                        reasons = (
                            [f"no longer raises {', '.join(sorted(dropped))}"]
                            if dropped
                            else ["compatible change to the signature"]
                        )
                    elif not reasons and len(candidates) > len(previous):
                        reasons = ["overload added"]

                    if reasons:
                        findings.append(
                            Finding(
                                config,
                                symbol,
                                "signature-changed",
                                reasons,
                                before.file,
                                before.line,
                                before.display,
                                after.file,
                                after.line,
                                after.display,
                                breaking,
                            )
                        )

        known = {(module, name) for _, module, name in old}

        for (_, module, qualified), added in sorted(new.items()):
            if (module, qualified) in known:
                continue

            after = added[0]
            findings.append(
                Finding(
                    config,
                    f"{module}.{qualified}" if module else qualified,
                    "added",
                    ["new public name"],
                    after.file,
                    after.line,
                    None,
                    after.file,
                    after.line,
                    after.display,
                    False,
                )
            )

    return Comparison(findings, tuple(ignored))
