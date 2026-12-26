"""What the tests share: a made-up site to ask, a folder of sources, and a database to write to.

Every test with a database runs on SQLite, and on PostgreSQL too where THENCE_POSTGRESQL has the address of one."""

import json
import os
from collections.abc import Callable
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy import event

from thence import Report, Sources

POSTGRESQL = os.environ.get("THENCE_POSTGRESQL")


class Site(dict[str, object]):
    """What each address answers: data (as JSON), a text, bytes, a status, a response, or what a function of the request says.
    `asked` has the requests, in their order."""

    def __init__(self) -> None:
        super().__init__()
        self.asked: list[httpx2.Request] = []

    def answer(self, request: httpx2.Request) -> httpx2.Response:
        self.asked.append(request)
        answer = self[str(request.url)] if str(request.url) in self else self[str(request.url.copy_with(query=None))]
        if callable(answer):
            answer = answer(request)
        match answer:
            case httpx2.Response():
                return answer
            case int():
                return httpx2.Response(answer)
            case str() | bytes():
                return httpx2.Response(200, content=answer)
        return httpx2.Response(200, json=answer)

    @property
    def addresses(self) -> list[str]:
        return [str(request.url) for request in self.asked]


@pytest.fixture
def site() -> Site:
    return Site()


@pytest.fixture(params=["sqlite", pytest.param("postgresql", marks=pytest.mark.skipif(POSTGRESQL is None, reason="no PostgreSQL"))])
def database(request, tmp_path):
    if request.param == "sqlite":
        engine = sa.create_engine(f"sqlite:///{tmp_path}/test.sqlite3")
        yield engine
        engine.dispose()
        return
    assert POSTGRESQL is not None
    # A schema of its own, which its tables are made in.
    schema, server = f"test_{uuid4().hex}", sa.create_engine(POSTGRESQL)
    with server.begin() as connection:
        connection.execute(sa.schema.CreateSchema(schema))
    # An address that says all of it, so that another process finds the same.
    engine = sa.create_engine(sa.make_url(POSTGRESQL).update_query_dict({"options": f"-csearch_path={schema}"}))
    yield engine
    engine.dispose()
    with server.begin() as connection:
        connection.execute(sa.schema.DropSchema(schema, cascade=True))
    server.dispose()


@pytest.fixture
def schema(database, tmp_path):
    """Another schema of the database."""
    name = f"other_{uuid4().hex}"
    if database.dialect.name == "sqlite":
        event.listen(database, "connect", lambda connection, _: connection.execute(f"ATTACH '{tmp_path}/other.sqlite3' AS {name}"))
        yield name
        return
    with database.begin() as connection:
        connection.execute(sa.schema.CreateSchema(name))
    yield name
    with database.begin() as connection:
        connection.execute(sa.schema.DropSchema(name, cascade=True))


@pytest.fixture
def waited(monkeypatch) -> list[float]:
    """The seconds that runs have waited for their servers, without having done so."""
    seconds: list[float] = []
    monkeypatch.setattr("thence.runs.sleep", seconds.append)
    return seconds


@pytest.fixture
def load(site, tmp_path, monkeypatch) -> Callable[..., Sources]:
    """Sources of files with something in them."""
    monkeypatch.setattr("thence.asking.time.sleep", lambda seconds: None)

    def load(*files: dict, **more: Any) -> Sources:
        folder = Path(tmp_path, uuid4().hex)
        folder.mkdir()
        for number, file in enumerate(files):
            (folder / f"{number}.json").write_text(json.dumps(file))
        return Sources(folder, transport=httpx2.MockTransport(site.answer), **more)

    return load


@pytest.fixture
def run(load, database, waited) -> Callable[..., Report]:
    """A run of the first of some sources."""

    def run(*files: dict, **more: Any) -> Report:
        report = load(*files, **more).run(files[0]["id"], database)
        assert report is not None
        return report

    return run


@pytest.fixture
def rows(database) -> Callable[..., list[tuple]]:
    """What a table has in some columns, in their order."""

    def rows(table: str, *columns: str) -> list[tuple]:
        schema, _, name = table.rpartition(".")
        found = sa.Table(name, sa.MetaData(), schema=schema or None, autoload_with=database, resolve_fks=False)
        chosen = [found.c[column] for column in columns]
        with database.connect() as connection:
            return [tuple(row) for row in connection.execute(sa.select(*chosen).order_by(*chosen))]

    return rows


IT = "https://example.com/it"


def source(tables: dict, answer: object = "json", **request: object) -> dict[str, Any]:
    """A file for a source."""
    return {"id": "it", "request": {"url": IT, **request}, "answer": answer, "tables": tables}


def text(from_: object) -> dict:
    return {"from": from_, "format": "text"}


def number(from_: object) -> dict:
    return {"from": from_, "format": "int"}


def item(from_: str = "items", **request: object) -> dict[str, Any]:
    """A source of items, each a row by its id."""
    return source({"item": {"from": from_, "key": "id", "columns": {"id": number("id")}}}, **request)


def items(*ids: int, **more: object) -> dict:
    return {"items": [{"id": id_} for id_ in ids], **more}
