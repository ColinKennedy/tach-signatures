"""Resolve Tach interfaces against files in a Git snapshot."""

import posixpath
import re
import tomllib
from collections.abc import Callable
from dataclasses import dataclass
from functools import cache
from pathlib import PurePosixPath
from typing import TypeVar, cast

from regex_rs import Regex, RegexError, escape

from .git import CheckError, Snapshot


def config_path(parent: str, value: str) -> str:
    """Join a configured path and reject one outside the snapshot."""
    value = value.replace("\\", "/")
    result = posixpath.normpath(posixpath.join(parent, value))
    _reject_outside(result, value)

    return result


def _reject_outside(result: str, value: str) -> None:
    if result.startswith(("../", "/")) or result == ".." or re.match(r"^[A-Za-z]:", value):
        raise CheckError(f"path is outside the Git snapshot: {value}")


def table(tree: Snapshot, path: str) -> dict[str, object]:
    """Read and parse a TOML file from a snapshot."""
    try:
        data: dict[str, object] = tomllib.loads(tree.read(path).decode("utf-8"))

        return data
    except (UnicodeError, ValueError) as error:
        raise CheckError(f"{tree.ref}:{path}: {error}") from error


def _strings(value: object) -> tuple[str, ...]:
    if isinstance(value, list):
        items: list[object] = value

        return tuple(item for item in items if isinstance(item, str))

    return ()


def _relative(file: str, root: str) -> str | None:
    if root == ".":
        return file

    if file.startswith(root + "/"):
        return file[len(root) + 1 :]

    return None


def _closest_root(file: str, roots: tuple[str, ...]) -> str | None:
    return next((root for root in roots if _relative(file, root) is not None), None)


def _root_order(root: str) -> tuple[int, str]:
    return -len(PurePosixPath(root).parts), root


def _module_name(file: str) -> str:
    if file == "__init__.py":
        return ""

    if file.endswith("/__init__.py"):
        file = file.removesuffix("/__init__.py")
    else:
        file = file.removesuffix(".py")

    return file.replace("/", ".")


_Pattern = TypeVar("_Pattern", bound=Regex | None)


def _cache_pattern(function: Callable[[str], _Pattern]) -> Callable[[str], _Pattern]:
    cached: Callable[[str], _Pattern] = cache(function)

    return cached


@_cache_pattern
def _dotted(pattern: str) -> Regex:
    parts = [
        ".*" if part == "**" else escape(part).replace(r"\*", "[^.]*")
        for part in pattern.split(".")
    ]

    return Regex(r"^(?:" + r"\.".join(parts) + ")$")


@_cache_pattern
def _regex(pattern: str) -> Regex | None:
    try:
        return Regex(f"^(?:{pattern})$")
    except RegexError:
        # A dotted member glob can also be an invalid bare-name regex.
        return None


def _glob_parts(pattern: str) -> list[str]:
    parts = ["(?s)^"]
    index = 0

    while index < len(pattern):
        char = pattern[index]
        index += 1

        if char in "*?":
            parts.append(".*" if char == "*" else ".")
        elif char == "[":
            start = index + (pattern[index : index + 1] == "!")
            end = pattern.find("]", start + (pattern[start : start + 1] == "]"))

            if end == -1:
                parts.append(r"\[")

                continue

            content = pattern[start:end].replace("\\", r"\\")

            if content.startswith(("^", "]")):
                content = "\\" + content

            if content:
                prefix = "^" if start != index else ""
                parts.append(f"[{prefix}{content}]")
            else:
                parts.append("." if start != index else r"[^\s\S]")

            index = end + 1
        else:
            parts.append(escape(char))

    return parts


@_cache_pattern
def _member_glob(pattern: str) -> Regex | None:
    """Translate the case-sensitive wildcard syntax used by lapsed members."""
    return _regex("".join(_glob_parts(pattern)) + "$")


@dataclass(frozen=True)
class Interface:
    """One ``[[interfaces]]`` entry from a Tach configuration."""

    sources: tuple[str, ...] | None
    expose: tuple[str, ...]

    def matches(self, name: str, owner: str | None, *, private_method: bool = False) -> bool:
        """Whether this entry exposes a name, or a member of a class."""
        for pattern in self.expose:
            left, dot, right = pattern.partition(".")

            if private_method:
                if pattern == name:
                    return True

                if not right.startswith("_"):
                    continue
            else:
                bare = _regex(pattern)

                if bare and bare.is_match(name):
                    return True

            if owner and dot and left and right:
                class_pattern, member_pattern = _member_glob(left), _member_glob(right)

                if (
                    class_pattern
                    and member_pattern
                    and class_pattern.is_match(owner)
                    and member_pattern.is_match(name)
                ):
                    return True

        return False


def _interfaces(data: dict[str, object], domain: str | None = None) -> tuple[Interface, ...]:
    entries = data.get("interfaces")

    if not isinstance(entries, list):
        return ()

    return _parse_interfaces(entries, domain)


def _parse_interfaces(entries: list[object], domain: str | None) -> tuple[Interface, ...]:
    result = []

    for entry in entries:
        if not isinstance(entry, dict):
            continue

        fields = cast(dict[object, object], entry)

        if not (expose := _strings(fields.get("expose"))):
            continue

        raw = fields.get("from")
        sources = _strings(raw) if isinstance(raw, list) else None

        if sources is not None and domain is not None:
            sources = tuple(_resolve_domain_module(domain, source) for source in sources)

        result.append(Interface(sources, expose))

    return tuple(result)


def _resolve_domain_module(domain: str, source: str) -> str:
    if source.startswith("//"):
        return source[2:]

    return ".".join(filter(None, (domain, source)))


@dataclass(frozen=True)
class Selection:
    """The names that Tach exposes from one module."""

    root: str
    module: str
    interfaces: tuple[Interface, ...]
    literals: frozenset[str]

    def exposes(self, name: str, owner: str | None, *, private_method: bool = False) -> bool:
        """Whether a name, or a member of a class, is public."""
        return (owner is None and name in self.literals) or any(
            interface.matches(name, owner, private_method=private_method)
            for interface in self.interfaces
        )


def selections(tree: Snapshot, config: str) -> dict[str, Selection]:
    """Map each file with public names to what it exposes."""
    if config not in tree.files:
        return {}

    data = table(tree, config)
    parent = str(PurePosixPath(config).parent)
    configured = _strings(data.get("source_roots"))
    roots = tuple(
        sorted(
            {config_path(parent, value) for value in configured or (".",)},
            key=_root_order,
        )
    )
    literal_root = config_path(parent, "src")

    if not any(_relative(file, literal_root) is not None for file in tree.files):
        literal_root = parent

    root_interfaces = _interfaces(data)
    all_interfaces = list(root_interfaces)
    domains = {
        file: [root for root in roots if _relative(file, root) is not None]
        for file in tree.files
        if PurePosixPath(file).name == "tach.domain.toml"
    }
    tree.load([file for file, matching_roots in domains.items() if matching_roots])

    for file, matching_roots in domains.items():
        if not matching_roots:
            continue

        domain_data = table(tree, file)

        for domain_source_root in matching_roots:
            path = _relative(file, domain_source_root)
            assert path is not None
            directory = path.rpartition("/")[0]
            all_interfaces.extend(_interfaces(domain_data, directory.replace("/", ".")))

    selected = {}

    for file in tree.files:
        root = _closest_root(file, roots)

        if root is None or not file.endswith(".py"):
            continue

        path = _relative(file, root)
        assert path is not None
        module = _module_name(path)
        adopted = tuple(
            rule
            for rule in all_interfaces
            if module
            and (
                rule.sources is None
                or any(_dotted(pattern).is_match(module) for pattern in rule.sources)
            )
        )
        literal_path = _relative(file, literal_root) if not configured else path
        literal_module = _module_name(literal_path) if literal_path is not None else ""
        literals = (
            frozenset(
                name
                for rule in root_interfaces
                if rule.sources and literal_module in rule.sources
                for name in rule.expose
            )
            if literal_module
            else frozenset()
        )

        if adopted or literals:
            selected[file] = Selection(
                root if adopted or configured else literal_root,
                module if adopted else literal_module,
                adopted,
                literals,
            )

    return selected
