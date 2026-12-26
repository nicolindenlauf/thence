"""How values are read into the formats of columns."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from thence.formats import WrongFormat, read
from thence.source import Value


def value(given: object, format_: str, empty_is_nothing: bool = False, **more: str) -> object:
    return read(given, Value.model_validate({"from": "x", "format": format_, **more}), empty_is_nothing)


@pytest.mark.parametrize(
    ("given", "format_", "more", "is_"),
    [
        (None, "text", {}, None),
        ("", "text", {}, ""),
        (["one"], "text", {}, "one"),
        ([], "text", {}, None),
        (2.0, "int", {}, 2),
        (2, "float", {}, 2.0),
        (float("inf"), "float", {}, float("inf")),
        ("1.5e3", "float", {}, 1500.0),
        ("-2", "int", {}, -2),
        ("true", "bool", {}, True),
        (0.1, "decimal", {}, Decimal("0.1")),
        ("0.1234567890123456789", "decimal", {}, Decimal("0.1234567890123456789")),
        ("24.12.2026", "date", {"pattern": "%d.%m.%Y"}, date(2026, 12, 24)),
        ("2026-12-24T18:00:00Z", "time", {}, datetime(2026, 12, 24, 18, tzinfo=UTC)),
        ("24.12.26 18:00", "time", {"pattern": "%d.%m.%y %H:%M", "zone": "Europe/Berlin"}, datetime(2026, 12, 24, 17, tzinfo=UTC)),
        ("2026-07-01T12:00", "time", {"zone": "Europe/Berlin"}, datetime(2026, 7, 1, 10, tzinfo=UTC)),
        (1766599200, "time in s", {}, datetime(2025, 12, 24, 18, tzinfo=UTC)),
        ("1766599200000", "time in ms", {}, datetime(2025, 12, 24, 18, tzinfo=UTC)),
        # A full hour of UTC, whatever the zone it is written in.
        ("2026-12-24T18:37:12.5+05:30", "time", {"cut_to": "hour"}, datetime(2026, 12, 24, 13, tzinfo=UTC)),
        ("2026-12-24T18:37:12.5Z", "time", {"cut_to": "minute"}, datetime(2026, 12, 24, 18, 37, tzinfo=UTC)),
        (1766599212.7, "time in s", {"cut_to": "second"}, datetime(2025, 12, 24, 18, 0, 12, tzinfo=UTC)),
        (["2026-12-24T18:37:12Z"], "list of time", {"cut_to": "hour"}, ["2026-12-24T18:00:00+00:00"]),
        (["2026-12-24T18:37:12+01:00"], "list of time", {}, ["2026-12-24T17:37:12+00:00"]),
        ("one", "list of text", {}, ["one"]),
        ([1, 2.0], "list of int", {}, [1, 2]),
        (["01.02.2026"], "list of date", {"pattern": "%d.%m.%Y"}, ["2026-02-01"]),
        ([], "map of float", {}, {}),
        ({"a": 1}, "map of float", {}, {"a": 1.0}),
        ({"a": [None, "b"]}, "json", {}, {"a": [None, "b"]}),
    ],
)
def test_a_value_is_read(given, format_, more, is_):
    assert value(given, format_, **more) == is_


@pytest.mark.parametrize(
    ("given", "format_", "is_"),
    [("", "float", None), ([""], "text", None), ("", "list of text", None), (["a", ""], "list of text", ["a"]), (0, "int", 0)],
)
def test_an_empty_text_can_mean_nothing(given, format_, is_):
    assert value(given, format_, empty_is_nothing=True) == is_


@pytest.mark.parametrize("format_", ["int", "float", "decimal", "bool", "date", "time", "time in s"])
def test_an_empty_text_is_no_number_where_nothing_has_its_own_way_to_be_said(format_):
    with pytest.raises(WrongFormat):
        value("", format_)


@pytest.mark.parametrize(
    ("given", "format_"),
    [
        (5, "text"),
        (["a", "b"], "text"),
        (True, "int"),
        (1.5, "int"),
        (2**63, "int"),
        (float("inf"), "int"),
        ("5.5", "int"),
        (float("nan"), "float"),
        (float("inf"), "decimal"),
        (1, "bool"),
        ("yes", "bool"),
        ("24.12.2026", "date"),
        ("2026-12-24T18:00", "time"),
        # In UTC, that is in the year 10000.
        ("9999-12-31T23:59:59-05:00", "time"),
        ("soon", "time in s"),
        (1e30, "time in ms"),
        (["a", 1], "list of text"),
        ({"a": "b"}, "list of int"),
        ([1], "map of int"),
        ({"a": float("inf")}, "json"),
    ],
)
def test_a_value_that_is_something_else_is_refused(given, format_):
    with pytest.raises(WrongFormat):
        value(given, format_)


@pytest.mark.parametrize("given", ["1,5", "1_000", " 1", "0x10", "inf", "nan", "1.", "one"])
def test_a_text_that_only_looks_like_a_number_is_none(given):
    with pytest.raises(WrongFormat):
        value(given, "float")
