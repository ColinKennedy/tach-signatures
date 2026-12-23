"""Compare static Python call contracts."""

import ast
from collections.abc import Iterator
from dataclasses import dataclass
from enum import Enum, auto

from .git import CheckError
from .tach import Selection

_Node = ast.FunctionDef | ast.AsyncFunctionDef


def _expression(node: ast.AST | None) -> str | None:
    return ast.unparse(node) if node is not None else None


class _ParameterKind(Enum):
    POSITIONAL_ONLY = auto()
    POSITIONAL_OR_KEYWORD = auto()
    VAR_POSITIONAL = auto()
    KEYWORD_ONLY = auto()
    VAR_KEYWORD = auto()


@dataclass(frozen=True)
class Argument:
    name: str
    kind: _ParameterKind
    default: str | None
    annotation: str | None

    @property
    def keyword(self) -> bool:
        return self.kind in {_ParameterKind.POSITIONAL_OR_KEYWORD, _ParameterKind.KEYWORD_ONLY}

    @property
    def positional(self) -> bool:
        return self.kind in {_ParameterKind.POSITIONAL_ONLY, _ParameterKind.POSITIONAL_OR_KEYWORD}


def _argument(node: ast.arg, kind: _ParameterKind, default: ast.expr | None = None) -> Argument:
    return Argument(node.arg, kind, _expression(default), _expression(node.annotation))


def _arguments(args: ast.arguments) -> tuple[Argument, ...]:
    positional = args.posonlyargs + args.args
    defaults = [None] * (len(positional) - len(args.defaults)) + list(args.defaults)
    result = [
        _argument(
            arg,
            _ParameterKind.POSITIONAL_ONLY
            if index < len(args.posonlyargs)
            else _ParameterKind.POSITIONAL_OR_KEYWORD,
            default,
        )
        for index, (arg, default) in enumerate(zip(positional, defaults, strict=True))
    ]
    if args.vararg:
        result.append(_argument(args.vararg, _ParameterKind.VAR_POSITIONAL))
    result.extend(
        _argument(arg, _ParameterKind.KEYWORD_ONLY, default)
        for arg, default in zip(args.kwonlyargs, args.kw_defaults, strict=True)
    )
    if args.kwarg:
        result.append(_argument(args.kwarg, _ParameterKind.VAR_KEYWORD))
    return tuple(result)


def _is_generator(function: _Node) -> bool:
    pending: list[ast.AST] = list(function.body)
    while pending:
        node = pending.pop()
        if isinstance(node, (ast.Yield, ast.YieldFrom)):
            return True
        if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda, ast.ClassDef)):
            pending.extend(ast.iter_child_nodes(node))
    return False


@dataclass(frozen=True)
class Signature:
    file: str
    line: int
    name: str
    kind: str
    args: tuple[Argument, ...]
    returns: str | None
    generics: tuple[str, ...]
    display: str
    overload: bool


def _decorators(node: _Node, imports: dict[str, str]) -> set[str]:
    names = set()
    for decorator in node.decorator_list:
        name = ast.unparse(decorator)
        first, dot, rest = name.partition(".")
        names.add(imports.get(first, first) + dot + rest)
    return names


def _signature(node: _Node, file: str, names: set[str], in_class: bool) -> Signature:
    binding = "function"
    if in_class:
        binding = "instance method"
        for decorator in ("staticmethod", "classmethod", "property"):
            if {decorator, f"builtins.{decorator}"} & names:
                binding = decorator
                break
    execution = "async " if isinstance(node, ast.AsyncFunctionDef) else ""
    if _is_generator(node):
        execution += "generator "
    args = _arguments(node.args)
    if binding == "classmethod" and args and args[0].positional:
        args = args[1:]
    returns = _expression(node.returns)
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
    )


def _direct_statements(node: ast.AST) -> Iterator[ast.stmt]:
    """Flatten conditional blocks while preserving Python's definition scopes."""
    for child in ast.iter_child_nodes(node):
        if isinstance(
            child,
            (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Import, ast.ImportFrom),
        ):
            yield child
        elif isinstance(child, (ast.stmt, ast.ExceptHandler, ast.match_case)):
            yield from _direct_statements(child)


def _import_names(node: ast.Import | ast.ImportFrom) -> dict[str, str]:
    if isinstance(node, ast.Import):
        return {
            alias.asname or alias.name.split(".")[0]: alias.name
            if alias.asname
            else alias.name.split(".")[0]
            for alias in node.names
        }
    if node.level == 0 and node.module:
        return {alias.asname or alias.name: f"{node.module}.{alias.name}" for alias in node.names}
    return {}


def _definitions(
    scope: ast.Module | ast.ClassDef,
    file: str,
    selection: Selection,
    path: tuple[str, ...],
    inherited_imports: dict[str, str],
) -> Iterator[tuple[str, Signature]]:
    imports = inherited_imports.copy()
    for node in _direct_statements(scope):
        if isinstance(node, ast.Import | ast.ImportFrom):
            imports.update(_import_names(node))
        elif isinstance(node, ast.ClassDef):
            yield from _definitions(node, file, selection, (*path, node.name), imports)
        elif isinstance(node, ast.FunctionDef | ast.AsyncFunctionDef):
            owner = path[-1] if path else None
            if selection.exposes(node.name, owner):
                names = _decorators(node, imports)
                accessor = next(
                    (
                        suffix
                        for suffix in ("setter", "deleter")
                        if f"{node.name}.{suffix}" in names
                    ),
                    "",
                )
                qualified = ".".join((*path, node.name))
                if accessor:
                    qualified += f"@{accessor}"
                yield qualified, _signature(node, file, names, owner is not None)


def extract(
    source: bytes,
    file: str,
    selection: Selection,
) -> Iterator[tuple[str, Signature]]:
    try:
        module = ast.parse(source, filename=file, type_comments=True)
    except (SyntaxError, ValueError) as error:
        raise CheckError(f"{file}: {error}") from error
    yield from _definitions(module, file, selection, (), {})


@dataclass(frozen=True)
class _CallShape:
    positional: tuple[Argument, ...]
    keywords: dict[str, Argument]
    required: frozenset[str]
    blocked: frozenset[str]
    star: bool


def _call_shape(args: tuple[Argument, ...], count: int) -> _CallShape | None:
    positional = tuple(arg for arg in args if arg.positional)
    varargs = next((arg for arg in args if arg.kind == _ParameterKind.VAR_POSITIONAL), None)
    excess = count - len(positional)
    if excess > 0 and varargs is None:
        return None
    filled = positional[:count]
    remaining = [arg for arg in args if arg not in filled]
    if any(arg.kind == _ParameterKind.POSITIONAL_ONLY and arg.default is None for arg in remaining):
        return None
    keywords = {arg.name: arg for arg in remaining if arg.keyword}
    required = frozenset(name for name, arg in keywords.items() if arg.default is None)
    blocked = frozenset(arg.name for arg in filled if arg.keyword)
    star = any(arg.kind == _ParameterKind.VAR_KEYWORD for arg in args)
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
            if before.kind == after.kind == _ParameterKind.VAR_POSITIONAL:
                continue
            if (
                before.kind == _ParameterKind.POSITIONAL_ONLY
                and after.positional
                and (before.name == after.name or before.name not in new_positions)
            ):
                continue
            if before.name != after.name or (
                _ParameterKind.VAR_POSITIONAL in (before.kind, after.kind)
                and before.kind != after.kind
            ):
                return f"positional argument {before.name} now binds to {after.name}"
    return None


def differences(old: Signature, new: Signature) -> list[str]:
    reasons = []
    if old.kind != new.kind:
        reasons.append(f"callable kind changed from {old.kind} to {new.kind}")
    if layout := _layout_change(old, new):
        reasons.append(layout)
    if old.returns != new.returns:
        reasons.append("return annotation changed")
    if old.generics != new.generics:
        reasons.append("type parameters changed")
    new_by_name = {arg.name: arg for arg in new.args}
    new_positional = [arg for arg in new.args if arg.positional]
    new_variadic = {
        arg.kind: arg
        for arg in new.args
        if arg.kind in (_ParameterKind.VAR_POSITIONAL, _ParameterKind.VAR_KEYWORD)
    }
    for index, old_arg in enumerate(old.args):
        counterpart = new_by_name.get(old_arg.name)
        if old_arg.kind == _ParameterKind.POSITIONAL_ONLY and index < len(new_positional):
            counterpart = new_positional[index]
        elif old_arg.kind in (_ParameterKind.VAR_POSITIONAL, _ParameterKind.VAR_KEYWORD):
            counterpart = new_variadic.get(old_arg.kind)
        if counterpart is None:
            continue
        if old_arg.default is not None and old_arg.default != counterpart.default:
            reasons.append(f"default changed for {old_arg.name}")
        if old_arg.annotation != counterpart.annotation:
            reasons.append(f"annotation changed for {old_arg.name}")
    return reasons
