"""Describe static Python API contracts and compare them."""

import ast
from dataclasses import dataclass
from enum import Enum, auto

Function = ast.FunctionDef | ast.AsyncFunctionDef


_CATCH_ALL = ("Exception", "BaseException")


_BINDINGS = {
    "staticmethod": "staticmethod",
    "builtins.staticmethod": "staticmethod",
    "classmethod": "classmethod",
    "builtins.classmethod": "classmethod",
    "property": "property",
    "builtins.property": "property",
    "functools.cached_property": "property",
}


# Decorators that change how callers use a function.
_CALLING_DECORATORS = (
    "abc.abstractmethod",
    "contextlib.contextmanager",
    "contextlib.asynccontextmanager",
)


class ParameterKind(Enum):
    """How a caller can pass a parameter."""

    POSITIONAL_ONLY = auto()
    POSITIONAL_OR_KEYWORD = auto()
    VAR_POSITIONAL = auto()
    KEYWORD_ONLY = auto()
    VAR_KEYWORD = auto()


@dataclass(frozen=True)
class Argument:
    """One parameter of a callable."""

    name: str
    kind: ParameterKind
    default: str | None
    annotation: str | None

    @property
    def keyword(self) -> bool:
        """Whether a caller can pass this by name."""
        return self.kind in {ParameterKind.POSITIONAL_OR_KEYWORD, ParameterKind.KEYWORD_ONLY}

    @property
    def positional(self) -> bool:
        """Whether a caller can pass this by position."""
        return self.kind in {ParameterKind.POSITIONAL_ONLY, ParameterKind.POSITIONAL_OR_KEYWORD}


@dataclass(frozen=True)
class Signature:
    """One public name. Callables have arguments; other names only have a type or value."""

    file: str
    line: int
    name: str
    kind: str
    args: tuple[Argument, ...]
    returns: str | None
    generics: tuple[str, ...]
    display: str
    overload: bool = False
    decorators: tuple[str, ...] = ()
    bases: tuple[str, ...] = ()
    raises: tuple[str, ...] = ()

    def _parameters(self) -> tuple[list[tuple[object, ...]], list[tuple[str, str, str]]]:
        """Split arguments into those in order and those passed only by name."""
        hidden = (ParameterKind.VAR_POSITIONAL, ParameterKind.VAR_KEYWORD)
        ordered: list[tuple[object, ...]] = []
        keywords: list[tuple[str, str, str]] = []

        for arg in self.args:
            if arg.kind == ParameterKind.KEYWORD_ONLY:
                keywords.append((arg.name, str(arg.default), str(arg.annotation)))
            else:
                ordered.append(_positional_contract(arg, hidden))

        return ordered, keywords

    def contract(self) -> tuple[object, ...]:
        """Everything a caller can see, ignoring names that a caller cannot use."""
        ordered, keywords = self._parameters()

        return (
            self.kind,
            tuple(ordered),
            tuple(sorted(keywords)),
            self.returns,
            self.generics,
            self.decorators,
            tuple(sorted(self.bases)),
            self.raises,
        )


class _Raises:
    """Collect what leaves one function body, without entering nested definitions."""

    def __init__(self, imports: dict[str, str]) -> None:
        self.imports = imports
        self.found: set[str] = set()
        self.variables: dict[str, set[str]] = {}

    def visit(self, node: ast.AST, caught: frozenset[str]) -> None:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)):
            return

        if isinstance(node, ast.Assign):
            self.remember(node)

        if isinstance(node, ast.Raise) and node.exc is not None:
            names = self.raised_names(node.exc)

            if not caught.intersection(_CATCH_ALL):
                self.found |= names - caught

        if isinstance(node, (ast.Try, ast.TryStar)):
            self.visit_try(node, caught)

            return

        for child in ast.iter_child_nodes(node):
            self.visit(child, caught)

    def raised_names(self, raised: ast.expr) -> set[str]:
        """Name the classes that a ``raise`` expression can raise."""
        names = None

        if isinstance(raised, ast.Name):
            names = self.variables.get(raised.id)

        return self.class_names(raised) if names is None else names

    def class_names(self, raised: ast.expr) -> set[str]:
        """Name the class that an expression refers to, when it can be known."""
        name = _last_name(raised, self.imports)
        # A lowercase bare name is a variable whose type is not known.
        unknown = isinstance(raised, ast.Name) and raised.id[:1].islower()

        return set() if name is None or unknown else {name}

    def remember(self, node: ast.Assign) -> None:
        """Note which variables hold a newly made object, so raising one names its class."""
        if not isinstance(node.value, ast.Call):
            return

        if name := _last_name(node.value, self.imports):
            for target in node.targets:
                if isinstance(target, ast.Name):
                    self.variables[target.id] = {name}

    def visit_try(self, node: ast.Try | ast.TryStar, caught: frozenset[str]) -> None:
        here = set(caught)

        for handler in node.handlers:
            reraises = any(
                isinstance(child, ast.Raise) and child.exc is None for child in handler.body
            )

            if not reraises:
                here |= _handled_types(handler, self.imports)

        for child in node.body:
            self.visit(child, frozenset(here))

        for handler in node.handlers:
            if handler.name:
                self.variables[handler.name] = _handled_types(handler, self.imports)

            for child in handler.body:
                self.visit(child, caught)

        for child in node.orelse + node.finalbody:
            self.visit(child, caught)


@dataclass(frozen=True)
class _CallShape:
    positional: tuple[Argument, ...]
    keywords: dict[str, Argument]
    required: frozenset[str]
    blocked: frozenset[str]
    star: bool


def expression(node: ast.AST | None) -> str | None:
    """Write an optional syntax node back as source."""
    return ast.unparse(node) if node is not None else None


def _argument(node: ast.arg, kind: ParameterKind, default: ast.expr | None = None) -> Argument:
    annotation = expression(node.annotation) or node.type_comment

    return Argument(node.arg, kind, expression(default), annotation)


def _arguments(args: ast.arguments) -> tuple[Argument, ...]:
    positional = args.posonlyargs + args.args
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    result = [
        _argument(
            arg,
            ParameterKind.POSITIONAL_ONLY
            if index < len(args.posonlyargs)
            else ParameterKind.POSITIONAL_OR_KEYWORD,
            default,
        )
        for index, (arg, default) in enumerate(zip(positional, defaults, strict=True))
    ]

    if args.vararg:
        result.append(_argument(args.vararg, ParameterKind.VAR_POSITIONAL))

    result.extend(
        _argument(arg, ParameterKind.KEYWORD_ONLY, default)
        for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
    )

    if args.kwarg:
        result.append(_argument(args.kwarg, ParameterKind.VAR_KEYWORD))

    return tuple(result)


def _is_generator(function: Function) -> bool:
    pending: list[ast.AST] = list(function.body)

    while pending:
        node = pending.pop()

        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return True

        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            pending.extend(ast.iter_child_nodes(node))

    return False


def _positional_contract(arg: Argument, hidden: tuple[ParameterKind, ...]) -> tuple[object, ...]:
    unnamed = arg.kind == ParameterKind.POSITIONAL_ONLY or arg.kind in hidden
    name = "" if unnamed else arg.name

    return arg.kind, name, arg.default, arg.annotation


def _last_name(node: ast.expr, imports: dict[str, str]) -> str | None:
    """Name an exception class so that the way it was imported does not matter."""
    if isinstance(node, ast.Call):
        node = node.func

    if not isinstance(node, (ast.Name, ast.Attribute)):
        return None

    first, dot, rest = ast.unparse(node).partition(".")

    return (imports.get(first, first) + dot + rest).rpartition(".")[2]


def _handled_types(handler: ast.ExceptHandler, imports: dict[str, str]) -> set[str]:
    if handler.type is None:
        return {"BaseException"}

    nodes = handler.type.elts if isinstance(handler.type, ast.Tuple) else [handler.type]

    return {name for node in nodes if (name := _last_name(node, imports))}


def raised_by(node: Function, imports: dict[str, str]) -> tuple[str, ...]:
    """List the exceptions a function itself raises and does not catch."""
    collector = _Raises(imports)

    for statement in node.body:
        collector.visit(statement, frozenset())

    return tuple(sorted(collector.found))


def decorator_names(node: Function, imports: dict[str, str]) -> set[str]:
    """Name each decorator by the module it was imported from."""
    names = set()

    for decorator in node.decorator_list:
        name = ast.unparse(decorator)
        first, dot, rest = name.partition(".")
        names.add(imports.get(first, first) + dot + rest)

    return names


def callable_signature(
    node: Function, file: str, imports: dict[str, str], in_class: bool
) -> Signature:
    """Describe one function or method."""
    names = decorator_names(node, imports)
    binding = "function"

    if in_class:
        binding = "instance method"
        binding = next((_BINDINGS[name] for name in sorted(names) if name in _BINDINGS), binding)

    execution = "async " if isinstance(node, ast.AsyncFunctionDef) else ""

    if _is_generator(node):
        execution += "generator "

    args = _arguments(node.args)

    if binding == "classmethod" and args and args[0].positional:
        args = args[1:]

    returns = expression(node.returns) or node.type_comment
    parameters: tuple[ast.AST, ...] | list[ast.AST] = getattr(node, "type_params", ())
    generics = tuple(ast.unparse(param) for param in parameters)
    generic_display = f"[{', '.join(generics)}]" if generics else ""
    display = f"{execution}{node.name}{generic_display}({ast.unparse(node.args)})"

    if returns is not None:
        display += f" -> {returns}"

    return Signature(
        file,
        node.lineno,
        node.name,
        execution + binding,
        args,
        returns,
        generics,
        display,
        bool({"typing.overload", "typing_extensions.overload"} & names),
        tuple(sorted(names - _BINDINGS.keys())),
        raises=raised_by(node, imports),
    )


def _call_shape(args: tuple[Argument, ...], count: int) -> _CallShape | None:
    positional = tuple(arg for arg in args if arg.positional)
    varargs = next((arg for arg in args if arg.kind == ParameterKind.VAR_POSITIONAL), None)
    excess = count - len(positional)

    if excess > 0 and varargs is None:
        return None

    filled = positional[:count]
    remaining = [arg for arg in args if arg not in filled]

    if any(arg.kind == ParameterKind.POSITIONAL_ONLY and arg.default is None for arg in remaining):
        return None

    keywords = {arg.name: arg for arg in remaining if arg.keyword}
    required = frozenset(name for name, arg in keywords.items() if arg.default is None)
    blocked = frozenset(arg.name for arg in filled if arg.keyword)
    star = any(arg.kind == ParameterKind.VAR_KEYWORD for arg in args)

    if varargs is not None and excess > 0:
        filled += (varargs,) * excess

    return _CallShape(filled, keywords, required, blocked, star)


def _layout_change(old: Signature, new: Signature) -> str | None:
    old_positions = [arg.name for arg in old.args if arg.positional]
    new_positions = [arg.name for arg in new.args if arg.positional]
    limit = max(len(old_positions), len(new_positions)) + 1

    for count in range(limit + 1):
        previous = _call_shape(old.args, count)

        if previous is None:
            continue

        current = _call_shape(new.args, count)

        if current is None:
            return f"previously valid calls with {count} positional argument(s) can fail"

        if required := sorted(current.required - previous.required):
            return f"previously valid calls can now require {', '.join(required)}"

        if lost := sorted(previous.keywords.keys() - current.keywords.keys()):
            return f"keyword argument(s) removed or rebound: {', '.join(lost)}"

        if previous.star:
            if not current.star:
                return "arbitrary keyword arguments are no longer accepted"

            if blocked := sorted(current.blocked - previous.blocked):
                return f"previously valid keyword argument(s) can conflict: {', '.join(blocked)}"

            if rebound := sorted(
                current.keywords.keys() - previous.keywords.keys() - previous.blocked
            ):
                return (
                    f"arguments previously passed through **kwargs can bind to {', '.join(rebound)}"
                )

        for before, after in zip(previous.positional, current.positional, strict=True):
            if before.kind == after.kind == ParameterKind.VAR_POSITIONAL:
                continue

            if (
                before.kind == ParameterKind.POSITIONAL_ONLY
                and after.positional
                and (before.name == after.name or before.name not in new_positions)
            ):
                continue

            if before.name != after.name or (
                ParameterKind.VAR_POSITIONAL in (before.kind, after.kind)
                and before.kind != after.kind
            ):
                return f"positional argument {before.name} now binds to {after.name}"

    return None


def _argument_changes(old: Signature, new: Signature) -> list[str]:
    """List changed defaults and annotations of arguments present in both."""
    reasons = []
    new_by_name = {arg.name: arg for arg in new.args}
    new_positional = [arg for arg in new.args if arg.positional]
    new_variadic = {
        arg.kind: arg
        for arg in new.args
        if arg.kind in (ParameterKind.VAR_POSITIONAL, ParameterKind.VAR_KEYWORD)
    }

    for index, old_arg in enumerate(old.args):
        counterpart = new_by_name.get(old_arg.name)

        if old_arg.kind == ParameterKind.POSITIONAL_ONLY and index < len(new_positional):
            counterpart = new_positional[index]
        elif old_arg.kind in (ParameterKind.VAR_POSITIONAL, ParameterKind.VAR_KEYWORD):
            counterpart = new_variadic.get(old_arg.kind)

        if counterpart is None:
            continue

        if old_arg.default is not None and old_arg.default != counterpart.default:
            reasons.append(f"default changed for {old_arg.name}")

        if old_arg.annotation != counterpart.annotation:
            reasons.append(f"annotation changed for {old_arg.name}")

    return reasons


def _contract_set_changes(old: Signature, new: Signature) -> list[str]:
    """List removed base classes and newly raised exceptions."""
    reasons = []

    if lost := sorted(set(old.bases) - set(new.bases)):
        reasons.append(f"base class(es) removed: {', '.join(lost)}")

    if added := sorted(set(new.raises) - set(old.raises)):
        reasons.append(f"now raises {', '.join(added)}")

    return reasons


def _behaviour_changes(old: Signature, new: Signature) -> list[str]:
    reasons = []

    if old.kind != new.kind:
        reasons.append(f"kind changed from {old.kind} to {new.kind}")

    reasons.extend(_contract_set_changes(old, new))

    for name in _CALLING_DECORATORS:
        if (name in old.decorators) != (name in new.decorators):
            reasons.append(f"{name} added or removed")

    if layout := _layout_change(old, new):
        reasons.append(layout)

    if old.returns != new.returns:
        label = {"attribute": "type or value", "type alias": "aliased type"}
        reasons.append(f"{label.get(old.kind, 'return annotation')} changed")

    return reasons


def differences(old: Signature, new: Signature) -> list[str]:
    """List the reasons that a change can break callers."""
    reasons = _behaviour_changes(old, new)

    if old.generics != new.generics:
        reasons.append("type parameters changed")

    return reasons + _argument_changes(old, new)
