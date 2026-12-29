"""Read the public names of a module from source, without importing it."""

import ast
from collections.abc import Callable, Iterator
from dataclasses import dataclass, replace

from .git import CheckError
from .signatures import (
    Argument,
    ParameterKind,
    Signature,
    callable_signature,
    decorator_names,
    expression,
    raised_by,
)
from .tach import Selection

# Finds the file and source of a module in the same snapshot.
Lookup = Callable[[str], tuple[str, bytes] | None]


_CONSTRUCTORS = ("__init__", "__new__")


_PUBLIC_DUNDERS = (*_CONSTRUCTORS, "__call__")


# Class decorators that leave the constructor alone.
_PLAIN_DECORATORS = ("typing.final", "typing.runtime_checkable", "functools.total_ordering")


# Bases that add neither a constructor nor members.
_EMPTY_BASES = ("object", "builtins.object", "abc.ABC", "typing.Generic", "typing.Protocol")


# Standard library exception classes with lowercase names.
_LOWERCASE_EXCEPTIONS = ("error", "gaierror", "herror", "timeout")


@dataclass(frozen=True)
class IgnoredClass:
    """A class entry that member entries for the same class replace."""

    name: str
    file: str
    line: int
    entries: tuple[str, ...]


@dataclass(frozen=True)
class _Module:
    name: str
    file: str
    tree: ast.Module

    def import_names(self, node: ast.Import | ast.ImportFrom) -> dict[str, str]:
        if isinstance(node, ast.Import):
            return {
                alias.asname or alias.name.split(".")[0]: alias.name
                if alias.asname
                else alias.name.split(".")[0]
                for alias in node.names
            }

        source = self.source_of(node)

        return {
            alias.asname or alias.name: f"{source}.{alias.name}" if source else alias.name
            for alias in node.names
            if alias.name != "*"
        }

    def source_of(self, node: ast.ImportFrom) -> str:
        if not node.level:
            return node.module or ""

        parts = self.parent_parts(node.level)

        return ".".join([*parts, *([node.module] if node.module else [])])

    def parent_parts(self, level: int) -> list[str]:
        parts = self.name.split(".") if self.name else []
        is_package = self.file.rpartition("/")[2] == "__init__.py"
        drop = level - 1 if is_package else level

        return parts[: max(len(parts) - drop, 0)]

    def imports(self) -> dict[str, str]:
        result: dict[str, str] = {}

        for node in _direct_statements(self.tree):
            if isinstance(node, ast.Import | ast.ImportFrom):
                result.update(self.import_names(node))

        return result


@dataclass(frozen=True)
class _Class:
    node: ast.ClassDef
    module: _Module
    imports: dict[str, str]
    # Classes visible by a bare name where this one is defined.
    known: dict[str, "_Class"]

    def resolve(self, node: ast.expr) -> str:
        first, dot, rest = ast.unparse(node).partition(".")

        return self.imports.get(first, first) + dot + rest

    def dataclass_decorator(self) -> ast.expr | None:
        for decorator in self.node.decorator_list:
            target = decorator.func if isinstance(decorator, ast.Call) else decorator

            if self.resolve(target) == "dataclasses.dataclass":
                return decorator

        return None


class _Project:
    def __init__(self, lookup: Lookup) -> None:
        self.lookup = lookup
        self.modules: dict[str, _Module | None] = {}

    def module(self, name: str) -> _Module | None:
        if name not in self.modules:
            found = self.lookup(name)
            self.modules[name] = _parse(name, *found) if found else None

        return self.modules[name]

    def split(self, dotted: str) -> tuple[_Module | None, str]:
        """Load the module that a dotted name belongs to, and return the rest."""
        source, _, name = dotted.rpartition(".")

        return (self.module(source) if source else None), name

    def find(
        self, dotted: str, seen: frozenset[str] = frozenset()
    ) -> tuple[_Module, ast.stmt] | None:
        """Follow imports to the statement that defines a dotted name."""
        if dotted in seen:
            return None

        seen = seen | {dotted}
        module, name = self.split(dotted)

        if module is None:
            return None

        found: tuple[_Module, ast.stmt] | None = None
        stars = []

        for node in _direct_statements(module.tree):
            if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
                if node.name == name:
                    found = module, node
            elif isinstance(node, ast.Import | ast.ImportFrom):
                if isinstance(node, ast.ImportFrom) and node.names[0].name == "*":
                    stars.append(module.source_of(node))
                elif target := module.import_names(node).get(name):
                    found = self.find(target, seen) or found
            elif name in _assigned(node):
                found = module, node

        for star in stars:
            found = found or self.find(f"{star}.{name}", seen)

        return found

    def class_(self, module: _Module, node: ast.ClassDef) -> _Class:
        known = {
            child.name: _Class(child, module, module.imports(), {})
            for child in _direct_statements(module.tree)
            if isinstance(child, ast.ClassDef) and child.lineno < node.lineno
        }

        return _Class(node, module, module.imports(), known)

    def parents(self, item: _Class) -> tuple[list[_Class], bool]:
        """Return readable base classes and whether every base could be read."""
        result, complete = [], True

        for base in item.node.bases:
            plain = _subscripted(base)
            dotted = item.resolve(plain)

            if dotted in _EMPTY_BASES or dotted in ("typing.NamedTuple", "typing.TypedDict"):
                continue

            local = item.known.get(ast.unparse(plain))

            if local is not None:
                result.append(self.class_(local.module, local.node))

                continue

            found = self.find(dotted)

            if found and isinstance(found[1], ast.ClassDef):
                result.append(self.class_(found[0], found[1]))
            else:
                complete = False

        return result, complete

    def lineage(self, item: _Class) -> tuple[list[_Class], bool]:
        """List a class and its readable ancestors, nearest first."""
        order: list[_Class] = []
        complete = True
        pending, visited = [item], set()

        while pending:
            current = pending.pop(0)
            key = current.module.file, current.node.lineno

            if key in visited:
                continue

            visited.add(key)
            order.append(current)
            parents, readable = self.parents(current)
            complete = complete and readable
            pending[:0] = parents

        return order, complete


class _Reader:
    def __init__(
        self, project: _Project, selection: Selection, warn: Callable[[IgnoredClass], None]
    ) -> None:
        self.project = project
        self.selection = selection
        self.warn = warn

    def function(
        self,
        node: ast.FunctionDef | ast.AsyncFunctionDef,
        file: str,
        imports: dict[str, str],
        path: tuple[str, ...],
        name: str,
    ) -> tuple[str, Signature]:
        names = decorator_names(node, imports)
        accessor = next(
            (part for part in ("setter", "deleter") if f"{node.name}.{part}" in names), ""
        )
        qualified = ".".join((*path, name)) + (f"@{accessor}" if accessor else "")

        return qualified, callable_signature(node, file, imports, bool(path))

    def class_(
        self, item: _Class, path: tuple[str, ...], covered: bool
    ) -> Iterator[tuple[str, Signature]]:
        """Yield a class and its members, including inherited ones."""
        owner = path[-1]
        prefix = ".".join(path)

        if covered:
            bases = tuple(item.resolve(base) for base in item.node.bases)
            display = f"class {owner}({', '.join(bases)})"

            yield (
                prefix,
                Signature(
                    item.module.file,
                    item.node.lineno,
                    owner,
                    "class",
                    (),
                    None,
                    (),
                    display,
                    bases=bases,
                ),
            )

        def exposed(name: str, *, method: bool = False) -> bool:
            public = _is_public(name)

            return (covered and public) or self.selection.exposes(
                name, owner, private_method=method and not public
            )

        claimed: set[str] = set()
        enum = _is_enum(self.project, item)

        for current in self.project.lineage(item)[0]:
            defined: set[str] = set()

            for node in _direct_statements(current.node):
                if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                    defined.add(node.name)

                    if node.name not in claimed and exposed(node.name, method=True):
                        yield self.function(
                            node, current.module.file, current.imports, path, node.name
                        )
                elif isinstance(node, ast.ClassDef):
                    defined.add(node.name)

                    if node.name not in claimed:
                        nested = _Class(node, current.module, current.imports, current.known)

                        yield from self.class_(nested, (*path, node.name), exposed(node.name))
                else:
                    for name in _assigned(node):
                        defined.add(name)

                        if name not in claimed and exposed(name):
                            signature = _value(current.module.file, name, node, enum)

                            yield f"{prefix}.{name}", signature

            claimed |= defined

        written = _written_constructors(item)
        wanted = not written and (covered or self.selection.exposes("__init__", owner))

        if wanted and "__init__" not in claimed and (made := _constructor(self.project, item)):
            yield f"{prefix}.__init__", made

    def covers(self, item: _Class, name: str) -> bool:
        """Whether every public member of a class is exposed.

        Listing one of its methods, such as ``Client.send``, replaces a ``Client``
        entry, so that only the listed methods are public.

        """
        methods = frozenset(
            node.name
            for current in self.project.lineage(item)[0]
            for node in _direct_statements(current.node)
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef)
        )
        # A generated constructor has no ``def`` to find.
        entries = self.selection.entries_for_methods(name, methods | {"__init__"})

        if not entries:
            return self.selection.exposes(name, None)

        if self.selection.exposes_without_naming(name):
            return True

        if self.selection.names(name):
            qualified = f"{item.module.name}.{name}" if item.module.name else name
            self.warn(IgnoredClass(qualified, item.module.file, item.node.lineno, entries))

        return False

    def module(self, module: _Module) -> Iterator[tuple[str, Signature]]:
        imports: dict[str, str] = {}

        for node in _direct_statements(module.tree):
            if isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
                if self.selection.exposes(node.name, None):
                    yield self.function(node, module.file, imports, (), node.name)
            elif isinstance(node, ast.ClassDef):
                item = self.project.class_(module, node)

                yield from self.class_(item, (node.name,), self.covers(item, node.name))
            elif isinstance(node, ast.Import | ast.ImportFrom):
                names = module.import_names(node)
                imports.update(names)

                for name, target in names.items():
                    if self.selection.exposes(name, None) or self.selection.member_entries(name):
                        yield from self.reexport(name, target)
            else:
                for name in _assigned(node):
                    if self.selection.exposes(name, None):
                        yield name, _value(module.file, name, node, False)

    def reexport(self, name: str, target: str) -> Iterator[tuple[str, Signature]]:
        """Check an imported public name against its definition."""
        found = self.project.find(target)

        if found is None:
            return

        module, node = found

        if isinstance(node, ast.ClassDef):
            item = self.project.class_(module, node)

            yield from self.class_(item, (name,), self.covers(item, name))
        elif not self.selection.exposes(name, None):
            return
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            yield self.function(node, module.file, module.imports(), (), name)
        else:
            yield name, _value(module.file, name, node, False)


def _is_public(name: str) -> bool:
    return name in _PUBLIC_DUNDERS or not name.startswith("_")


def _direct_statements(node: ast.AST) -> Iterator[ast.stmt]:
    """Flatten conditional blocks while preserving Python's definition scopes."""
    for child in ast.iter_child_nodes(node):
        if (
            isinstance(
                child,
                (
                    ast.AnnAssign,
                    ast.Assign,
                    ast.AsyncFunctionDef,
                    ast.ClassDef,
                    ast.FunctionDef,
                    ast.Import,
                    ast.ImportFrom,
                ),
            )
            or type(child).__name__ == "TypeAlias"
        ):
            yield child  # type: ignore[misc]
        elif isinstance(child, (ast.stmt, ast.ExceptHandler, ast.match_case)):
            yield from _direct_statements(child)


def _keywords(node: ast.expr) -> dict[str, ast.expr]:
    if not isinstance(node, ast.Call):
        return {}

    return {item.arg: item.value for item in node.keywords if item.arg}


def _is_constant(node: ast.expr | None, value: bool) -> bool:
    return isinstance(node, ast.Constant) and node.value is value


def _subscripted(node: ast.expr) -> ast.expr:
    return node.value if isinstance(node, ast.Subscript) else node


def _annotated_fields(item: _Class) -> Iterator[tuple[str, ast.AnnAssign]]:
    for node in _direct_statements(item.node):
        if isinstance(node, ast.AnnAssign) and isinstance(node.target, ast.Name):
            yield node.target.id, node


def _parse(name: str, file: str, source: bytes) -> _Module:
    try:
        tree = ast.parse(source, filename=file, type_comments=True)
    except (SyntaxError, ValueError) as error:
        raise CheckError(f"{file}: {error}") from error

    return _Module(name, file, tree)


def _assigned(node: ast.stmt) -> list[str]:
    if isinstance(node, ast.AnnAssign):
        targets: list[ast.expr] = [node.target]
    elif isinstance(node, ast.Assign):
        targets = node.targets
    else:
        alias: object = getattr(node, "name", None)
        targets = [alias] if isinstance(alias, ast.Name) else []

    return [target.id for target in targets if isinstance(target, ast.Name)]


def _value(file: str, name: str, node: ast.stmt, keep_value: bool) -> Signature:
    """Describe a variable, class attribute, enum member or type alias."""
    kind, described = "attribute", None
    value: ast.expr | None = getattr(node, "value", None)

    if isinstance(node, ast.AnnAssign):
        described = ast.unparse(node.annotation)

        if described.endswith("TypeAlias"):
            kind, described = "type alias", expression(value)
    elif type(node).__name__ == "TypeAlias":
        kind, described = "type alias", expression(value)
    elif isinstance(value, (ast.Subscript, ast.BinOp, ast.Name, ast.Attribute)):
        kind, described = "type alias", ast.unparse(value)

    if keep_value:
        described = expression(value)

    display = f"{name}: {described}" if described else name

    return Signature(file, node.lineno, name, kind, (), described, (), display)


def _dataclass_fields(project: _Project, item: _Class) -> dict[str, Argument]:
    """List constructor arguments in field order, starting with those of base classes."""
    result: dict[str, Argument] = {}

    for current in reversed(project.lineage(item)[0]):
        decorator = current.dataclass_decorator()
        typed = _is_typed_dict(current)

        if decorator is None and not typed:
            continue

        options = _keywords(decorator) if decorator else {}
        keyword_only = typed or _is_constant(options.get("kw_only"), True)
        total = not _is_constant(_class_keywords(current).get("total"), False)

        for name, node in _annotated_fields(current):
            kind = current.resolve(_subscripted(node.annotation))

            if kind == "typing.ClassVar":
                continue

            if kind == "dataclasses.KW_ONLY":
                keyword_only = True

                continue

            default = expression(node.value)

            if typed:
                optional = kind.endswith(".NotRequired") or (
                    not total and not kind.endswith(".Required")
                )
                default = "..." if optional else None

            field_keyword_only = keyword_only
            value = node.value

            if isinstance(value, ast.Call) and current.resolve(value.func) == "dataclasses.field":
                extra = _keywords(value)

                if _is_constant(extra.get("init"), False):
                    result.pop(name, None)

                    continue

                if "kw_only" in extra:
                    field_keyword_only = _is_constant(extra["kw_only"], True)

                default = expression(extra.get("default"))

                if factory := extra.get("default_factory"):
                    default = f"<factory {ast.unparse(factory)}>"

            result[name] = Argument(
                name,
                ParameterKind.KEYWORD_ONLY
                if field_keyword_only
                else ParameterKind.POSITIONAL_OR_KEYWORD,
                default,
                ast.unparse(node.annotation),
            )

    return result


def _class_keywords(item: _Class) -> dict[str, ast.expr]:
    return {keyword.arg: keyword.value for keyword in item.node.keywords if keyword.arg}


def _has_base(item: _Class, name: str) -> bool:
    return any(item.resolve(base) == name for base in item.node.bases)


def _is_typed_dict(item: _Class) -> bool:
    return _has_base(item, "typing.TypedDict") or _has_base(item, "typing_extensions.TypedDict")


def _is_enum(project: _Project, item: _Class) -> bool:
    return any(
        current.resolve(base).endswith(("Enum", "Flag"))
        for current in project.lineage(item)[0]
        for base in current.node.bases
    )


def _generated(item: _Class, fields: list[Argument]) -> Signature:
    receiver = Argument("self", ParameterKind.POSITIONAL_OR_KEYWORD, None, None)
    keyword_only = [arg for arg in fields if arg.kind == ParameterKind.KEYWORD_ONLY]
    ordered = [arg for arg in fields if arg not in keyword_only] + keyword_only
    display = ["self"]

    for arg in ordered:
        if arg.kind == ParameterKind.KEYWORD_ONLY and "*" not in display:
            display.append("*")

        text = f"{arg.name}: {arg.annotation}" if arg.annotation else arg.name
        display.append(text if arg.default is None else f"{text} = {arg.default}")

    return Signature(
        item.module.file,
        item.node.lineno,
        "__init__",
        "instance method",
        (receiver, *ordered),
        None,
        (),
        f"__init__({', '.join(display)})",
    )


def _written_constructors(item: _Class) -> list[ast.FunctionDef]:
    return [
        node
        for node in _direct_statements(item.node)
        if isinstance(node, ast.FunctionDef) and node.name in _CONSTRUCTORS
    ]


def _post_init_raises(order: list[_Class]) -> tuple[str, ...]:
    for current in order:
        for node in _direct_statements(current.node):
            if isinstance(node, ast.FunctionDef) and node.name == "__post_init__":
                return raised_by(node, current.imports)

    return ()


def _constructor(project: _Project, item: _Class) -> Signature | None:
    """Describe the constructor of a class that does not write its own.

    Returns None when the source does not say what the constructor is.

    """
    order, complete = project.lineage(item)

    for current in order:
        if written := _written_constructors(current):
            node = written[-1]
            signature = callable_signature(node, current.module.file, current.imports, True)

            return replace(signature, name="__init__")

        decorator = current.dataclass_decorator()
        generates = decorator and not _is_constant(_keywords(decorator).get("init"), False)

        if generates or _is_typed_dict(current):
            generated = _generated(item, list(_dataclass_fields(project, current).values()))

            return replace(generated, raises=_post_init_raises(order))

        if _has_base(current, "typing.NamedTuple"):
            fields = [
                Argument(
                    name,
                    ParameterKind.POSITIONAL_OR_KEYWORD,
                    expression(node.value),
                    ast.unparse(node.annotation),
                )
                for name, node in _annotated_fields(current)
            ]

            return _generated(item, fields)

    protocol = any(
        item.resolve(_subscripted(base)) == "typing.Protocol" for base in item.node.bases
    )
    plain = all(item.resolve(node) in _PLAIN_DECORATORS for node in item.node.decorator_list)

    if complete and plain and not protocol and not item.node.keywords:
        return _generated(item, [])

    return None


def _returned_names(module: _Module) -> dict[str, str]:
    """Map each function in a module to the class named by its return type."""
    functions = (
        node
        for node in ast.walk(module.tree)
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef))
    )

    return {
        node.name: ast.unparse(node.returns).rpartition(".")[2]
        for node in functions
        if isinstance(node.returns, (ast.Name, ast.Attribute))
    }


def _exception_name(name: str, helpers: dict[str, str]) -> str | None:
    if not name.lstrip("_")[:1].islower():
        return name

    if returned := helpers.get(name):
        return returned if returned[:1].isupper() else None

    return name if name in _LOWERCASE_EXCEPTIONS else None


def _exception_names(raised: tuple[str, ...], helpers: dict[str, str]) -> tuple[str, ...]:
    """Replace helpers that build an exception, such as ``raise _invalid(x)``."""
    result = {_exception_name(name, helpers) for name in raised}

    return tuple(sorted(name for name in result if name))


def extract(
    source: bytes,
    file: str,
    selection: Selection,
    lookup: Lookup | None = None,
    warn: Callable[[IgnoredClass], None] = lambda ignored: None,
) -> Iterator[tuple[str, Signature]]:
    """Yield the public names that a selection exposes in one module.

    Args:
        source: The module's source code.
        file: Its repository path.
        selection: What Tach exposes from it.
        lookup: Finds other modules, to follow re-exports and base classes.
        warn: Receives each class entry that member entries replace.

    """
    project = _Project(lookup or (lambda name: None))
    main = _parse(selection.module, file, source)
    helpers: dict[str, dict[str, str]] = {}

    for qualified, signature in _Reader(project, selection, warn).module(main):
        if signature.raises:
            if signature.file not in helpers:
                modules = [main, *(module for module in project.modules.values() if module)]
                found = next(module for module in modules if module.file == signature.file)
                helpers[signature.file] = _returned_names(found)

            raises = _exception_names(signature.raises, helpers[signature.file])
            signature = replace(signature, raises=raises)

        yield qualified, signature
