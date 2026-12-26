"""What answers are written in, and how each is read: as data (records, lists, texts, numbers), or as the elements of a page."""

import csv
import gzip
import io
import json
import sys
import zipfile
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING

from lxml import etree, html

from thence.expressions import Language
from thence.formats import Digits
from thence.lua import read_lua

if TYPE_CHECKING:
    from thence.source import Answer


@dataclass(frozen=True)
class Reader:
    """A way to read an answer."""

    read: Callable[..., object]
    """Makes data of it (records, lists, texts, numbers), or elements of lxml. What a file says under `with` comes along by name."""
    text: bool = False
    """Whether it is given the answer as a text, instead of its bytes."""
    language: Language = "jsonata"
    """What its expressions are written in: "jsonata" for data, "xpath of html" or "xpath of xml" for elements."""
    empty_is_nothing: bool = False
    """Whether an empty text means that there is nothing, as it has no other way to say so."""


def _json(text: str) -> object:
    return json.loads(text, parse_float=Digits)


def _ndjson(text: str) -> list:
    return [_json(line) for line in text.splitlines() if line.strip()]


def _csv(text: str, delimiter: str, header: list[str] | None) -> list[dict]:
    # However long a value is, e.g. the outline of a country.
    csv.field_size_limit(sys.maxsize)
    lines = csv.reader(io.StringIO(text), delimiter=delimiter)
    names = header if header is not None else next(lines, [])
    return [_named(names, line, lines.line_num) for line in lines if line]


def _named(names: list[str], values: list[str], line: int) -> dict[str, object]:
    if len(names) != len(values):
        raise ValueError(f"line {line} has {len(values)} values, its columns are {len(names)}")
    record: dict[str, list[str]] = {}
    for name, value in zip(names, values, strict=True):
        record.setdefault(name, []).append(value)
    # Of several columns with the same name: all values.
    return {name: its if len(its) > 1 else its[0] for name, its in record.items()}


def _xml(text: str) -> etree._Element:
    # As bytes: a text must not say what its characters are, as a file does in its first line.
    parser = etree.XMLParser(encoding="utf-8", resolve_entities=False, no_network=True)
    return etree.fromstring(text.encode(), parser)


def _html(text: str) -> html.HtmlElement:
    return html.document_fromstring(text.encode(), parser=html.HTMLParser(encoding="utf-8"))


READERS: dict[str, Reader] = {
    "json": Reader(_json, text=True),
    "ndjson": Reader(_ndjson, text=True),
    "csv": Reader(_csv, text=True, empty_is_nothing=True),
    "xml": Reader(_xml, text=True, language="xpath of xml", empty_is_nothing=True),
    "html": Reader(_html, text=True, language="xpath of html", empty_is_nothing=True),
    "lua": Reader(read_lua, text=True),
    "text": Reader(str, text=True, empty_is_nothing=True),
}


def _unzip(content: bytes) -> bytes:
    with zipfile.ZipFile(io.BytesIO(content)) as archive:
        [name] = archive.namelist()
        return archive.read(name)


UNPACKED: dict[str, Callable[[bytes], bytes]] = {"gzip": gzip.decompress, "zip": _unzip}


def read(content: bytes, encoding: str | None, answer: Answer) -> object:
    """An answer, its characters as its server says (`encoding`), if it does."""
    if answer.unpack is not None:
        content, encoding = UNPACKED[answer.unpack](content), None
    if not answer.reader.text:
        return answer.reader.read(content, **answer.options)
    text = content.decode(answer.encoding or encoding or "utf-8")
    return answer.reader.read(text.removeprefix("\ufeff"), **answer.options)
