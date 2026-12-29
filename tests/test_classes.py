"""Listing a class covers its public members and constructor."""

import textwrap

import pytest

from tach_signatures.signatures import differences
from tach_signatures.surface import extract
from tach_signatures.tach import Interface, Selection

CLASS = """
class C:
    def __init__(self, a): pass
    def __call__(self): pass
    def __repr__(self): pass
    def method(self): pass
    @staticmethod
    def static(): pass
    @classmethod
    def build(cls): pass
    @property
    def value(self): pass
    def _hidden(self): pass
    class Nested:
        def method(self): pass
        def _hidden(self): pass
    class _Secret:
        def method(self): pass

class Other:
    def method(self): pass
"""


PUBLIC = {
    "C",
    "C.Nested",
    "C.__init__",
    "C.__call__",
    "C.method",
    "C.static",
    "C.build",
    "C.value",
    "C.Nested.__init__",
    "C.Nested.method",
}


# ``C.*`` also matches a private nested class, which is not a method.
STARRED_PRIVATE_CLASS = {"C._Secret", "C._Secret.__init__", "C._Secret.method"}


DATACLASS = """
from dataclasses import KW_ONLY, InitVar, dataclass, field
from typing import ClassVar

@dataclass(frozen=True)
class C:
    a: int
    b: int = 0
"""


def surface(source, *expose):
    """Extract the public signatures of a module."""
    selection = Selection(".", "api", (Interface(None, expose or ("C",)),), frozenset())
    code = textwrap.dedent(source).encode()

    return dict(extract(code, "api.py", selection))


def constructor_reasons(old, new):
    """List why changing one constructor to another breaks callers."""
    return differences(surface(old)["C.__init__"], surface(new)["C.__init__"])


def test_listed_class_covers_public_members():
    """Listing a class exposes its public members."""
    assert set(surface(CLASS)) == PUBLIC


@pytest.mark.parametrize(
    ("entry", "symbol"),
    [("C._hidden", "C._hidden"), ("C.__repr__", "C.__repr__"), ("_hidden", "C._hidden")],
)
def test_private_member_needs_its_own_entry(entry, symbol):
    """A private member is public only when listed."""
    assert symbol in surface(CLASS, "C", entry)


@pytest.mark.parametrize(
    ("entries", "expected"),
    [
        (("C.method",), {"C.method"}),
        (("C._hidden",), {"C._hidden"}),
        (("C.method", "C.build"), {"C.method", "C.build"}),
        (("C.__init__",), {"C.__init__"}),
        (("C.stat*",), {"C.static"}),
        (("C.*",), PUBLIC - {"C"} | STARRED_PRIVATE_CLASS),
    ],
)
def test_listing_a_method_replaces_the_class_entry(entries, expected):
    """With or without ``C``, only the listed methods are public."""
    assert set(surface(CLASS, *entries)) == expected
    assert set(surface(CLASS, "C", *entries)) == expected


@pytest.mark.parametrize(
    "entry", ["C.Nested", "C.missing", "C._*missing", "*.method", "Other.method"]
)
def test_entries_that_do_not_name_a_method_keep_the_class_covered(entry):
    """Only a method listed under the class name narrows it."""
    assert set(surface(CLASS, "C", entry)) >= PUBLIC


def test_broad_patterns_are_not_narrowed():
    """``.*`` still exposes everything when a private method is added."""
    assert set(surface(CLASS, ".*", "C._hidden")) >= PUBLIC | {"C._hidden"}


def test_inherited_and_generated_methods_narrow_the_class():
    """Methods that the class does not write itself count too."""
    inherited = "class Base:\n    def send(self): pass\nclass C(Base):\n    def read(self): pass\n"
    assert {"C.send"} == set(surface(inherited, "C", "C.send"))
    assert {"C.__init__"} == set(surface(DATACLASS, "C", "C.__init__"))


def test_member_entry_alone_does_not_cover_the_class():
    """Listing one member does not expose the others."""
    assert {"C.method"} == set(surface(CLASS, "C.method"))
    assert {"C.__init__"} == set(surface(CLASS, "C.__init__"))


@pytest.mark.parametrize(
    "addition",
    [
        "    c: int = 1\n",
        "    c: ClassVar[int]\n",
        "    c: int = field(init=False)\n",
        "    _: KW_ONLY\n    c: int = 1\n",
        "    def method(self): pass\n",
    ],
)
def test_compatible_dataclass_changes(addition):
    """Compatible field changes pass."""
    assert not constructor_reasons(DATACLASS, DATACLASS + addition)


@pytest.mark.parametrize(
    ("old", "new"),
    [
        ("b: int = 0", "b: int"),
        ("b: int = 0", "b: int = 2"),
        ("b: int = 0", "b: int = field(default_factory=int)"),
        ("a: int", "a: str"),
        ("a: int", "renamed: int"),
        ("a: int", "a: InitVar[int]"),
        ("    a: int\n", ""),
        ("frozen=True", "kw_only=True"),
        ("a: int", "a: int = field(kw_only=True)"),
    ],
)
def test_breaking_dataclass_changes(old, new):
    """Breaking field changes are reported."""
    assert constructor_reasons(DATACLASS, DATACLASS.replace(old, new))


def test_dataclass_constructor_includes_fields_of_a_base_in_the_module():
    """Base class fields come first in the constructor."""
    old = """
    import dataclasses

    @dataclasses.dataclass
    class Base:
        a: int

    @dataclasses.dataclass
    class C(Base):
        b: int
    """
    assert constructor_reasons(old, old.replace("a: int", "a: str"))


def test_named_tuple_and_inherited_constructors():
    """Generated and inherited constructors are described."""
    named = """
    from typing import NamedTuple

    class C(NamedTuple):
        a: int
    """
    assert constructor_reasons(named, named + "    b: int\n")
    inherited = """
    class Base:
        def __init__(self, a): pass

    class C(Base):
        pass
    """
    assert constructor_reasons(inherited, inherited.replace("self, a", "self, a, b"))


def _assert_init_changes(empty, optional, required):
    assert not constructor_reasons(empty, optional)
    assert constructor_reasons(empty, required)
    assert constructor_reasons(required, empty)


def test_adding_or_removing_an_init():
    """Writing or deleting ``__init__`` is compared by its arguments."""
    empty = "class C:\n    pass\n"
    optional = "class C:\n    def __init__(self, a=1): pass\n"
    required = "class C:\n    def __init__(self, a): pass\n"
    _assert_init_changes(empty, optional, required)


@pytest.mark.parametrize(
    "source",
    [
        "from enum import Enum\nclass C(Enum):\n    A = 1\n",
        "from typing import Protocol\nclass C(Protocol):\n    pass\n",
        "from elsewhere import Base\nclass C(Base):\n    pass\n",
        "from attrs import define\n@define\nclass C:\n    a: int\n",
    ],
)
def test_unknown_constructors_are_not_guessed(source):
    """A constructor that cannot be read is left out."""
    assert "C.__init__" not in surface(source)
