# Listing methods of a class

Listing a class by name covers all of its public members. Listing any of its
methods narrows that: only the listed members are public, private ones
included.

| `expose` | Public |
| --- | --- |
| `Foo` | Every public member |
| `Foo.bar` | `bar` |
| `Foo`, `Foo.bar` | `bar`, with a warning that `Foo` is ignored |
| `Foo`, `Foo._bar` | `_bar`, with a warning |
| `Foo`, `Foo.*` | Public members matched by `*`, with a warning |

The warning goes to stderr in both output formats and does not change the exit
status. It is reported for the new snapshot only, since that is the config a
change can still fix.

## Decisions

- The ignored entry has no effect at all. The class line (its bases), and any
  constructor, attribute or nested class without its own entry, are not
  checked.
- An entry narrows a class only when it matches one of its methods, inherited
  ones and generated constructors included. An entry for an attribute, a nested
  class or a misspelled name leaves the class fully covered.
- The member entry must spell out the class name. `*.close` and
  `*Plugin.handle_*` add methods without narrowing anything.
- A broader pattern that also matches the class, such as `.*`, keeps every
  public member. Adding `Foo._bar` next to it only adds `_bar`.
- `Foo.*` no longer covers the class line through its reading as a regex.
- Nested classes covered through an outer class stay covered.

Narrowing an existing config removes names from the checked surface. When the
old snapshot's config did not narrow the class and the new one does, the
dropped members are reported as removed.
