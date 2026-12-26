"""What an app adds of its own, named in its files: ways to ask, to read an answer, and what a column can hold."""

import re
from importlib.metadata import version
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa

from conftest import number, source, text
from thence import Auth, Failed, Format, Reader

ITEM: dict[str, Any] = {"from": "$", "key": "id", "columns": {"id": number("id"), "name": text("name")}}


def test_an_app_can_ask_in_its_own_way(site, run, rows):
    """It is given the request as it would be sent, and what its file says; everything else goes as usual."""
    asked = []

    def shop(request: httpx2.Request, button: str, tries: int = 1) -> str:
        asked.append((str(request.url), request.headers["User-Agent"], button, tries))
        return f'[{{"id": {len(asked)}, "name": "{request.url.path[1:]}"}}]'

    file = source(
        {"item": ITEM},
        url="https://example.com/${asked.region}",
        query={"all": True},
        each={"region": ["eu", "us"]},
        by="shop",
        **{"with": {"button": "Prices of ${asked.region}"}},
    )
    assert run(file, adapters={"shop": shop}).failed == []
    user_agent = f"thence/{version('thence')}"
    assert asked == [
        ("https://example.com/eu?all=true", user_agent, "Prices of eu", 1),
        ("https://example.com/us?all=true", user_agent, "Prices of us", 1),
    ]
    assert rows("item", "id", "name") == [(1, "eu"), (2, "us")]
    assert site.asked == []


def test_an_address_can_be_one_that_only_an_adapter_knows(run, rows):
    file = source({"item": ITEM}, url="s3://bucket/items.json", by="s3")
    assert run(file, adapters={"s3": lambda request: f'{{"id": 1, "name": "{request.url}"}}'}).failed == []
    assert rows("item", "name") == [("s3://bucket/items.json",)]


def test_it_can_give_a_response_that_is_treated_as_any(run, rows, waited):
    """E.g. asked again later, where a server is asked too often, and followed to its next page."""
    responses = iter(
        [
            httpx2.Response(429, headers={"Retry-After": "7"}),
            httpx2.Response(200, json={"items": [{"id": 1}], "next": "/2"}),
            httpx2.Response(200, json={"items": [{"id": 2}]}),
        ]
    )
    asked = []
    file = source({"item": {**ITEM, "from": "items"}}, by="shop", pages={"url": "next"})
    assert run(file, adapters={"shop": lambda request: asked.append(str(request.url)) or next(responses)}).failed == []
    assert waited == [12]
    assert asked == ["https://example.com/it", "https://example.com/it", "https://example.com/2"]
    assert rows("item", "id") == [(1,), (2,)]


@pytest.mark.parametrize("nothing", [None, httpx2.Response(404)])
def test_it_can_have_nothing(run, rows, nothing):
    file = source({"item": ITEM}, url="https://example.com/${asked.n}", each={"n": [1, 2]}, by="shop", none_on=[404])
    report = run(file, adapters={"shop": lambda request: nothing if request.url.path == "/1" else b'{"id": 2}'})
    assert (report.failed, report.problems[0]) == ([], "the source has nothing of it: 1")
    assert rows("item", "id") == [(2,)]


class Browser:
    """One that is only of use while it is open."""

    def __init__(self) -> None:
        self.did = []

    def __enter__(self):
        self.did.append("open")
        return self

    def __exit__(self, *_: object) -> None:
        self.did.append("close")

    def __call__(self, request: httpx2.Request) -> str:
        self.did.append(request.url.path)
        if request.url.path == "/bad":
            raise Failed("the page has no prices")
        return '{"id": 1}'


def test_one_that_has_to_be_opened_is_open_for_a_run(load, database):
    browser = Browser()
    file = source({"item": ITEM}, url="https://example.com/${asked.page}", each={"page": ["good", "bad"]}, by="browser")
    sources = load(file, adapters={"browser": browser})
    assert browser.did == []
    assert [sources.run("it", database).failed for _ in range(2)] == [["the page has no prices: bad"]] * 2
    assert browser.did == ["open", "/good", "/bad", "close"] * 2


def test_what_it_fails_with_is_told_without_the_request(run, monkeypatch, caplog):
    """As its text may have a secret in it: only what is behind it is in the log."""
    monkeypatch.setenv("KEY", "s3cret")

    def shop(request: httpx2.Request) -> str:
        raise TimeoutError(f"nothing at {request.url}")

    file = source({"item": ITEM}, query={"key": "${env.KEY}"}, by="shop")
    assert run(file, adapters={"shop": shop}).failed == ["shop: TimeoutError"]
    [record] = [record for record in caplog.records if record.exc_info]
    assert "s3cret" not in record.getMessage()
    assert run(file, adapters={"shop": lambda request: 5}).failed == ["shop: it gave a int, which is no answer"]


def test_an_app_can_read_answers_in_its_own_way(site, run, rows):
    def fixed(content: bytes, widths: list[int]) -> list[dict]:
        lines = content.decode("ascii").splitlines()
        return [{"id": line[: widths[0]], "name": line[widths[0] :].strip()} for line in lines]

    site["https://example.com/it"] = b"01apple \n02pear  "
    file = source({"item": ITEM}, answer={"as": "fixed", "with": {"widths": [2]}})
    assert run(file, adapters={"fixed": Reader(fixed)}).failed == []
    assert rows("item", "id", "name") == [(1, "apple"), (2, "pear")]


def test_a_reader_can_be_given_a_text_and_give_elements(site, run, rows):
    from lxml import html

    site["https://example.com/it"] = "id: 1; name: Müller"
    lists = Reader(
        lambda text: html.fromstring(f"<ul><li><b>{'</b><b>'.join(part.partition(': ')[2] for part in text.split(';'))}</b></li></ul>"),
        text=True,
        language="xpath of html",
        empty_is_nothing=True,
    )
    file = source({"item": {"from": "//li", "key": "id", "columns": {"id": number("b[1]"), "name": text("b[2]")}}}, answer="lists")
    assert run(file, adapters={"lists": lists}).failed == []
    assert rows("item", "id", "name") == [(1, "Müller")]


@pytest.mark.parametrize(
    ("error", "told", "logged"),
    [(ValueError("no sheet Prices"), "no sheet Prices", False), (RuntimeError(), "RuntimeError", True)],
)
def test_what_a_reader_finds_wrong_is_told(site, run, caplog, error, told, logged):
    def read(content: bytes) -> object:
        raise error

    site["https://example.com/it"] = b"PK"
    assert run(source({"item": ITEM}, answer="excel"), adapters={"excel": Reader(read)}).failed == [f"its answer is no excel ({told}): PK…"]
    # What it doesn't raise on purpose is a mistake, whose place its author looks for.
    assert any(record.exc_info for record in caplog.records) == logged


def _colour(value: Any, short: bool = False) -> str:
    if re.fullmatch(r"#(\w\w){3}", value) is None:
        raise ValueError("it isn't written as #ff8800")
    return value[1::2] if short else value.lower()


COLOUR = {"colour": Format(sa.String(7), _colour)}


def test_an_app_can_have_its_own_formats(site, run, rows, database):
    """Also in a key, in lists and in records."""
    columns = {
        "colour": {"from": "colour", "format": "colour"},
        "short": {"from": "colour", "format": "colour", "with": {"short": True}},
        "others": {"from": "others", "format": "list of colour"},
        "paint": {"from": "$", "format": "record", "columns": {"it": {"from": "colour", "format": "colour"}}},
    }
    site["https://example.com/it"] = [{"colour": "#FF8800", "others": ["#00FF00"]}, {"colour": "red"}, {"colour": 5}]
    report = run(source({"item": {"from": "$", "key": "colour", "columns": columns}}), adapters=COLOUR)
    assert rows("item", "colour", "short", "others", "paint") == [("#ff8800", "F80", ["#00ff00"], {"it": "#ff8800"})]
    assert "item.colour is no colour (it isn't written as #ff8800): 'red' (it)" in report.problems
    assert any(problem.startswith("item.colour is no colour (expected string") for problem in report.problems)
    assert sa.inspect(database).get_columns("item")[0]["type"].length == 7


@pytest.mark.parametrize(
    ("changes", "told"),
    [
        ({"request": {"by": "store"}}, "0.json: request.by: 'store' is none of shop"),
        ({"request": {"by": "shop"}}, "0.json: request.with: missing a required argument: 'button'"),
        (
            {"request": {"by": "shop", "with": {"button": "a", "key": 1}}},
            "0.json: request.with: got an unexpected keyword argument 'key'",
        ),
        ({"request": {"with": {"button": "a"}}}, "0.json: request.with: only an adapter is given something: button"),
        ({"answer": "excel"}, "0.json: answer: 'excel' is none of json, ndjson, csv, xml, html, lua, text, fixed"),
        ({"answer": "fixed"}, "0.json: answer: with: missing a required argument: 'widths'"),
        ({"answer": {"as": "json", "with": {"widths": 1}}}, "0.json: answer: with: only an adapter is given something: widths"),
        (
            {"format": {"format": "colour", "with": {"long": True}}},
            "0.json: tables.item.columns.name.with: got an unexpected keyword argument 'long'",
        ),
        (
            {"format": {"format": "text", "with": {"long": True}}},
            "0.json: tables.item.columns.name.with: only an adapter is given something",
        ),
        ({"format": {"format": "sound"}}, "0.json: tables.item.columns.name.format: 'sound' is none of text, "),
    ],
)
def test_a_mistake_about_an_adapter_is_told_with_its_place(load, changes: dict[str, Any], told):
    adapters = {"shop": lambda request, button: "", "fixed": Reader(lambda content, widths: []), **COLOUR}
    columns = {**ITEM["columns"], "name": {"from": "name", "format": "text", **changes.get("format", {})}}
    request: dict[str, Any] = changes.get("request", {})
    file = source({"item": {**ITEM, "columns": columns}}, changes.get("answer", "json"), **request)
    with pytest.raises(ValueError, match=f"^{re.escape(told)}"):
        load(file, adapters=adapters)


def test_a_name_that_is_built_in_is_taken(load):
    with pytest.raises(ValueError, match="adapters: json is built in"):
        load(source({"item": ITEM}), adapters={"json": Reader(lambda content: [])})
    with pytest.raises(ValueError, match="adapters: login is built in"):
        load(source({"item": ITEM}), adapters={"login": Auth(httpx2.Auth)})
    with pytest.raises(TypeError, match="adapters: shop is no Auth, no Reader, no Format, and nothing that can be called"):
        load(source({"item": ITEM}), adapters={"shop": "shop.py"})


def test_without_adapters_none_can_be_named(load):
    with pytest.raises(ValueError, match="request.by: 'shop' is none of the adapters, as there are none"):
        load(source({"item": ITEM}, by="shop"))
