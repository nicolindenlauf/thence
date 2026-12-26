"""What a file is told that isn't as it should be, and what follows from the files together."""

import copy
import json
import logging
import os
import re
import subprocess
import sys
from pathlib import Path
from typing import Any

import httpx2
import pytest
import sqlalchemy as sa

from conftest import number, source, text
from thence import Auth, Format, Held, Reader, Sources
from thence.__main__ import main
from thence.adapters import BUILT_IN
from thence.source import described

FILE: dict[str, Any] = {
    "id": "it",
    "request": {"url": "https://example.com/it"},
    "answer": "json",
    "tables": {
        "item": {
            "from": "$",
            "key": "id",
            "columns": {"id": number("id"), "name": text("name"), "tags": {"from": "tags", "format": "list of text"}},
        }
    },
}


def changed(**changes: object) -> dict:
    """The file with something else at some places (`item__key`: of its table; None: without it)."""
    file = copy.deepcopy(FILE)
    for place, value in changes.items():
        *steps, last = place.split("__")
        at: Any = file
        for step in steps:
            at = at["tables"]["item"] if step == "item" else at[step]
        at.pop(last, None)
        if value is not None:
            at[last] = value
    return file


@pytest.mark.parametrize(
    ("changes", "told"),
    [
        ({"tabels": {}}, "0.json: tabels: there is nothing of this name"),
        ({"request__url": None}, "0.json: request.url: it is missing"),
        ({"answer": "yaml"}, "0.json: answer: 'yaml' is none of json, ndjson, csv, xml, html, lua, text"),
        (
            {"item__columns__name": {"from": "name", "format": "string"}},
            "0.json: tables.item.columns.name.format: 'string' is none of text, ",
        ),
        ({"item__columns__name": {"from": "name"}}, "0.json: tables.item.columns.name.format: it is missing"),
        (
            {"item__columns__name": text("a[")},
            "0.json: tables.item.columns.name.from: 'a[' is no JSONata (Expected ] before end of expression)",
        ),
        ({"answer": "html"}, "0.json: tables.item.from: '$' is no XPath (Expected $ for variable reference)"),
        ({"item__key": "slug"}, "0.json: tables.item.key: there is no column slug"),
        ({"item__key": "tags"}, "0.json: tables.item.key: tags can't tell rows apart, as it is list of text"),
        ({"item__within": "shop"}, "0.json: tables.item.within: there is no column shop"),
        ({"item__indexes": [["name"], ["slug"]]}, "0.json: tables.item.indexes.1: there is no column slug"),
        ({"item__vanished": {"gone": True}}, "0.json: tables.item.vanished: there is no column gone"),
        ({"item__key": None, "item__vanished": "delete"}, "0.json: tables.item.vanished: without a key, no row can be told to be missing"),
        ({"item__columns__name__pattern": "%d"}, "0.json: tables.item.columns.name.pattern: a column of text has none"),
        (
            {"item__columns__name": {"from": "x", "format": "time in s", "zone": "UTC"}},
            "0.json: tables.item.columns.name.zone: a column of time in s has none",
        ),
        (
            {"item__columns__name": {"from": "x", "format": "date", "cut_to": "hour"}},
            "0.json: tables.item.columns.name.cut_to: a column of date has none",
        ),
        (
            {"item__columns__name": {"from": "x", "format": "time", "cut_to": "day"}},
            "0.json: tables.item.columns.name.cut_to: 'day' is none of hour, minute, second",
        ),
        ({"item__columns__name": {"from": "x", "link": "shop"}}, "0.json: tables.item.columns.name: link: 'shop' is no column of a table"),
        (
            {"item__columns__a": {"format": "auto"}, "item__columns__b": {"format": "auto"}},
            "0.json: tables.item.columns: only one can be auto",
        ),
        (
            {"item__columns__name": {"from": "x", "format": "record", "columns": {"a": {**text("a"), "once": True}}}},
            "0.json: tables.item.columns.name.columns.a: only a table's own column can be once",
        ),
        (
            {"item__tables": {"part": {"from": "parts", "parent": {"item": "slug"}, "columns": {"name": text("$")}}}},
            "0.json: tables.item.tables.part.parent: there is no column slug",
        ),
        (
            {"item__tables": {"part": {"from": "parts", "parent": {"item": "id"}, "columns": {"item": text("$")}}}},
            "0.json: tables.item.tables.part: item is filled twice, as a column and as one saying which row theirs is",
        ),
        ({"request__headers": {"Key": "${env.}"}}, "0.json: request.headers: 'env.' is no JSONata (Unexpected end of expression)"),
        ({"request__json": 1, "request__text": "x"}, "0.json: request: only one of json, form and text can be sent along"),
        (
            {"request__each": "select id form item"},
            "0.json: request.each: it is no SQL (Invalid expression / Unexpected token. Line 1, Col: 19.)",
        ),
        ({"request__each": "delete from item returning id"}, "0.json: request.each: it is no query, as one that starts with select is"),
        ({"request__none_on": [404, 403], "request__wait_on": [403]}, "0.json: request: 403 can't be both in `none_on` and in `wait_on`"),
        ({"request__pages": {"query": {"page": "$page"}}}, "0.json: request.pages: `while` has to say when there is another page"),
        (
            {"request__pages": {"while": "more"}},
            "0.json: request.pages: `url`, `query` or `json` has to say how the next page is",
        ),
    ],
)
def test_a_mistake_is_told_with_its_place(load, changes, told):
    with pytest.raises(ValueError, match=f"^{re.escape(told)}"):
        load(changed(**changes))


def test_every_mistake_is_told_at_once(load, tmp_path):
    with pytest.raises(ValueError, match="there is no column slug\n1.json: tabels: ") as error:
        load(changed(item__key="slug"), changed(tabels={}))
    assert len(str(error.value).splitlines()) == 2


@pytest.mark.parametrize(
    ("written", "told"),
    [
        ('{"id": "it", "id": "other"}', "it.json: id is there twice, side by side"),
        ('{"tables": {"item": {"columns": {"a": 1, "b": {}, "a": 2}}}}', "it.json: a is there twice, side by side"),
        ('{"id": "it",}', "it.json: it is no JSON (Illegal trailing comma before end of object: line 1 column 12 (char 11))"),
    ],
)
def test_what_is_no_json_is_told(tmp_path, written, told):
    (tmp_path / "it.json").write_text(written)
    with pytest.raises(ValueError, match=f"^{re.escape(told)}$"):
        Sources(tmp_path)


COMMENTED = """// Each fruit, by its id.
{
  "id": "it", /* what it is
                 run by */ "name": "\\"Fruit\\" // all /* of */ it",
  "request": { "url": "https://example.com/it" }, // no comment: the // of an address
  "answer": "json",
  "tables": { "item": { "from": "$", "key": "id", "columns": { "id": { "from": "id", "format": "int" /* 64 bits */ } } } }
}
"""


def test_a_file_can_have_comments(tmp_path):
    (tmp_path / "it.jsonc").write_text(COMMENTED)
    (tmp_path / "other.json").write_text(json.dumps({**FILE, "id": "other"}))
    sources = Sources(tmp_path)
    assert list(sources) == ["it", "other"]
    assert (sources["it"].name, sources["it"].request.url) == ('"Fruit" // all /* of */ it', "https://example.com/it")


@pytest.mark.parametrize(
    ("written", "told"),
    [
        # Where it is in the file, comments and all.
        (COMMENTED.replace('"answer": "json",', '"answer": "json"'), "Expecting ',' delimiter: line 7 column 3 "),
        ("{} /* never over", "Extra data: line 1 column 4 (char 3)"),
        (b'{"id": "\xe4"}', "'utf-8' codec can't decode byte 0xe4"),
    ],
)
def test_a_mistake_beside_comments_is_told_with_its_place(tmp_path, written, told):
    (tmp_path / "it.jsonc").write_bytes(written if isinstance(written, bytes) else written.encode())
    with pytest.raises(ValueError, match=f"^it.jsonc: it is no JSON \\({re.escape(told)}"):
        Sources(tmp_path)


def test_a_folder_has_to_be_there(tmp_path):
    with pytest.raises(ValueError, match="there is no folder .*sauces"):
        Sources(tmp_path / "sauces")


def test_an_id_is_one_files(load):
    with pytest.raises(ValueError, match="1.json: another file has the id it too"):
        load(FILE, FILE)


@pytest.mark.parametrize(
    ("changes", "told"),
    [
        ({"item__key": ["id", "name"]}, "other: tables.item: it has another key for item: id"),
        ({"item__columns__name": number("name")}, "other: tables.item: it has something else in its column name"),
        ({"item__vanished": "delete"}, "other: tables.item: `within` has to say which rows are its own, as it fills it too"),
        ({"item__vanished": {"name": None}}, "other: tables.item: `vanished` can't set name without `within`, as it fills it too"),
    ],
)
def test_files_have_to_agree_about_a_table(load, changes, told):
    with pytest.raises(ValueError, match=re.escape(told)):
        load(FILE, changed(id="other", **changes))


def test_sources_come_after_those_they_need(load):
    def reading(id_: str, table: str, each: str) -> dict:
        return {
            **source({table: {"from": "$", "columns": {"n": number("n")}}}, url="https://example.com/${asked.id}", each=each),
            "id": id_,
        }

    a, b = reading("a", "part", "select id from item"), reading("b", "price", "select id from part join item using (id)")
    # `parts` is no table here, however much it looks like one.
    c = reading("c", "note", "select 1 as id from parts")
    sources = load(a, b, c, FILE)
    assert [sources.needs(id_) for id_ in ("a", "b", "c", "it")] == [{"it"}, {"a", "it"}, set(), set()]
    ordered = sources.ordered(["b", "c", "a", "b"])
    assert (sorted(ordered), ordered.index("a") < ordered.index("b")) == (["a", "b", "c"], True)
    with pytest.raises(KeyError, match="d"):
        sources.ordered(["a", "d"])
    with pytest.raises(ValueError, match="a needs b needs a: none of them can be first"):
        load(reading("a", "part", "select id from price"), b, FILE)


@pytest.mark.parametrize(
    ("query", "needed"),
    [
        ("select id from item order by id", {"item"}),
        ("select id, item.name\nfrom item join shop.order on true", {"item", "shop.order"}),
        ('select 1 FROM "order", item where exists (select 1 from day)', {"order", "item", "day"}),
        ("select item from items", set()),
        # However the table is named.
        ("select id from public.item", {"item"}),
        ("select id from main.ITEM", {"item"}),
        ("select id from only item", {"item"}),
        ("select id from -- all\n item", {"item"}),
        ("select [id] from `item` indexed by ix_name where name glob 'a*'", {"item"}),
        ("select id::text from item where tags ? 'x' and data #>> '{a,b}' = 'c'", {"item"}),
        # Wherever it is read.
        ("select 1 from generate_series(1, 3) as n, item", {"item"}),
        ("select 1 from (item join day on true)", {"item", "day"}),
        ("select (select max(id) from item) as last, case when exists (select 1 from day) then 1 end as open", {"item", "day"}),
        ("select id from item union select id from day", {"item", "day"}),
        # Not what only has its name.
        ("with item as (select * from day) select id from item", {"day"}),
        ("with item as (select * from item where id > 1) select id from item", {"item"}),
        ("select 'from item' as x from day -- not from item", {"day"}),
        ("select id from other.item", set()),
    ],
)
def test_a_source_needs_those_that_fill_what_its_query_reads(load, query, needed):
    table = {"from": "$", "key": "id", "columns": {"id": number("id")}}
    others = [{**source({name: table}), "id": name} for name in ("item", "order", "shop.order", "day")]
    assert load(source({"it": table}, each=query), *others).needs("it") == needed


def test_the_schema_is_up_to_date():
    """That an editor explains a file with: `uv run thence schema > schema.json` makes it anew."""
    assert json.loads(Path(__file__).parent.parent.joinpath("schema.json").read_bytes()) == described(BUILT_IN)


def test_the_schema_knows_the_adapters(load):
    adapters = {
        "shop": lambda request: "",
        "aws": Auth(httpx2.Auth),
        "excel": Reader(lambda content: []),
        "colour": Format(sa.String(7), str),
    }
    schema = load(FILE, adapters=adapters).schema()
    kinds, answers = schema["$defs"], schema["properties"]["answer"]["anyOf"]
    assert kinds["Request"]["properties"]["by"]["enum"] == kinds["Login"]["properties"]["by"]["enum"] == ["shop"]
    # A way of its own to be let in is only there where an app has one.
    assert kinds["Own"]["properties"]["as"]["enum"] == ["aws"]
    assert "Own" not in json.dumps(load(FILE).schema())
    assert answers[0]["enum"][-1] == kinds["Answer"]["properties"]["as"]["enum"][-1] == "excel"
    assert kinds["Value"]["properties"]["format"]["enum"][-3:] == ["colour", "list of colour", "map of colour"]


def test_the_command_line_runs_sources(tmp_path, monkeypatch, capsys):
    # Every JSON file in the folder is a source.
    (tmp_path / "items.data").write_text('[{"id": 1, "size": "big"}, {"id": 2}]')
    (tmp_path / "it.json").write_text(json.dumps(changed(request__url=(tmp_path / "items.data").as_uri())))
    monkeypatch.setattr(sys, "argv", ["thence", "run", "--sources", str(tmp_path), "--database", f"sqlite:///{tmp_path}/a.sqlite3"])
    with pytest.raises(SystemExit) as exit_:
        main()
    assert not exit_.value.code
    assert capsys.readouterr().out.splitlines() == [
        "it: item: 2 rows, 2 new, 0 changed, 0 gone",
        "  item.name: none of 2 records has name",
        "  item.tags: none of 2 records has tags",
    ]
    (tmp_path / "items.data").unlink()
    with pytest.raises(SystemExit) as exit_:
        main()
    assert exit_.value.code
    assert "  failed: HTTP 404 Not Found" in capsys.readouterr().out.splitlines()


@pytest.mark.parametrize(
    ("given", "told"),
    [
        (["--database", "mysql://localhost/a"], "there is no way yet to keep runs apart in mysql, only in postgresql and sqlite"),
        (["--database", "a.sqlite3"], "Could not parse SQLAlchemy URL from given URL string"),
        (["--database", "postgresql+pg8000://localhost/a"], "the driver for postgresql+pg8000 can't be loaded (No module named 'pg8000')"),
        (["--database", "postgresql+none://localhost/a"], "Can't load plugin: sqlalchemy.dialects:postgresql.none"),
        (["--database", "sqlite://", "--at-once", "0"], "at_once: with 0, none can run"),
    ],
)
def test_the_command_line_tells_what_it_is_given_wrongly(tmp_path, monkeypatch, given, told):
    (tmp_path / "it.json").write_text(json.dumps(FILE))
    monkeypatch.setattr(sys, "argv", ["thence", "run", "--sources", str(tmp_path), *given])
    with pytest.raises(SystemExit) as exit_:
        main()
    assert exit_.value.code == told


def test_the_command_line_leaves_a_source_that_still_runs(tmp_path, monkeypatch, capsys):
    """That is no failure: it runs."""
    (tmp_path / "it.json").write_text(json.dumps(FILE))
    monkeypatch.setattr(Sources, "run", lambda self, id_, database: None)
    monkeypatch.setattr(sys, "argv", ["thence", "run", "--sources", str(tmp_path), "--database", "sqlite://"])
    with pytest.raises(SystemExit) as exit_:
        main()
    assert not exit_.value.code
    assert capsys.readouterr().out == ""


def test_the_command_line_writes_utf_8_whatever_the_system_has():
    """As Windows has another encoding for what goes into a file."""
    command = [sys.executable, "-m", "thence", "schema"]
    printed = subprocess.run(command, env={**os.environ, "PYTHONIOENCODING": "cp1252"}, capture_output=True, check=True).stdout
    assert json.loads(printed.decode("utf-8")) == described(BUILT_IN)


def test_the_command_line_takes_adapters(tmp_path, monkeypatch, capsys):
    (tmp_path / "ours.py").write_text("ADAPTERS = {'shop': lambda request: '[{\"id\": 1}]'}")
    (tmp_path / "sources").mkdir()
    (tmp_path / "sources" / "it.json").write_text(json.dumps(changed(request__by="shop")))
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "path", [*sys.path])
    given = ["--adapters", "ours:ADAPTERS"]
    monkeypatch.setattr(sys, "argv", ["thence", "run", "--database", f"sqlite:///{tmp_path}/a.sqlite3", *given])
    with pytest.raises(SystemExit) as exit_:
        main()
    assert not exit_.value.code
    assert "it: item: 1 rows, 1 new, 0 changed, 0 gone" in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["thence", "schema", *given])
    main()
    assert json.loads(capsys.readouterr().out)["$defs"]["Request"]["properties"]["by"]["enum"] == ["shop"]


def test_the_command_line_tells_no_address(tmp_path, monkeypatch, caplog):
    """As a secret may be a part of it, and what sends the requests logs each."""
    monkeypatch.setenv("KEY", "s3cret")
    monkeypatch.setattr(httpx2.HTTPTransport, "handle_request", lambda self, request: httpx2.Response(200, json=[{"id": 1}]))
    (tmp_path / "it.json").write_text(json.dumps(changed(request__url="https://example.com/it?key=${env.KEY}")))
    monkeypatch.setattr(sys, "argv", ["thence", "run", "--sources", str(tmp_path), "--database", f"sqlite:///{tmp_path}/a.sqlite3"])
    caplog.set_level(logging.INFO)
    with pytest.raises(SystemExit) as exit_:
        main()
    assert not exit_.value.code
    assert "asking for it" in caplog.text
    assert "s3cret" not in caplog.text


def test_the_tables_of_all_files_are_described_together(load):
    version = {
        "from": "$",
        "table": "version",
        "key": ["name", "n"],
        "columns": {"id": {"format": "auto"}, "n": number("n"), "name": text("n")},
    }
    lines = {"from": "lines", "parent": {"item": "id"}, "key": ["item", "n"], "columns": {"n": number("n"), "version": version}}
    items = {"from": "$", "key": "id", "columns": {"id": number("id")}, "tables": {"line": lines}}
    more = {"from": "$", "key": "id", "columns": {"id": number("id"), "maker": {"from": "maker", "link": "maker.name"}}}
    tables = load(source({"item": items}), {**source({"item": more}), "id": "more"}).tables
    assert {name: (dict(table.columns), table.primary) for name, table in tables.items()} == {
        "item": ({"id": Held("int"), "maker": Held(of=("maker", None))}, ("id",)),
        "line": ({"item": Held(of=("item", "id")), "n": Held("int"), "version": Held(of=("version", None))}, ("item", "n")),
        "version": ({"id": Held("auto"), "n": Held("int"), "name": Held("text")}, ("id",)),
    }


def test_what_records_have_is_described_too(load):
    seen = {"from": "seen", "format": "list of records", "columns": {"at": number("at"), "shop": {"from": "shop", "link": "shop.name"}}}
    [item] = load(source({"item": {"from": "$", "columns": {"seen": seen}}})).tables.values()
    assert item.columns["seen"] == Held("json", records={"at": Held("int"), "shop": Held(of=("shop", None))})


def test_a_folder_is_a_mapping_of_its_sources(load):
    sources = load(FILE)
    assert isinstance(sources, Sources)
    assert (list(sources), len(sources), sources["it"].id, "other" in sources) == (["it"], 1, "it", False)
