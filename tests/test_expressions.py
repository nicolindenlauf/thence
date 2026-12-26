"""How expressions are evaluated."""

from collections.abc import Callable
from threading import Event, Thread

import pytest

from thence.expressions import expression


class Read(dict):
    """A record that does something once a field of it is read."""

    def __init__(self, does: Callable[[], object], **fields: object) -> None:
        super().__init__(fields)
        self._does = does

    def get(self, name, default=None):
        self._does()
        return super().get(name, default)


def test_what_several_threads_evaluate_at_once_stays_as_it_was():
    """One begins while another is at the same expression, and ends after it. All runs have the same ones, for as long as an app runs,
    so whatever is left behind in one adds up."""
    shared = vars(found := expression("name", "jsonata"))["_expression"]
    before = dict(vars(shared))
    first_reads, second_reads, first_is_over = Event(), Event(), Event()
    values = []

    def first() -> None:
        values.append(found.value(Read(lambda: (first_reads.set(), second_reads.wait(5)), name="first"), {}))
        first_is_over.set()

    Thread(target=first).start()
    assert first_reads.wait(5)
    values.append(found.value(Read(lambda: (second_reads.set(), first_is_over.wait(5)), name="second"), {}))
    assert values == ["first", "second"]
    assert vars(shared) == before


@pytest.mark.parametrize(
    ("text", "names"),
    [
        ("price.amount", {"price", "amount"}),
        ("`Its price` ? a : b", {"Its price", "a", "b"}),
        ("$sum(items[type = 'dried fruit'].price)", {"items", "type", "price"}),
        ("{ 'size': $match(size, /(\\d+) kg/).groups[0] }", {"size", "groups"}),
        ("($double := function($n){ $n * 2 }; $map(prices, $double))", {"prices"}),
        ("$asked.id & ' of the shop'", {"id"}),
        ("'a fixed text'", set()),
    ],
)
def test_the_fields_that_an_expression_reads_are_known(text, names):
    """Not the words in its texts, nor what it calls something itself."""
    assert expression(text, "jsonata").names == names
