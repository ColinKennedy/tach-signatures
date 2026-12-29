"""Test which signature changes are breaking."""

import pytest

from tach_signatures.signatures import differences
from tach_signatures.surface import extract
from tach_signatures.tach import Interface, Selection


def body(source):
    """Extract the public signatures of a module."""
    selection = Selection(".", "api", (Interface(None, (".*",)),), frozenset())
    found = [signature for _, signature in extract(source, "api.py", selection)]

    return [item for item in found if item.kind != "class" and item.name != "__init__"]


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("f(a)", "f(a, b=None)"),
        ("f(a, /)", "f(renamed, /)"),
        ("f(a, /)", "f(a)"),
        ("f(a, /)", "f(renamed)"),
        ("f(*, a)", "f(a)"),
        ("f(*args, **kwargs)", "f(*rest, **options)"),
        ("f(a, *, b=1, c=2)", "f(a, *, c=2, b=1)"),
        ("f(a=1)", "f(a = (1))"),
    ],
)
def test_compatible_signatures(old, new):
    """Compatible edits produce no reasons."""
    assert not differences(
        body(f"def {old}: pass".encode())[0], body(f"def {new}: pass".encode())[0]
    )


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("f(a)", "f(a, /)"),
        ("f(a)", "f(a, b)"),
        ("f(a, /, b=0)", "f(a, b, /)"),
        ("f(a, b, /)", "f(b, a, /)"),
        ("f(a=1)", "f(a=2)"),
        ("f(a: int)", "f(a: str)"),
        ("f() -> int", "f() -> str"),
        ("f(*args)", "f(a=0, *args)"),
        ("f(**kwargs)", "f()"),
        ("f(a, /, **kwargs)", "f(a, **kwargs)"),
        ("f(a, **kwargs)", "f(renamed, **kwargs)"),
        ("f(**kwargs)", "f(*, new=None, **kwargs)"),
        ("f(*args, **kwargs)", "f(*, new, **kwargs)"),
    ],
)
def test_breaking_signatures(old, new):
    """Breaking edits produce a reason."""
    assert differences(body(f"def {old}: pass".encode())[0], body(f"def {new}: pass".encode())[0])


def test_execution_and_binding_changes():
    """Changing how a function is run or bound is breaking."""
    assert differences(body(b"async def f(): pass")[0], body(b"def f(): pass")[0])
    assert differences(body(b"def f(): yield 1")[0], body(b"def f(): pass")[0])
    old = body(b"class C:\n @staticmethod\n def f(x): pass")[0]
    new = body(b"class C:\n @classmethod\n def f(cls, x): pass")[0]
    assert differences(old, new)
    renamed = body(b"class C:\n @classmethod\n def f(receiver, x): pass")[0]
    assert not differences(new, renamed)


def test_nested_function_is_not_public_even_if_a_bare_pattern_matches():
    """Functions inside functions are never public."""
    result = body(b"if True:\n def f():\n  def local(a): pass\n")
    assert ["f"] == [signature.name for signature in result]
