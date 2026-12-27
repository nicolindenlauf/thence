"""Expressions: how a file says where in an answer something is. JSONata (jsonata.org) for data, XPath 1.0 for HTML and XML,
where it has the regular expressions of EXSLT besides (`re:test`, `re:match`, `re:replace`).

Both can read what is known besides the record they are about, as `$asked.slug` or `$position`."""

import math
import re
from collections.abc import Callable, Iterator, Mapping
from copy import copy
from functools import cache
from typing import Literal, Protocol, cast

import jsonata
from jsonata.parser import Parser
from lxml import etree

Language = Literal["jsonata", "xpath of html", "xpath of xml"]

# What expressions can know besides their record (see thence.source: Table, Pages).
KNOWN = ("asked", "run", "answer", "parent", "position", "page", "links", "headers")

# What is raised about an expression that is none, or about a value that one can't do anything with.
REFUSED = (jsonata.JException, etree.XPathError, ValueError, TypeError, AttributeError, LookupError, ArithmeticError)

_NAMESPACES = {"re": "http://exslt.org/regular-expressions"}
_NOWHERE = etree.Element("nowhere")


class Expression(Protocol):
    # The names it reads of a record, as far as it says them.
    names: frozenset[str]

    def records(self, at: object, known: Mapping[str, object]) -> list | None:
        """What it finds, one by one: None where there is nothing, as opposed to a list without anything in it."""
        ...

    def value(self, at: object, known: Mapping[str, object]) -> object:
        """What it finds, as a value: None where there is nothing, and a list where there may be several."""
        ...


class _Itself:
    """A value that a file has itself, instead of an expression."""

    names = frozenset()

    def __init__(self, value: object) -> None:
        self._value = value

    def records(self, at: object, known: Mapping[str, object]) -> list:
        return [self._value]

    def value(self, at: object, known: Mapping[str, object]) -> object:
        return self._value


class _Jsonata:
    def __init__(self, text: str) -> None:
        try:
            self._expression = jsonata.Jsonata(text)
        except REFUSED as error:
            raise ValueError(f"{text!r} is no JSONata ({error})") from None
        parts = list(_parts(self._expression.ast))
        variables = {part.value for part in parts if part.type == "variable"}
        self._known = [name for name in KNOWN if name in variables]
        self.names = frozenset(str(part.value) for part in parts if part.type == "name")

    def records(self, at: object, known: Mapping[str, object]) -> list | None:
        found = self.value(at, known)
        return found if found is None or isinstance(found, list) else [found]

    def value(self, at: object, known: Mapping[str, object]) -> object:
        # The library keeps where it is, and when it began (as `$now()` says), in the expression that is its thread's current one.
        # So each evaluation has one of its own for that: other threads may be at the same.
        its = jsonata.Jsonata.CURRENT.jsonata = copy(self._expression)
        return its.evaluate(at, {name: known.get(name) for name in self._known})


def _parts(tree: object) -> Iterator[Parser.Symbol]:
    """All that an expression is made of, as the library has read it."""
    if isinstance(tree, Parser.Symbol):
        yield tree
        tree = list(vars(tree).values())
    if isinstance(tree, list):
        for part in tree:
            yield from _parts(part)


class _XPath:
    names = frozenset()

    def __init__(self, text: str, namespaces: Mapping[str, str], text_of: Callable[[str], str]) -> None:
        try:
            self._expression = etree.XPath(text, namespaces={**_NAMESPACES, **namespaces}, smart_strings=False)
        except etree.XPathError as error:
            raise ValueError(f"{text!r} is no XPath ({error})") from None
        self._text = text
        self._text_of = text_of
        self._known = [name for name in re.findall(r"\$([A-Za-z_][\w.-]*)", text) if name.partition(".")[0] in KNOWN]

    def _found(self, at: object, known: Mapping[str, object]) -> object:
        # Several pages: what is in each.
        if isinstance(at, list):
            found = [self._found(page, known) for page in at]
            return [each for page in found for each in (page if isinstance(page, list) else [page])]
        # What only reads what is known needs no element, but XPath does.
        if at is None:
            at = _NOWHERE
        # A record that is a text (e.g. an attribute) has nothing inside.
        if not isinstance(at, etree._Element):
            if self._text != ".":
                raise ValueError(f"{self._text!r} looks for something inside a text")
            return at
        return self._expression(at, **{name: cast(str, _within(known, name)) for name in self._known})

    def records(self, at: object, known: Mapping[str, object]) -> list:
        found = self._found(at, known)
        return found if isinstance(found, list) else [found]

    def value(self, at: object, known: Mapping[str, object]) -> object:
        found = self._found(at, known)
        if isinstance(found, list):
            return [self._text_of("".join(each.itertext()) if isinstance(each, etree._Element) else each) for each in found]
        if isinstance(found, str):
            return self._text_of(found)
        # What XPath makes of a text that is no number.
        return None if isinstance(found, float) and math.isnan(found) else found


def _within(known: Mapping[str, object], name: str) -> object:
    """What "asked.slug" is."""
    value: object = known
    for step in name.split("."):
        value = value.get(step) if isinstance(value, Mapping) else None
    # XPath knows no none: nothing is an empty text.
    if value is None:
        return ""
    # Its numbers are floats: one that has more digits than those can hold is a text.
    return str(value) if isinstance(value, int) and abs(value) > 2**53 else value


def expression(given: object, language: Language, namespaces: tuple[tuple[str, str], ...] = ()) -> Expression:
    """The expression a text is in a language, or, of anything else, the value itself. ValueError where it isn't one."""
    return _expression(given, language, namespaces) if isinstance(given, str) else _Itself(given)


@cache
def _expression(text: str, language: Language, namespaces: tuple[tuple[str, str], ...]) -> Expression:
    if language == "jsonata":
        return _Jsonata(text)
    # A page shows its text with single spaces, whatever its source has.
    return _XPath(text, dict(namespaces), (lambda text: " ".join(text.split())) if language == "xpath of html" else str.strip)


# An expression in a request's text.
_PLACE = re.compile(r"\$\{([^}]*)\}")


def check_template(given: object) -> None:
    """ValueError where a `${…}` in something of a request (see `fill`) is no expression."""
    if isinstance(given, str):
        for inside in _PLACE.findall(given):
            expression(inside, "jsonata")
    elif isinstance(given, Mapping | list):
        for each in given.values() if isinstance(given, Mapping) else given:
            check_template(each)


def fill(given: object, known: Mapping[str, object], escape: Callable[[str], str] = str) -> object:
    """Something of a request (a text, or a list or a record of them), each `${…}` in it filled in: a JSONata expression of what
    is known then. A text that is only one of them becomes its value, whatever it is; `escape` is for a value that becomes a part
    of a text. ValueError where one finds nothing."""
    if isinstance(given, Mapping):
        return {name: fill(each, known, escape) for name, each in given.items()}
    if isinstance(given, list):
        return [fill(each, known, escape) for each in given]
    if not isinstance(given, str):
        return given
    if (only := _PLACE.fullmatch(given)) is not None:
        return _filled(only[1], known)
    return _PLACE.sub(lambda place: escape(str(_filled(place[1], known))), given)


def _filled(inside: str, known: Mapping[str, object]) -> object:
    found = expression(inside, "jsonata").value(known, {})
    if found is None:
        raise ValueError(f"there is no {inside}")
    return found
