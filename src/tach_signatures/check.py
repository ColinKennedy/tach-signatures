"""Find breaking changes in the Tach-selected callable surface."""

from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import PurePosixPath

from .git import CheckError, Snapshot
from .signatures import Signature, differences, extract
from .tach import selections


@dataclass(frozen=True)
class Finding:
    config: str
    symbol: str
    code: str
    reasons: list[str]
    old_file: str
    old_line: int
    old_signature: str
    new_file: str | None = None
    new_line: int | None = None
    new_signature: str | None = None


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


def _surface(tree: Snapshot, config: str) -> dict[tuple[str, str, str], list[Signature]]:
    selected = selections(tree, config)
    tree.load(list(selected))
    result = defaultdict(list)
    for file, selection in selected.items():
        for qualified, signature in extract(tree.read(file), file, selection):
            result[selection.root, selection.module, qualified].append(signature)
    return result


def compare(base: Snapshot, head: Snapshot, configs: list[str]) -> list[Finding]:
    def change_count(result: tuple[list[str], Signature]) -> int:
        return len(result[0])

    findings = []
    for config in _config_files(base, head, configs):
        old, new = _surface(base, config), _surface(head, config)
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
                        comparisons = [(differences(before, after), after) for after in group]
                        reasons, after = min(comparisons, key=change_count)
                    else:
                        after = candidates[0]
                        reasons = ["implementation signature removed"]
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
                            )
                        )
    return findings
