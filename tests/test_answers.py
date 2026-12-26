"""What answers can be written in."""

import gzip
import io
import zipfile

import pytest

from conftest import number, source, text

IT = "https://example.com/it"


def packed(name: str, content: bytes) -> bytes:
    file = io.BytesIO()
    with zipfile.ZipFile(file, "w") as archive:
        archive.writestr(name, content)
    return file.getvalue()


PEAR = [(1, "Apple"), (2, "Birne ä")]
PLAIN = {"from": "$", "id": "id", "name": "name"}


@pytest.mark.parametrize(
    ("answer", "content", "paths"),
    [
        ("json", '[{"id": 1, "name": "Apple"}, {"id": 2, "name": "Birne ä"}]', PLAIN),
        ("ndjson", '{"id": 1, "name": "Apple"}\n\n{"id": 2, "name": "Birne ä"}\n', PLAIN),
        ("csv", "\ufeffid,Its name\n1,Apple\n2,Birne ä\n", {**PLAIN, "name": "`Its name`"}),
        (
            {"as": "csv", "delimiter": "\t", "header": ["id", "name"], "encoding": "latin-1"},
            "1\tApple\n2\tBirne ä".encode("latin-1"),
            PLAIN,
        ),
        ({"as": "csv", "unpack": "gzip"}, gzip.compress("id,name\n1,Apple\n2,Birne ä".encode()), PLAIN),
        ({"as": "csv", "unpack": "zip"}, packed("some.csv", "id,name\n1,Apple\n2,Birne ä".encode()), PLAIN),
        ("lua", "return { { id = 1, name = 'Apple' }, { id = 2, name = 'Birne ä' } }", PLAIN),
        ("text", "1: Apple\n2: Birne ä\n", {"from": "$match($, /(\\d): (.*)/)", "id": "groups[0]", "name": "groups[1]"}),
        (
            "html",
            "<table><tr><th>No.</th></tr><tr><td> 1 </td><td><b>Apple</b></td></tr><tr><td>2</td><td>Birne\n &nbsp;<i>ä</i></td></tr>",
            {"from": "//tr[count(td) = 2]", "id": "td[1]", "name": "td[2]"},
        ),
        (
            {"as": "xml", "namespaces": {"f": "urn:fruit"}},
            '<?xml version="1.0" encoding="UTF-8"?><fruits xmlns="urn:fruit"><f id="1">Apple</f><f id="2">\nBirne ä\n</f></fruits>',
            {"from": "/f:fruits/f:f", "id": "@id", "name": "."},
        ),
    ],
    ids=lambda value: (
        str(value if isinstance(value, str) else value.get("as", "")).partition("\n")[0][:12] if isinstance(value, str | dict) else ""
    ),
)
def test_an_answer_can_be_written_in(site, run, rows, answer, content, paths):
    site[IT] = content
    report = run(
        source({"fruit": {"from": paths["from"], "key": "id", "columns": {"id": number(paths["id"]), "name": text(paths["name"])}}}, answer)
    )
    assert (report.failed, report.problems, rows("fruit", "id", "name")) == ([], [], PEAR)


def test_columns_of_a_csv_can_have_the_same_name(site, run, rows):
    site[IT] = "id,phone,phone,note\n1,12,34,\n2,56,,x\n"
    phones = {"from": "phone", "format": "list of text"}
    table = {"from": "$", "key": "id", "columns": {"id": number("id"), "phones": phones, "first": text("phone[0]"), "note": text("note")}}
    assert run(source({"it": table}, "csv")).problems == []
    assert rows("it", "id", "first", "note") == [(1, "12", None), (2, "56", "x")]
    assert dict(rows("it", "id", "phones")) == {1: ["12", "34"], 2: ["56"]}


def test_a_line_of_a_csv_has_to_be_whole(site, run):
    site[IT] = "id,name\n1,Apple\n2,Pear,green\n"
    table = {"from": "$", "key": "id", "columns": {"id": number("id"), "name": text("name")}}
    [failure] = run(source({"it": table}, "csv")).failed
    assert failure == "its answer is no csv (line 3 has 3 values, its columns are 2): id,name 1,Apple 2,Pear,green…"


def test_what_a_page_has_only_as_text_is_read_as_what_it_is(site, run, rows):
    """An empty text is nothing, and one that is a number is that number, but nothing else is guessed."""
    site[IT] = """
      <p id="1" class="new"><a href="/a">A</a> <a href="/b">B</a><s>1.5</s><u>true</u></p>
      <p id="2"><a href="/c">C</a><s></s><u>yes</u></p>
      <p id="3"><s>1,5</s></p>"""
    columns = {
        "id": number("@id"),
        "links": {"from": "a/@href", "format": "list of text"},
        "price": {"from": "s", "format": "float"},
        "sold": {"from": "u", "format": "bool"},
        "first": text("a[1]"),
        "new": {"from": "@class = 'new'", "format": "bool"},
        "position": number("$position"),
        "words": number("count(a)"),
    }
    report = run(source({"p": {"from": "//p", "key": "id", "columns": columns}}, "html"))
    assert report.problems == ["p.price is no float: ['1,5'] (3)", "p.sold is no bool: ['yes'] (2)"]
    assert [row[:1] + row[2:] for row in rows("p", "id", "links", "price", "sold", "first", "new", "position", "words")] == [
        (1, 1.5, True, "A", True, 1, 2), (2, None, None, "C", False, 2, 1), (3, None, None, None, False, 3, 0),
    ]  # fmt: skip
    assert dict(rows("p", "id", "links")) == {1: ["/a", "/b"], 2: ["/c"], 3: []}


def test_a_number_can_be_a_text_everywhere(site, run, rows):
    """As those are whose digits all count."""
    site[IT] = [{"id": "1", "price": "30306.1234567890123456"}, {"id": "2", "price": ""}]
    columns = {"id": number("id"), "price": {"from": "price", "format": "decimal"}}
    assert run(source({"it": {"from": "$", "key": "id", "columns": columns}})).problems == ["it.price is no decimal: '' (2)"]
    # As a text, where the database has no such numbers.
    assert [str(price) for _, price in rows("it", "id", "price")] == ["30306.1234567890123456", "None"]
