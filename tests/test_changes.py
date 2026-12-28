"""Raised exceptions, re-exports, inheritance and compatible changes."""

import textwrap

import pytest

from tach_signatures.signatures import differences
from tach_signatures.surface import extract
from tach_signatures.tach import Interface, Selection


def surface(source, *expose, modules=None):
    selection = Selection(".", "api", (Interface(None, expose or (".*",)),), frozenset())
    files = {name: textwrap.dedent(code).encode() for name, code in (modules or {}).items()}

    def lookup(name):
        return (f"{name}.py", files[name]) if name in files else None

    return dict(extract(textwrap.dedent(source).encode(), "api.py", selection, lookup))


def function(body):
    code = "def f(x):\n" + textwrap.indent(textwrap.dedent(body), "    ")
    return surface(code, "f")["f"]


@pytest.mark.parametrize(
    "body",
    [
        "raise ValueError('no')",
        "raise ValueError",
        "if x:\n    raise ValueError()",
        "error = ValueError()\nraise error",
        "try:\n    pass\nexcept KeyError:\n    raise ValueError()",
        "try:\n    raise ValueError()\nexcept KeyError:\n    pass",
        "try:\n    raise ValueError()\nexcept ValueError:\n    raise",
        "try:\n    x()\nexcept ValueError as error:\n    raise error",
    ],
)
def test_a_new_exception_is_breaking(body):
    assert differences(function("pass"), function(body)) == ["now raises ValueError"]


@pytest.mark.parametrize(
    "body",
    [
        "def local():\n    raise ValueError()",
        "class Local:\n    def m(self):\n        raise ValueError()",
        "try:\n    raise ValueError()\nexcept ValueError:\n    pass",
        "try:\n    raise ValueError()\nexcept Exception:\n    pass",
        "try:\n    x()\nexcept OSError:\n    raise",
    ],
)
def test_exceptions_that_do_not_leave_the_function(body):
    assert not differences(function("pass"), function(body))


def test_import_spelling_of_an_exception_does_not_matter():
    old = surface("from errors import Bad\ndef f(): raise Bad()", "f")["f"]
    new = surface("import errors\ndef f(): raise errors.Bad()", "f")["f"]
    assert not differences(old, new)


def test_constructors_report_their_exceptions():
    old = """
    from dataclasses import dataclass
    @dataclass
    class C:
        a: int
    """
    new = old + "    def __post_init__(self):\n            raise ValueError()\n    "
    assert differences(surface(old, "C")["C.__init__"], surface(new, "C")["C.__init__"])


def test_reexports_are_checked_at_their_definition():
    modules = {
        "implementation": "class Player:\n    def play(self, speed: int) -> None: pass\n"
        "def start(a): pass\n"
    }
    found = surface(
        "from implementation import Player, start as begin",
        "Player",
        "begin",
        modules=modules,
    )
    assert {"Player", "Player.__init__", "Player.play", "begin"} == set(found)
    assert found["Player.play"].file == "implementation.py"


def test_inherited_members_and_constructor_from_another_module():
    modules = {
        "base": "class Base:\n    def __init__(self, a): pass\n    def run(self): pass\n"
        "    def _private(self): pass\n"
    }
    found = surface("from base import Base\nclass C(Base): pass", "C", modules=modules)
    assert set(found) == {"C", "C.__init__", "C.run"}


def test_attributes_enum_members_and_aliases():
    old = """
    from collections.abc import Callable
    from enum import Enum
    Hook = Callable[[int], None]
    class C(Enum):
        A = 1
    class D:
        name: str
    """
    new = old.replace("[int]", "[str]").replace("A = 1", "A = 2").replace("name: str", "name: int")
    before, after = surface(old), surface(new)
    for symbol in ("Hook", "C.A", "D.name"):
        assert differences(before[symbol], after[symbol]), symbol


def test_typed_dict_keys_are_constructor_arguments():
    old = "from typing import TypedDict\nclass C(TypedDict):\n    a: int\n"
    new = old + "    b: int\n"
    assert differences(surface(old)["C.__init__"], surface(new)["C.__init__"])


FACTORY = """
def _invalid(x){returns}:
    return ValueError(x)

def f(x):
    raise {raised}(x)
"""


def test_an_exception_helper_is_named_by_what_it_returns():
    def f(raised, returns):
        return surface(FACTORY.format(raised=raised, returns=returns), "f")["f"]

    direct = f("ValueError", "")
    assert not differences(direct, f("_invalid", " -> ValueError"))
    assert differences(direct, f("_invalid", " -> TypeError")) == ["now raises TypeError"]
    # Without a return type the helper's exception is unknown, so it is not guessed.
    assert not differences(direct, f("_invalid", ""))


def test_lowercase_standard_exceptions_still_count():
    assert differences(function("pass"), function("raise re.error('bad')")) == ["now raises error"]
