"""What is written: new, changed and vanished rows, and tables of every shape, made here or elsewhere."""

from datetime import UTC, date, datetime, timedelta
from decimal import Decimal
from typing import Any

import pytest
import sqlalchemy as sa
from sqlalchemy import event

from conftest import item, number, source, text

IT = "https://example.com/it"
AUTO = {"format": "auto"}


def counts(report, table: str) -> tuple[int, int, int, int]:
    """How many rows, new, changed and gone."""
    count = report.tables[table]
    return count.rows, count.new, count.changed, count.gone


def execute(database: sa.Engine, *statements: str) -> None:
    with database.begin() as connection:
        for statement in statements:
            connection.exec_driver_sql(statement)


FRUIT: dict[str, Any] = {
    "from": "$",
    "key": "id",
    "columns": {"id": number("id"), "name": text("name"), "gone": {"from": False, "format": "bool"}},
}


def test_only_what_is_new_or_changed_is_written(site, run, rows):
    file = source({"fruit": {**FRUIT, "vanished": {"gone": True}}})
    site[IT] = [{"id": 1, "name": "Apple"}, {"id": 2, "name": "Pear"}, {"id": 3}]
    assert counts(run(file), "fruit") == (3, 3, 0, 0)
    assert counts(run(file), "fruit") == (3, 0, 0, 0)

    site[IT] = [{"id": 1, "name": "Apple"}, {"id": 3, "name": "Mango"}, {"id": 4, "name": "Fig"}]
    assert counts(run(file), "fruit") == (3, 1, 1, 1)
    assert rows("fruit", "id", "name", "gone") == [(1, "Apple", False), (2, "Pear", True), (3, "Mango", False), (4, "Fig", False)]

    # One that is still gone doesn't go again, and one that is back is there.
    assert counts(run(file), "fruit") == (3, 0, 0, 0)
    site[IT] = [{"id": 2, "name": "Pear"}]
    assert counts(run(file), "fruit") == (1, 0, 1, 3)


def test_a_row_can_hold_when_it_was_asked_for(site, run, rows, monkeypatch):
    """Not when the run began, which may be hours ago."""
    clock = [datetime(2026, 12, 24, 9, 59, tzinfo=UTC)]
    monkeypatch.setattr("jsonata.timebox.time.time", lambda: clock[0].timestamp())

    def answer(request):
        clock[0] += timedelta(hours=1)
        return {"id": int(request.url.path[-1])}

    site |= {f"https://example.com/{n}": answer for n in (1, 2, 3)}
    columns = {"id": number("id"), "at": {"from": "$now()", "format": "time", "cut_to": "hour"}}
    file = source({"fruit": {"from": "$", "key": "id", "columns": columns}}, url="https://example.com/${asked.n}", each={"n": [1, 2, 3]})
    # With another source, whose expressions are the last ones read.
    run(file, {**item("of.the.other"), "id": "other"})
    assert [at.replace(tzinfo=at.tzinfo or UTC).astimezone(UTC).hour for (at,) in rows("fruit", "at")] == [10, 11, 12]


@pytest.mark.parametrize(
    ("vanished", "left"),
    [
        ("keep", [(1, None), (2, None)]),
        ("delete", [(1, None)]),
        ({"gone_on": "$run.date"}, [(1, None), (2, datetime.now(UTC).date())]),
    ],
)
def test_what_happens_to_rows_that_vanish_is_said(site, run, rows, vanished, left):
    columns = {"id": number("id"), "gone_on": {"from": None, "format": "date"}}
    file = source({"fruit": {"from": "$", "key": "id", "columns": columns, "vanished": vanished}})
    site[IT] = [{"id": 1}, {"id": 2}]
    run(file)
    site[IT] = [{"id": 1}]
    assert run(file).failed == []
    assert rows("fruit", "id", "gone_on") == left


def test_nothing_is_missing_where_something_failed(site, run, rows):
    file = source({"fruit": {**FRUIT, "vanished": "delete"}}, url=f"{IT}/${{asked.n}}", each={"n": [1, 2]})
    site |= {f"{IT}/1": [{"id": 1}], f"{IT}/2": [{"id": 2}]}
    run(file)
    site |= {f"{IT}/1": [{"id": 3}], f"{IT}/2": 500}
    assert counts(run(file), "fruit") == (1, 1, 0, 0)
    assert rows("fruit", "id") == [(1,), (2,), (3,)]


@pytest.mark.parametrize("within", [{}, {"within": "town"}])
def test_a_record_that_is_left_out_has_not_vanished(site, run, rows, within):
    columns = {"id": number("id"), "name": {**text("name"), "required": True}, "town": text("$asked.town")}
    file = source({"fruit": {"from": "$", "key": "id", "columns": columns, "vanished": "delete", **within}}, each={"town": ["Bonn"]})
    site[IT] = [{"id": 1, "name": "Apple"}, {"id": 2, "name": "Pear"}, {"id": 3, "name": "Fig"}]
    run(file)
    site[IT] = [{"id": 1, "name": "Apple"}, {"id": 2}]
    report = run(file)
    assert (report.problems, counts(report, "fruit")) == (["fruit: left out, without name: 2"], (1, 0, 0, 1))
    assert rows("fruit", "id", "name") == [(1, "Apple"), (2, "Pear")]


@pytest.mark.parametrize("within", [{}, {"within": "town"}])
@pytest.mark.parametrize("vanished", ["delete", {"gone": True}])
@pytest.mark.parametrize(
    "unread",
    [
        # As its source has changed what its ids are, or what they are called, or for only one.
        [{"id": "p-1"}, {"id": "p-2"}],
        [{"number": 1}, {"number": 2}],
        [{"id": 1}, {"id": "p-2"}],
    ],
)
def test_nothing_vanishes_where_a_key_cannot_be_read(site, run, rows, within, vanished, unread):
    columns = {**FRUIT["columns"], "town": text("$asked.town")}
    file = source({"fruit": {**FRUIT, "columns": columns, "vanished": vanished, **within}}, each={"town": ["Bonn"]})
    site[IT] = [{"id": 1}, {"id": 2}]
    run(file)
    site[IT] = unread
    report = run(file)
    about = "Bonn" if within else "it"
    assert f"fruit: no row is taken as vanished, as a record's key can't be read: {about}" in report.problems
    assert (report.failed, counts(report, "fruit")[3], rows("fruit", "id", "gone")) == ([], 0, [(1, False), (2, False)])


def test_a_key_that_is_wrong_is_not_one_without_a_value(site, run, rows):
    """Though it could be: it would be another row."""
    size = {**number("size"), "required": False}
    file = source({"fruit": {"from": "$", "key": ["name", "size"], "columns": {"name": text("name"), "size": size}, "vanished": "delete"}})
    site[IT] = [{"name": "Apple", "size": 1}, {"name": "Pear"}]
    assert (run(file).problems, rows("fruit", "name")) == ([], [("Apple",), ("Pear",)])
    site[IT] = [{"name": "Apple", "size": "big"}, {"name": "Pear"}]
    report = run(file)
    assert "fruit: left out, without size: Apple, None" in report.problems
    assert counts(report, "fruit") == (1, 0, 0, 0)
    assert dict(rows("fruit", "name", "size")) == {"Apple": 1, "Pear": None}


PARTS: dict[str, Any] = {
    "from": "parts",
    "parent": {"fruit": "id"},
    "key": ["fruit", "name"],
    "columns": {"name": text("$")},
    "vanished": "delete",
}


@pytest.mark.parametrize(
    ("now", "more", "told", "left"),
    [
        # As its source has another name for them, or as there are none: only who writes the file knows.
        ({}, {}, ["part: none of 2 records has parts, so no row is taken as vanished"], [(1, "peel"), (2, "core")]),
        ({}, {"can_be_empty": True}, [], []),
        ({"parts": []}, {}, [], []),
        ({}, {"vanished": "keep"}, ["part: none of 2 records has parts"], [(1, "peel"), (2, "core")]),
    ],
)
def test_records_inside_of_others_do_not_vanish_where_none_has_any(site, run, rows, now, more, told, left):
    file = source({"fruit": {**FRUIT, "columns": {"id": number("id")}, "tables": {"part": {**PARTS, **more}}}})
    site[IT] = [{"id": 1, "parts": ["peel"]}, {"id": 2, "parts": ["core"]}]
    assert run(file).problems == []
    site[IT] = [{"id": 1, **now}, {"id": 2, **now}]
    report = run(file)
    assert (report.failed, report.problems, rows("part", "fruit", "name")) == ([], told, left)


@pytest.mark.parametrize(
    ("last", "left"),
    [({"id": 3, "parts": ["stem"]}, [(3, "stem")]), ({"id": 3}, []), (500, [(3, "peel"), (3, "stem")])],
)
def test_records_inside_of_others_vanish_once_one_has_any(site, run, rows, last, left):
    """However late, as a source may leave out what a record has none of, and whatever else failed."""
    table = {**FRUIT, "columns": {"id": number("id")}, "tables": {"part": PARTS}}
    file = source({"fruit": table}, url=f"{IT}/${{asked.n}}", each={"n": [1, 2, 3]})
    site |= {f"{IT}/{n}": {"id": n, "parts": ["peel", "stem"]} for n in (1, 2, 3)}
    run(file)
    site |= {f"{IT}/1": {"id": 1}, f"{IT}/2": {"id": 2, "parts": ["stem"]}, f"{IT}/3": last}
    report = run(file)
    assert (len(report.failed), report.problems) == (last == 500, [])
    assert rows("part", "fruit", "name") == [(2, "stem"), *left]
    assert counts(report, "part")[3] == 6 - 1 - len(left)


def test_a_page_cannot_say_that_there_are_none_inside_of_others(site, run, rows):
    parts = {**PARTS, "from": "li", "columns": {"name": text(".")}}
    file = source({"fruit": {"from": "//ul", "key": "id", "columns": {"id": number("@id")}, "tables": {"part": parts}}}, "html")
    site[IT] = "<ul id=1><li>peel</li></ul>"
    run(file)
    site[IT] = "<ul id=1></ul>"
    assert run(file).problems == ["part: none of 1 records has li, so no row is taken as vanished"]
    assert rows("part", "fruit", "name") == [(1, "peel")]


def test_an_answer_without_records_fails_unless_it_may_have_none(site, run, rows):
    file = source({"fruit": {**FRUIT, "vanished": "delete"}})
    site[IT] = [{"id": 1}]
    run(file)
    site[IT] = []
    assert run(file).failed == ["nothing for fruit at $: []"]
    assert rows("fruit", "id") == [(1,)]
    file["tables"]["fruit"]["can_be_empty"] = True
    assert (run(file).failed, rows("fruit", "id")) == ([], [])


def test_what_is_not_as_the_file_says_is_left_empty_and_told(site, run, rows):
    site[IT] = [
        {"id": 1, "name": 5, "color": "red"},
        {"id": 2, "color": "green"},
        {"name": "Nameless"},
        {"id": 2, "name": "Twice"},
        {"id": "x3"},
    ]
    report = run(source({"fruit": FRUIT}))
    assert report.failed == []
    assert report.problems == [
        "fruit.id is no int: 'x3' (it)",
        "fruit.name is no text: 5 (1)",
        "fruit: left out, without id: None, None",
        "fruit: there more than once, the first is kept: 2",
    ]
    assert report.unused == ["fruit: color"]
    assert rows("fruit", "id", "name") == [(1, None), (2, None)]


def test_a_column_that_no_record_has_is_told(site, run):
    site[IT] = [{"id": 1, "nmae": "Apple"}, {"id": 2, "nmae": "Pear"}]
    report = run(source({"fruit": FRUIT}))
    assert (report.problems, report.unused) == (["fruit.name: none of 2 records has name"], ["fruit: nmae"])


def test_a_field_is_unused_whatever_a_text_says(site, run):
    site[IT] = [{"id": 1, "color": "red", "size": 2}]
    columns = {"id": number("id"), "note": text("'of no color'"), "large": {"from": "size > 1", "format": "bool"}}
    assert run(source({"fruit": {"from": "$", "key": "id", "columns": columns}})).unused == ["fruit: color"]


def test_columns_can_be_required_or_not(site, run, rows):
    columns = {
        "id": {**number("id"), "required": False},
        "name": {**text("name"), "required": True},
        "size": text("size"),
    }
    site[IT] = [{"name": "Apple"}, {"id": 1}, {"id": 1, "name": "Pear"}]
    file = source({"fruit": {"from": "$", "key": ["id", "size"], "columns": columns}})
    file["tables"]["fruit"]["columns"]["size"]["required"] = False
    assert run(file).problems == ["fruit: left out, without name: 1, None", "fruit.size: none of 3 records has size"]
    # A key without some of its values is still one.
    assert counts(run(file), "fruit") == (2, 0, 0, 0)
    assert sorted(rows("fruit", "name")) == [("Apple",), ("Pear",)]


def test_a_column_can_keep_its_first_value(site, run, rows):
    columns = {"id": number("id"), "price": number("price"), "first_price": {**number("price"), "once": True}}
    file = source({"fruit": {"from": "$", "key": "id", "columns": columns}})
    for price in (5, 7):
        site[IT] = {"id": 1, "price": price}
        run(file)
    assert rows("fruit", "price", "first_price") == [(7, 5)]


def test_without_a_key_every_record_is_a_new_row(site, run, rows):
    site[IT] = [{"level": 3}, {"level": 3}]
    file = source({"reading": {"from": "$", "columns": {"level": number("level")}}})
    assert counts(run(file), "reading") == (2, 2, 0, 0)
    assert counts(run(file), "reading") == (2, 2, 0, 0)
    assert rows("reading", "level") == [(3,)] * 4


def test_records_inside_of_others_are_rows_of_their_own(site, run, rows):
    lines = {
        "from": "lines",
        "parent": {"order_id": "id"},
        "key": ["order_id", "position"],
        "columns": {"position": number("$position"), "item": text("item"), "customer": text("$parent.customer")},
        "vanished": "delete",
    }
    order = {"from": "orders", "key": "number", "columns": {"id": AUTO, "number": text("no")}, "tables": {"order_line": lines}}
    site[IT] = {
        "orders": [
            {"no": "A", "customer": "Ada", "lines": [{"item": "x"}, {"item": "y"}]},
            {"no": "B"},
            {"no": "C", "lines": [{"item": "z"}]},
        ]
    }
    file = source({"shop_order": order})
    report = run(file)
    assert (counts(report, "shop_order"), counts(report, "order_line")) == ((3, 3, 0, 0), (3, 3, 0, 0))
    ids = dict(rows("shop_order", "number", "id"))
    assert rows("order_line", "order_id", "position", "item", "customer") == [
        (ids["A"], 1, "x", "Ada"), (ids["A"], 2, "y", "Ada"), (ids["C"], 1, "z", None),
    ]  # fmt: skip

    # Only the orders there are, are looked at: C's line stays with it.
    site[IT] = {"orders": [{"no": "A", "customer": "Ada", "lines": [{"item": "y"}]}, {"no": "B"}]}
    report = run(file)
    assert (counts(report, "shop_order"), counts(report, "order_line")) == ((2, 0, 0, 0), (1, 0, 1, 1))
    assert rows("order_line", "order_id", "item") == [(ids["A"], "y"), (ids["C"], "z")]


def test_rows_go_with_the_one_they_are_inside_of(site, run, rows):
    part = {"from": "parts", "parent": {"fruit": "id"}, "key": ["fruit", "name"], "columns": {"name": text("name")}}
    file = source({"fruit": {**FRUIT, "vanished": "delete", "tables": {"part": part}}})
    site[IT] = [{"id": 1, "parts": [{"name": "peel"}]}, {"id": 2, "parts": [{"name": "core"}]}]
    run(file)
    site[IT] = [{"id": 2, "parts": [{"name": "core"}]}]
    assert counts(run(file), "fruit") == (1, 0, 0, 1)
    assert rows("part", "fruit", "name") == [(2, "core")]


@pytest.mark.parametrize("within", [{}, {"within": "town"}])
def test_rows_go_after_those_linked_to_them(site, run, rows, within):
    town = {"from": "$asked.town", "format": "text"}
    shop = {"from": "shops", "key": "name", "columns": {"name": text("name"), "town": town}, "vanished": "delete", **within}
    sale = {"from": "sales", "key": "id", "columns": {"id": number("id"), "town": town, "shop": {"from": "shop", "link": "shop.name"}}}
    file = source({"shop": shop, "sale": {**sale, "vanished": "delete", **within}}, each={"town": ["Bonn"]})
    site[IT] = {"shops": [{"name": "A"}, {"name": "B"}], "sales": [{"id": 1, "shop": "A"}, {"id": 2, "shop": "B"}]}
    assert run(file).failed == []
    site[IT] = {"shops": [{"name": "B"}], "sales": [{"id": 2, "shop": "B"}]}
    report = run(file)
    assert (report.failed, counts(report, "shop"), counts(report, "sale")) == ([], (1, 0, 0, 1), (1, 0, 0, 1))
    assert (rows("shop", "name"), rows("sale", "id", "shop")) == ([("B",)], [(2, "B")])


@pytest.mark.parametrize("within", [{}, {"within": "town"}])
def test_a_row_that_others_still_need_is_told(site, run, rows, database, within):
    shop = {"from": "$", "key": "name", "columns": {"name": text("name"), "town": text("$asked.town")}, "vanished": "delete", **within}
    file = source({"shop": shop}, each={"town": ["Bonn"]})
    site[IT] = [{"name": "A"}, {"name": "B"}]
    run(file)
    execute(database, "create table visit (shop varchar(9) references shop (name))", "insert into visit values ('A')")
    site[IT] = [{"name": "B"}]
    [failure] = run(file).failed
    assert "foreign key" in failure.lower()
    assert rows("shop", "name") == [("A",), ("B",)]


def test_a_record_that_others_have_in_common_is_a_row_of_its_own(site, run, rows):
    customer = {
        "from": "customer",
        "table": "customer",
        "key": "email",
        "columns": {"id": AUTO, "email": text("email"), "name": text("name")},
    }
    columns = {"id": number("id"), "customer_id": customer}
    ada, bob = {"email": "ada@x.org", "name": "Ada"}, {"email": "bob@x.org", "name": "Bob"}
    site[IT] = [{"id": 1, "customer": ada}, {"id": 2, "customer": bob}, {"id": 3, "customer": ada}, {"id": 4}]
    file = source({"purchase": {"from": "$", "key": "id", "columns": columns}})
    report = run(file)
    assert (counts(report, "customer"), report.problems) == ((2, 2, 0, 0), [])
    ids = dict(rows("customer", "email", "id"))
    assert rows("purchase", "id", "customer_id")[:3] == [(1, ids["ada@x.org"]), (2, ids["bob@x.org"]), (3, ids["ada@x.org"])]
    assert dict(rows("purchase", "id", "customer_id"))[4] is None

    site[IT] = [{"id": 1, "customer": {**ada, "name": "Ada L."}}]
    assert counts(run(file), "customer") == (1, 0, 1, 0)


def test_a_record_that_others_have_in_common_has_to_be_the_same(site, run, rows):
    makers = [("A", "de"), ("A", "fr"), ("B", "")]
    site[IT] = [{"id": id_, "maker": {"name": name, "country": country}} for id_, (name, country) in enumerate(makers, 1)]
    maker = {"from": "maker", "table": "maker", "key": "name", "columns": {"name": text("name"), "country": text("country")}}
    report = run(source({"fruit": {"from": "$", "key": "id", "columns": {"id": number("id"), "maker": maker}}}))
    assert (report.failed, report.problems) == ([], ["maker: there with different values, the first are kept: A"])
    assert rows("maker", "name", "country") == [("A", "de"), ("B", "")]
    assert rows("fruit", "id", "maker") == [(1, "A"), (2, "A"), (3, "B")]


def test_each_version_of_a_record_is_kept_once(site, run, rows):
    """An offer's price on each day, and what it was at that price: a row for every one it ever had."""
    version = {
        "from": "$",
        "table": "offer",
        "key": ["offer", "price", "size"],
        "columns": {"id": AUTO, "offer": text("id"), "price": number("price"), "size": {**text("size"), "required": False}},
    }
    day = {
        "from": "$",
        "key": "day",
        "columns": {
            "day": number("day"),
            "offers": {
                "from": "[offers]",
                "format": "list of records",
                "key": "offer",
                "columns": {"offer": version, "seen": text("seen")},
            },
        },
    }
    file = source({"day": day})
    days = [
        [{"id": "a", "price": 5, "seen": "9:00"}, {"id": "b", "price": 3, "size": "L", "seen": "8:00"}],
        [
            {"id": "a", "price": 6, "seen": "9:30"},
            {"id": "b", "price": 3, "size": "L", "seen": "9:00"},
            {"id": "a", "price": 6, "seen": "9:31"},
        ],
        [{"id": "a", "price": 5, "seen": "9:45"}],
        [],
    ]
    for number_, offers in enumerate(days, start=1):
        site[IT] = {"day": number_, "offers": offers}
        assert run(file).problems == []
    ids = {(offer, price): id_ for offer, price, id_ in rows("offer", "offer", "price", "id")}
    assert set(ids) == {("a", 5), ("a", 6), ("b", 3)}
    assert dict(rows("day", "day", "offers")) == {
        1: [{"offer": ids["a", 5], "seen": "9:00"}, {"offer": ids["b", 3], "seen": "8:00"}],
        2: [{"offer": ids["a", 6], "seen": "9:30"}, {"offer": ids["b", 3], "seen": "9:00"}],
        3: [{"offer": ids["a", 5], "seen": "9:45"}],
        4: [],
    }


def test_many_can_belong_to_many(site, run, rows):
    tag = {"from": "$", "table": "tag", "key": "name", "columns": {"id": AUTO, "name": text("$")}}
    tags = {"from": "tags", "parent": {"item": "id"}, "key": ["item", "tag"], "columns": {"tag": tag}, "vanished": "delete"}
    file = source({"item": {"from": "$", "key": "id", "columns": {"id": number("id")}, "tables": {"item_tag": tags}}})
    site[IT] = [{"id": 1, "tags": ["red", "round"]}, {"id": 2, "tags": ["red"]}, {"id": 3, "tags": []}]
    assert run(file).problems == []
    ids = dict(rows("tag", "name", "id"))
    assert rows("item_tag", "item", "tag") == sorted([(1, ids["red"]), (1, ids["round"]), (2, ids["red"])])
    site[IT] = [{"id": 1, "tags": ["round"]}, {"id": 2, "tags": ["red"]}, {"id": 3}]
    assert counts(run(file), "item_tag") == (2, 0, 0, 1)


def test_a_link_finds_a_row_by_one_of_its_columns(site, load, database, rows):
    countries = {
        **source({"country": {"from": "$", "key": "code", "columns": {"id": AUTO, "code": text("code")}}}, url="https://example.com/c"),
        "id": "countries",
    }
    city = {"name": text("name"), "country_id": {"from": "in", "link": "country.code"}}
    cities = {**source({"city": {"from": "$", "key": "name", "columns": city}}, url="https://example.com/i"), "id": "cities"}
    sources = load(countries, cities)
    assert sources.needs("cities") == {"countries"}
    site["https://example.com/c"] = [{"code": "de"}, {"code": "fr"}]
    site["https://example.com/i"] = [
        {"name": "Bonn", "in": "de"},
        {"name": "Paris", "in": "fr"},
        {"name": "Oz", "in": "oz"},
        {"name": "Lost"},
    ]
    sources.run("countries", database)
    report = sources.run("cities", database)
    assert (report.failed, report.problems) == ([], ["city.country_id is no country.code: 'oz' (Oz)"])
    ids = dict(rows("country", "code", "id"))
    assert dict(rows("city", "name", "country_id")) == {"Bonn": ids["de"], "Lost": None, "Oz": None, "Paris": ids["fr"]}


def test_a_link_can_be_to_nothing(site, load, database):
    """Which is told only where its file doesn't say so."""
    shops = {
        **source({"shop": {"from": "$", "key": "name", "columns": {"name": text("name")}}}, url="https://example.com/shops"),
        "id": "s",
    }
    link = {"from": "shop", "link": "shop.name"}
    site.update({"https://example.com/shops": [{"name": "a"}], "https://example.com/it": [{"n": 1, "shop": "a"}, {"n": 2, "shop": "b"}]})
    for can_be_empty in (False, True):
        columns = {"n": number("n"), "shop": {**link, "can_be_empty": can_be_empty}}
        sources = load(source({"item": {"from": "$", "key": "n", "columns": columns}}), shops)
        sources.run("s", database)
        assert sources.run("it", database).problems == ([] if can_be_empty else ["item.shop is no shop.name: 'b' (2)"])


def test_a_link_to_several_rows_is_none(site, run, rows, database):
    execute(database, "create table shop (id integer primary key, name text)", "insert into shop values (1, 'A'), (2, 'B'), (3, 'B')")
    site[IT] = [{"id": 1, "shop": "A"}, {"id": 2, "shop": "B"}, {"id": 3, "shop": "C"}]
    sale = {"from": "$", "key": "id", "columns": {"id": number("id"), "shop": {"from": "shop", "link": "shop.name"}}}
    report = run(source({"sale": sale}))
    assert (report.failed, report.problems) == ([], ["sale.shop is several shop.name: 'B' (2)", "sale.shop is no shop.name: 'C' (3)"])
    assert sorted(rows("sale", "id", "shop")) == [(1, 1), (2, None), (3, None)]


def test_a_key_has_to_tell_the_rows_apart_that_are_there(site, run, rows):
    fruit = {"from": "$", "key": ["id", "name"], "columns": {"id": number("id"), "name": text("name"), "color": text("color")}}
    site[IT] = [{"id": 1, "name": "Apple", "color": "red"}, {"id": 1, "name": "Pear", "color": "green"}]
    run(source({"fruit": fruit}))
    site[IT] = [{"id": 1, "name": "Apple", "color": "yellow"}]
    assert run(source({"fruit": {**fruit, "key": "id"}})).failed == ["fruit has several rows with the same id, its key: 1"]
    assert rows("fruit", "name", "color") == [("Apple", "red"), ("Pear", "green")]


@pytest.mark.parametrize("numbered", [False, True])
def test_a_row_can_be_linked_to_another_of_its_table(site, run, rows, numbered):
    columns = {"code": text("code"), "above": {"from": "in", "link": "category.code"}}
    file = source({"category": {"from": "$", "key": "code", "columns": {**({"id": AUTO} if numbered else {}), **columns}}})
    site[IT] = [{"code": "apples", "in": "fruit"}, {"code": "fruit", "in": "food"}, {"code": "food"}]
    assert (run(file).problems, counts(run(file), "category")) == ([], (3, 0, 0, 0))
    ids = dict(rows("category", "code", "id" if numbered else "code"))
    assert dict(rows("category", "code", "above")) == {"apples": ids["fruit"], "fruit": ids["food"], "food": None}
    site[IT][0]["in"] = "food"
    assert counts(run(file), "category") == (3, 0, 1, 0)


def test_records_can_stay_in_a_column(site, run, rows):
    size = {"from": "size", "format": "record", "columns": {"w": number("width"), "h": number("height")}}
    prices = {
        "from": "prices",
        "format": "list of records",
        "columns": {"on": {"from": "day", "format": "date"}, "price": {**number("price"), "required": True}},
    }
    file = source({"item": {"from": "$", "key": "id", "columns": {"id": number("id"), "size": size, "prices": prices}}})
    site[IT] = [
        {"id": 1, "size": {"width": 2, "height": 3, "depth": 4}, "prices": [{"day": "2026-01-02", "price": 5}, {"day": "2026-01-03"}]},
        {"id": 2, "prices": []},
        {"id": 3, "size": [{"width": 1}, {"width": 2}], "prices": {"day": "x", "price": 1}},
    ]
    report = run(file)
    assert report.problems == [
        "item.size is several records: 3",
        "item.prices.on is no date: 'x' (3)",
        "item.prices: left out, without price: 1",
    ]
    assert dict(rows("item", "id", "size")) == {1: {"w": 2, "h": 3}, 2: None, 3: None}
    assert dict(rows("item", "id", "prices")) == {1: [{"on": "2026-01-02", "price": 5}], 2: [], 3: [{"on": None, "price": 1}]}
    assert counts(run(file), "item") == (3, 0, 0, 0)


def test_one_answer_can_fill_several_tables(site, run, rows):
    tables = {
        "team": {"from": "teams", "key": "id", "columns": {"id": number("id")}},
        "game": {
            "from": "games",
            "key": ["home", "away"],
            "columns": {side: {"from": side, "link": "team.id"} for side in ("home", "away")},
        },
    }
    site[IT] = {"games": [{"home": 1, "away": 2}, {"home": 2, "away": 1}], "teams": [{"id": 1}, {"id": 2}]}
    assert run(source(tables)).problems == []
    assert rows("game", "home", "away") == [(1, 2), (2, 1)]


def test_two_places_of_a_file_can_fill_a_table(site, run, rows):
    """E.g. what is only named with each record, and described on its own."""
    named = {"from": "shop", "table": "shop", "key": "id", "columns": {"id": number("$")}}
    sale = {"from": "sales", "key": "id", "columns": {"id": number("id"), "shop": named}}
    shop = {"from": "shops", "key": "id", "columns": {"id": number("id"), "name": text("name")}, "vanished": "delete"}
    file = source({"sale": sale, "shop": shop})
    site[IT] = {"sales": [{"id": 1, "shop": 7}, {"id": 2, "shop": 7}, {"id": 3, "shop": 9}], "shops": [{"id": 7, "name": "North"}]}
    report = run(file)
    assert (report.failed, report.problems, report.tables["shop"].rows) == ([], [], 2)
    assert (rows("sale", "id", "shop"), rows("shop", "id", "name")[0]) == ([(1, 7), (2, 7), (3, 9)], (7, "North"))
    assert (counts(run(file), "sale"), counts(run(file), "shop")) == ((3, 0, 0, 0), (2, 0, 0, 0))


def test_a_decimal_is_the_same_however_it_is_written(site, run, rows):
    price = {"from": "$", "format": "decimal"}
    file = source({"price": {"from": "$", "key": "of", "columns": {"of": price}}})
    for written, new in [("1.50", 1), ("1.5", 0), ("150e-2", 0), (1.5, 0), ("1.500000000000000000000000000000001", 1)]:
        site[IT] = [written]
        assert counts(run(file), "price")[1:3] == (new, 0), written


@pytest.mark.parametrize("answer", ["json", "ndjson"])
def test_a_decimal_keeps_the_digits_of_a_number(site, run, rows, answer):
    """Though Python's own numbers wouldn't, nor would an expression that calculates with it."""
    site[IT] = '{"id": 1, "price": 12345678901234567.89, "of": {"price": [0.10]}, "large": 1.5}'
    columns = {
        "price": {"from": "price", "format": "decimal"},
        "cheap": {"from": "of.price[$ < 1.5 and $ != $$.large]", "format": "decimal"},
        "twice": {"from": "large * 2", "format": "decimal"},
        "float": {"from": "price", "format": "float"},
        "all": {"from": "$", "format": "json"},
    }
    file = source({"it": {"from": "$", "key": "id", "columns": {"id": number("id"), **columns}}}, answer)
    assert (run(file).problems, counts(run(file), "it")) == ([], (1, 0, 0, 0))
    [(*prices, float_, all_)] = rows("it", *columns)
    assert [Decimal(price) for price in prices] == [Decimal("12345678901234567.89"), Decimal("0.1"), Decimal(3)]
    assert (float_, all_["of"]) == (12345678901234567.89, {"price": [0.1]})


def test_a_large_number_that_was_asked_for_stays_as_it_is_on_a_page(site, run, rows):
    """As ids are often larger than the numbers of XPath can hold."""
    large = 1234567890123456789
    site[f"{IT}/{large}"] = f"<ul><li id={large}>a</li><li id={large - 1}>b</li></ul>"
    columns = {"id": number("$asked.id"), "name": text(".")}
    file = source(
        {"it": {"from": "//li[@id = $asked.id]", "key": "id", "columns": columns}}, "html", url=f"{IT}/${{asked.id}}", each={"id": [large]}
    )
    assert (run(file).problems, rows("it", "id", "name")) == ([], [(large, "a")])


def test_a_time_that_a_clock_shows_twice_is_the_same_each_run(site, run, rows):
    """As at the end of summer time: the first of the two."""
    file = source(
        {
            "reading": {
                "from": "$",
                "key": ["meter", "at"],
                "columns": {
                    "meter": number("meter"),
                    "at": {"from": "at", "format": "time", "zone": "Europe/Berlin"},
                    "level": number("level"),
                },
            }
        }
    )
    site[IT] = [{"meter": 1, "at": "2025-10-26T02:30:00", "level": 5}]
    assert counts(run(file), "reading") == (1, 1, 0, 0)
    assert counts(run(file), "reading") == (1, 0, 0, 0)
    assert [str(at)[:16] for (at,) in rows("reading", "at")] == ["2025-10-26 00:30"]


def test_decimals_keep_their_digits_in_json(site, run, rows):
    site[IT] = [{"id": 1, "all": ["0.12345678901234567890", 1.5], "by": {"a": "1e3"}}]
    prices = {"all": {"from": "all", "format": "list of decimal"}, "by": {"from": "by", "format": "map of decimal"}}
    file = source({"it": {"from": "$", "key": "id", "columns": {"id": number("id"), **prices}}})
    assert (run(file).problems, counts(run(file), "it")) == ([], (1, 0, 0, 0))
    assert rows("it", "all", "by") == [(["0.1234567890123456789", "1.5"], {"a": "1000"})]


def test_two_sources_can_fill_a_table(site, load, database, rows):
    """Each its own rows, told apart by a column that says whose they are."""

    def seller(name: str) -> dict:
        columns = {"seller": text(f"'{name}'"), "id": number("id")}
        table = {"from": "$", "key": ["seller", "id"], "within": "seller", "columns": columns, "vanished": "delete", "can_be_empty": True}
        return {**source({"offer": table}, url=f"https://example.com/{name}"), "id": name}

    sources = load(seller("one"), seller("two"))
    site |= {"https://example.com/one": [{"id": 1}, {"id": 2}], "https://example.com/two": [{"id": 1}]}
    for id_ in sources:
        assert sources.run(id_, database).failed == []
    site["https://example.com/one"] = []
    assert counts(sources.run("one", database), "offer") == (0, 0, 0, 2)
    assert rows("offer", "seller", "id") == [("two", 1)]


def test_a_row_can_have_columns_of_two_sources(site, load, database, rows):
    """Each says of its own what becomes of them where it no longer has the row."""
    names = {
        "from": "$",
        "key": "id",
        "columns": {"id": number("id"), "name": text("name"), "gone": {"from": False, "format": "bool"}},
        "vanished": {"gone": True},
    }
    sets = {"from": "$", "key": "id", "columns": {"id": number("id"), "set": text("set")}, "vanished": {"set": None}}
    sources = load(source({"item": names}), {**source({"item": sets}, url="https://example.com/sets"), "id": "sets"})

    def run(names: dict[int, str], sets: dict[int, str]) -> list[tuple]:
        site["https://example.com/it"] = [{"id": id_, "name": name} for id_, name in names.items()]
        site["https://example.com/sets"] = [{"id": id_, "set": set_} for id_, set_ in sets.items()]
        assert [sources.run(id_, database).failed for id_ in ("it", "sets")] == [[], []]
        return rows("item", "id", "name", "gone", "set")

    assert run({1: "blade", 2: "hilt"}, {1: "sword", 2: "sword"}) == [(1, "blade", False, "sword"), (2, "hilt", False, "sword")]
    assert run({2: "hilt"}, {1: "sword"}) == [(1, "blade", True, "sword"), (2, "hilt", False, None)]


def test_what_was_asked_for_can_say_which_rows_are_looked_at(site, run, rows):
    """So that one that failed leaves its rows, and the others' are up to date."""
    offers = {
        "from": "$",
        "key": "id",
        "within": "shop",
        "columns": {"id": number("id"), "shop": text("$asked.shop")},
        "vanished": "delete",
    }
    file = source({"offer": offers}, url="https://example.com/${asked.shop}", each={"shop": ["a", "b", "c"]}, none_on=[404])
    site |= {"https://example.com/a": [{"id": 1}, {"id": 2}], "https://example.com/b": [{"id": 3}], "https://example.com/c": [{"id": 4}]}
    run(file)
    site |= {"https://example.com/a": [{"id": 2}], "https://example.com/b": 500, "https://example.com/c": 404}
    assert counts(run(file), "offer")[3] == 2
    assert rows("offer", "id", "shop") == [(2, "a"), (3, "b")]


def test_an_answer_is_written_as_a_whole_or_not_at_all(site, run, rows, database):
    execute(database, "create table fruit (id integer primary key, name varchar(100) not null)")
    tables = {
        "basket": {"from": "$", "key": "id", "columns": {"id": number("id")}},
        "fruit": {"from": "fruits", "key": "id", "existing": True, "columns": {"id": number("id"), "name": text("name")}},
    }
    file = source(tables, url=f"{IT}/${{asked.n}}", each={"n": [1, 2]})
    site |= {
        f"{IT}/1": {"id": 1, "fruits": [{"id": 1, "name": "Apple"}, {"id": 2}]},
        f"{IT}/2": {"id": 2, "fruits": [{"id": 3, "name": "Fig"}]},
    }
    report = run(file)
    assert (len(report.failed), counts(report, "basket"), counts(report, "fruit")) == (1, (1, 1, 0, 0), (1, 1, 0, 0))
    assert (rows("basket", "id"), rows("fruit", "id", "name")) == ([(2,)], [(3, "Fig")])


def test_a_table_can_be_in_a_schema(site, run, rows, schema):
    part = {
        "from": "parts",
        "parent": {"fruit": "id"},
        "key": ["fruit", "name"],
        "columns": {"name": text("name"), "of": {"from": "$parent.name", "link": f"{schema}.fruit.name"}},
        "vanished": "delete",
    }
    fruit = {**FRUIT, "indexes": [["name"]], "tables": {f"{schema}.part": part}}
    site[IT] = [{"id": 1, "name": "Apple", "parts": [{"name": "peel"}, {"name": "core"}]}]
    report = run(source({f"{schema}.fruit": fruit}))
    assert (report.failed, report.problems) == ([], [])
    assert rows(f"{schema}.part", "fruit", "name", "of") == [(1, "core", 1), (1, "peel", 1)]

    # It gets another column, and loses a row.
    site[IT] = [{"id": 1, "name": "Apple", "color": "red", "parts": [{"name": "peel"}]}]
    report = run(source({f"{schema}.fruit": {**fruit, "columns": {**FRUIT["columns"], "color": text("color")}}}))
    assert (counts(report, f"{schema}.fruit"), counts(report, f"{schema}.part")) == ((1, 0, 1, 0), (1, 0, 0, 1))
    assert rows(f"{schema}.fruit", "id", "color") == [(1, "red")]


def test_a_table_made_elsewhere_is_written_as_it_is(site, run, rows, database):
    numbered = "serial" if database.dialect.name == "postgresql" else "integer"
    execute(
        database,
        f"create table shop_item (id {numbered} primary key, slug varchar(50) not null unique,"
        " price numeric(10, 2), seen timestamp, note text)",
        "insert into shop_item (slug, price, note) values ('fig', 1.5, 'mine')",
    )
    columns = {"slug": text("slug"), "price": {"from": "price", "format": "decimal"}, "seen": {"from": "seen", "format": "time"}}
    parts = {
        "from": "parts",
        "parent": {"item": "slug"},
        "key": ["item", "name"],
        "columns": {"name": text("$"), "of": {"from": "$parent.slug", "link": "shop_item.slug"}},
    }
    file = source({"shop_item": {"from": "$", "key": "slug", "existing": True, "columns": columns, "tables": {"part": parts}}})
    seen = "2026-12-25T10:00:00+02:00"
    site[IT] = [{"slug": "apple", "price": 2.25, "seen": seen, "parts": ["core"]}, {"slug": "fig", "price": 1.75, "seen": seen}]
    report = run(file)
    assert (report.failed, report.problems, counts(report, "shop_item")) == ([], [], (2, 1, 1, 0))
    assert [(slug, Decimal(str(price)), note) for slug, price, note in rows("shop_item", "slug", "price", "note")] == [
        ("apple", Decimal("2.25"), None), ("fig", Decimal("1.75"), "mine"),
    ]  # fmt: skip
    # Times without a zone are those of UTC, whatever zone the database is in.
    assert {str(moment)[:16] for (moment,) in rows("shop_item", "seen")} == {"2026-12-25 08:00"}
    # A link holds its primary key, whatever it was found by.
    assert rows("part", "item", "of") == [("apple", dict(rows("shop_item", "slug", "id"))["apple"])]
    assert counts(run(file), "shop_item") == (2, 0, 0, 0)


@pytest.mark.parametrize(
    ("columns", "told"),
    [
        ("id integer primary key", "fruit has no column name"),
        ("id integer primary key, name date", "fruit.name is DATE in the database, which its file has another format for"),
        (None, "there is no table fruit"),
    ],
)
def test_a_table_made_elsewhere_has_to_be_as_the_file_says(site, run, database, columns, told):
    if columns is not None:
        execute(database, f"create table fruit ({columns})")
    site[IT] = [{"id": 1}]
    table = {"from": "$", "key": "id", "existing": True, "columns": {"id": number("id"), "name": text("name")}}
    [failure] = run(source({"fruit": table})).failed
    assert told in failure


def test_a_table_gets_the_columns_a_file_gets(site, run, rows, database):
    site[IT] = [{"id": 1, "name": "Apple", "color": "red", "price": 5}]
    file = source({"fruit": {**FRUIT}})
    run(file)
    file["tables"]["fruit"] = {
        **FRUIT,
        "columns": {**FRUIT["columns"], "color": text("color"), "price": number("price")},
        "indexes": [["color", "price"]],
    }
    assert counts(run(file), "fruit") == (1, 0, 1, 0)
    assert rows("fruit", "id", "name", "color", "price") == [(1, "Apple", "red", 5)]
    assert ["color", "price"] in [index["column_names"] for index in sa.inspect(database).get_indexes("fruit")]
    # But not one that would tell its rows apart.
    file["tables"]["fruit"]["key"] = ["id", "size"]
    file["tables"]["fruit"]["columns"]["size"] = text("size")
    [failure] = run(file).failed
    assert "fruit has no column size, which tells its rows apart: only a new table can get it" in failure


def test_tables_can_be_made_before_anything_is_fetched(site, load, database, rows):
    price = {"fruit": {"from": "$asked.id", "link": "fruit.id"}, "price": number("price")}
    prices = {**source({"price": {"from": "$", "key": "fruit", "columns": price}}, each="select id from fruit"), "id": "prices"}
    sources = load(prices, source({"fruit": FRUIT}))
    sources.prepare(database)
    assert (rows("fruit", "id", "name", "gone"), rows("price", "fruit", "price"), site.asked) == ([], [], [])
    # What is there stays, and gets what a file has since.
    site[IT] = [{"id": 1, "name": "Apple"}]
    sources.run("it", database)
    load(prices, source({"fruit": {**FRUIT, "columns": {**FRUIT["columns"], "color": text("color")}}})).prepare(database)
    assert rows("fruit", "id", "name", "color") == [(1, "Apple", None)]


def test_a_database_that_was_gone_for_a_while_fails_only_what_came_then(site, run, rows, database):
    if database.dialect.name != "postgresql":
        pytest.skip("a file is never gone")

    processes: list[int] = []
    event.listen(database, "connect", lambda connection, _: processes.append(connection.info.backend_pid))

    def answer(request) -> dict:
        if request.url.path == "/2":
            execute(database, f"select pg_terminate_backend({processes[0]})")
        return {"id": int(request.url.path[1:]), "name": "Fig"}

    site |= {f"https://example.com/{n}": answer for n in (1, 2, 3)}
    report = run(source({"fruit": FRUIT}, url="https://example.com/${asked.n}", each={"n": [1, 2, 3]}))
    [failure] = report.failed
    assert failure.endswith(": 2")
    assert (rows("fruit", "id"), counts(report, "fruit")) == ([(1,), (3,)], (2, 2, 0, 0))


def test_every_format_comes_back_as_it_was_written(site, run, rows):
    given = {
        "text": ("Größe", "Größe"),
        "int": (2**62, 2**62),
        "float": (0.1, 0.1),
        "decimal": (12.34, Decimal("12.34")),
        "bool": (True, True),
        "date": ("2026-12-25", date(2026, 12, 25)),
        "time": ("2026-12-25T10:00:00.5+01:00", datetime(2026, 12, 25, 9, 0, 0, 500000, UTC)),
        "time in s": (0, datetime(1970, 1, 1, tzinfo=UTC)),
        "time in ms": ("1500", datetime(1970, 1, 1, 0, 0, 1, 500000, UTC)),
        "list of date": (["2026-12-25"], ["2026-12-25"]),
        "map of float": ({"a": 1}, {"a": 1.0}),
        "json": ({"a": [1, None, {"b": "c"}]}, {"a": [1, None, {"b": "c"}]}),
    }
    columns = {format_.replace(" ", "_"): {"from": f"`{format_}`", "format": format_} for format_ in given}
    site[IT] = {"id": 1, **{format_: value for format_, (value, _) in given.items()}}
    file = source({"every": {"from": "$", "key": "id", "columns": {"id": number("id"), **columns}}})
    assert (run(file).problems, counts(run(file), "every")) == ([], (1, 0, 0, 0))
    [written] = rows("every", *columns)
    plain = [str(value).replace("+00:00", "") if isinstance(value, datetime | Decimal) else value for value in written]
    assert plain == [str(value).replace("+00:00", "") if isinstance(value, datetime | Decimal) else value for _, value in given.values()]


def test_a_database_with_lists_of_its_own_gets_them(site, run, rows, database):
    if database.dialect.name != "postgresql":
        pytest.skip("only PostgreSQL has them")
    execute(database, "create table item (id integer primary key, tags text[], levels integer[])")
    columns = {
        "id": number("id"),
        "tags": {"from": "tags", "format": "list of text"},
        "levels": {"from": "levels", "format": "list of int"},
    }
    file = source({"item": {"from": "$", "key": "id", "existing": True, "columns": columns}})
    site[IT] = [{"id": 1, "tags": ["a", "b"], "levels": [1, 2]}]
    assert (run(file).failed, counts(run(file), "item")) == ([], (1, 0, 0, 0))
    assert rows("item", "tags", "levels") == [(["a", "b"], [1, 2])]
