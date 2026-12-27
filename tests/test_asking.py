"""How a source is asked: what its request is filled in with, pages, waiting, and what is told when it fails."""

import json
from base64 import b64encode
from datetime import UTC, datetime, timedelta
from email.utils import format_datetime
from importlib.metadata import version

import httpx2
import pytest

from conftest import IT, item, items, number, source, text


def test_a_request_is_filled_in(site, run, monkeypatch):
    monkeypatch.setenv("KEY", "k&y")
    site["https://example.com/a%2Fb%20c"] = items(1)
    report = run(
        item(
            url="https://example.com/${asked.name}?fixed=1",
            each={"name": ["a/b c"]},
            query={"on": "${run.date}", "key": "${env.KEY}", "tags": ["x", "${asked.name}"], "limit": 5, "id": "${asked.name}|${env.KEY}"},
            headers={"Authorization": "Basic ${$base64encode('me:' & env.KEY)}"},
        )
    )
    assert report.failed == []
    [asked] = site.asked
    assert asked.method == "GET"
    assert asked.url.params.multi_items() == [
        ("fixed", "1"), ("on", datetime.now(UTC).date().isoformat()), ("key", "k&y"), ("tags", "x"), ("tags", "a/b c"), ("limit", "5"),
        ("id", "a/b c|k&y"),
    ]  # fmt: skip
    assert asked.headers["Authorization"] == f"Basic {b64encode(b'me:k&y').decode()}"
    assert asked.headers["User-Agent"] == f"thence/{version('thence')}"


def test_an_address_given_whole_is_taken_as_it_is(site, run):
    site["https://example.com/a?b=c"] = items(1)
    assert run(item(url="${asked.address}", each={"address": ["https://example.com/a?b=c"]})).failed == []


@pytest.mark.parametrize(
    ("sent", "type_", "content"),
    [
        ({"json": {"ids": "${asked.ids}", "query": "{ items { id } }"}}, "application/json", b'{"ids":[1,2],"query":"{ items { id } }"}'),
        ({"form": {"a": "b c"}}, "application/x-www-form-urlencoded", b"a=b+c"),
        ({"text": "plain ${asked.ids[0]}"}, None, b"plain 1"),
    ],
)
def test_something_can_be_sent_along(site, run, sent, type_, content):
    site[IT] = items(1)
    assert run(item(each={"ids": [[1, 2]]}, **sent)).failed == []
    [asked] = site.asked
    assert (asked.method, asked.headers.get("Content-Type"), asked.content) == ("POST", type_, content)


PAGES = {
    IT: items(1, 2, next="/it?page=2", pages=3),
    f"{IT}?page=2": items(3, 4, next="/it?page=3", pages=3),
    f"{IT}?page=3": items(5, pages=3),
}


@pytest.mark.parametrize(
    "pages",
    [
        {"while": "$page <= pages", "query": {"page": "$page"}},
        {"while": "$count(items) = 2", "query": {"page": "$page"}},
        {"url": "next"},
        {"query": {"page": "$substringAfter(next, '=')"}},
    ],
)
def test_pages_are_turned(site, run, rows, pages):
    site |= PAGES
    report = run(item(pages=pages))
    assert (report.failed, rows("item", "id")) == ([], [(1,), (2,), (3,), (4,), (5,)])
    assert site.addresses == list(PAGES)


def test_the_next_page_can_be_asked_for_in_what_is_sent_along(site, run, rows):
    """As GraphQL does: the same address, and a cursor among the query's variables."""

    def answer(request: httpx2.Request) -> object:
        sent = json.loads(request.content)
        assert (sent["query"], sent["variables"]["first"]) == ("{ items { id } }", 2)
        after = sent["variables"].get("after", 0)
        return {"items": [{"id": after + 1}, {"id": after + 2}], "more": after < 4, "end": after + 2}

    site[IT] = answer
    body = {"query": "{ items { id } }", "variables": {"first": 2}}
    assert run(item(json=body, pages={"while": "more", "json": {"variables": {"after": "end"}}})).failed == []
    assert rows("item", "id") == [(n,) for n in range(1, 7)]


def test_the_next_page_can_be_in_a_header(site, run, rows):
    site[IT] = httpx2.Response(200, json=items(1), headers={"Link": '<https://example.com/it?after=1>; rel="next"'})
    site[f"{IT}?after=1"] = items(2)
    assert run(item(pages={"url": "$links.next.url"})).failed == []
    assert rows("item", "id") == [(1,), (2,)]


def test_pages_that_are_lists_are_one(site, run, rows):
    """So that where a source comes in pages, its records are where they'd be if it didn't."""
    site |= {IT: [{"id": 1}, {"id": 2}], f"{IT}?page=2": [{"id": 3}]}
    file = item(from_="$", pages={"while": "$count($) = 2", "query": {"page": "$page"}})
    file["tables"]["item"]["columns"]["position"] = number("$position")
    assert run(file).failed == []
    assert rows("item", "id", "position") == [(1, 1), (2, 2), (3, 3)]


def test_the_next_page_of_a_page_is_a_link_in_it(site, run, rows):
    site[IT] = '<ul><li>1</li></ul><a rel="next" href="?p=2">Next</a>'
    site[f"{IT}?p=2"] = "<ul><li>2</li></ul>"
    file = source({"item": {"from": "//li", "key": "id", "columns": {"id": number(".")}}}, "html", pages={"url": "//a[@rel='next']/@href"})
    assert run(file).failed == []
    assert rows("item", "id") == [(1,), (2,)]


def test_what_all_pages_say_can_be_read(site, run, rows):
    """A search that gives its first two and its last two, cheapest first and dearest first: complete if they overlap."""
    site |= {f"{IT}?sort=up": {"items": [{"id": 1}, {"id": 2}]}, f"{IT}?sort=down": {"items": [{"id": 3}, {"id": 2}]}}
    found = {
        "from": "{ 'items': items }",
        "columns": {
            "ids": {"from": "$distinct(items.id)", "format": "list of int"},
            "complete": {"from": "$count(items) > $count($distinct(items.id))", "format": "bool"},
        },
    }
    pages = {"while": "$page = 2 and $count(items) >= 2", "query": {"sort": "'down'"}}
    assert run(source({"search": found}, query={"sort": "up"}, pages=pages)).failed == []
    assert rows("search", "complete") == [(True,)]
    assert rows("search", "ids")[0][0] == [1, 2, 3]


@pytest.mark.parametrize("next_", ["https://elsewhere.com/it", "http://example.com/it", "file:///etc/passwd"])
def test_a_page_on_another_server_is_not_asked_for(site, run, next_):
    site[IT] = items(1, next=next_)
    assert run(item(pages={"url": "next"}, headers={"X-Key": "secret"})).failed == ["its next page is on another server"]
    assert site.addresses == [IT]


def test_pages_that_go_in_circles_fail(site, run):
    site |= {IT: items(1, next="/it?page=2"), f"{IT}?page=2": items(2, next="/it?page=2")}
    assert run(item(pages={"url": "next"})).failed == ["its pages go round in circles"]


ELSEWHERE = "https://elsewhere.com/it"


def sent_on(to: str, status: int = 302) -> httpx2.Response:
    """What a server answers that has it at another address."""
    return httpx2.Response(status, headers={"Location": to})


@pytest.mark.parametrize(
    ("asked", "to", "goes_along"),
    [
        (IT, "/moved", True),
        # The same server, only encrypted now.
        ("http://example.com/it", IT, True),
        (IT, "http://example.com/it", False),
        (IT, "https://example.com:444/it", False),
        (IT, ELSEWHERE, False),
    ],
)
@pytest.mark.parametrize(
    "secret",
    [
        {"headers": {"X-Key": "s3cret"}},
        {"auth": {"as": "key", "header": "X-Key", "key": "s3cret"}},
        {"auth": {"as": "bearer", "token": "s3cret"}},
    ],
)
def test_another_server_that_it_is_sent_on_to_is_only_asked_for_the_address(site, run, asked, to, goes_along, secret):
    """As many downloads are. What else a file says may be what lets one in."""
    site |= {asked: sent_on(to), str(httpx2.URL(asked).join(to)): items(1)}
    assert run(item(url=asked, **secret)).failed == []
    assert [any("s3cret" in value for value in request.headers.values()) for request in site.asked] == [True, goes_along]
    assert site.asked[1].headers["User-Agent"] == site.asked[0].headers["User-Agent"]


@pytest.mark.parametrize(
    ("to", "status", "sent", "failed"),
    [
        ("/moved", 307, b'{"key":"s3cret"}', []),
        # The answer is there, to be asked for without anything.
        (ELSEWHERE, 303, b"", []),
        (ELSEWHERE, 307, None, ["it would be sent on to another server, with what is sent along"]),
    ],
)
def test_what_is_sent_along_does_not_reach_another_server(site, run, to, status, sent, failed):
    site |= {IT: sent_on(to, status), str(httpx2.URL(IT).join(to)): items(1)}
    assert run(item(json={"key": "s3cret"})).failed == failed
    assert [request.content for request in site.asked[1:]] == ([] if sent is None else [sent])


def test_what_another_server_refuses_is_told_as_such(site, run):
    """It may do so as it isn't told what lets one in."""
    site |= {IT: sent_on(ELSEWHERE), ELSEWHERE: 401}
    assert run(item(headers={"X-Key": "s3cret"})).failed == ["HTTP 401 Unauthorized, where it was sent on to"]


def test_a_request_that_is_sent_on_and_on_fails(site, run):
    site[IT] = lambda request: sent_on(IT)
    assert run(item()).failed == ["its server sends it on and on"]


def test_each_combination_of_values_is_asked_for(site, run):
    site[IT] = lambda request: items(int(request.url.params["year"]) * 10 + int(request.url.params["quarter"]))
    each = {"year": [2025, 2026], "quarter": [1, 2]}
    assert run(item(each=each, query={"year": "${asked.year}", "quarter": "${asked.quarter}"})).tables["item"].new == 4


def test_the_rows_of_a_query_are_asked_for(site, load, database, rows):
    listed = {**item(from_="*"), "id": "list", "request": {"url": "https://example.com/list"}}
    price = {"item": {"from": "$asked.id", "link": "item.id"}, "price": number("price")}
    asked = {"url": "https://example.com/${asked.id}", "each": ["select id from item", "where id > 1"], "none_on": [404]}
    prices = {**source({"price": {"from": "$", "key": "item", "columns": price}}, **asked), "id": "prices"}
    sources = load(prices, listed)
    assert (sources.needs("prices"), sources.ordered(["prices", "list"])) == ({"list"}, ["list", "prices"])

    site |= {
        "https://example.com/list": [{"id": 1}, {"id": 2}, {"id": 3}],
        "https://example.com/2": {"price": 20},
        "https://example.com/3": 404,
    }
    assert sources.run("list", database).failed == []
    report = sources.run("prices", database)
    assert (report.failed, report.problems) == ([], ["the source has nothing of it: 3"])
    assert rows("price", "item", "price") == [(2, 20)]


def test_only_what_is_new_can_be_asked_for(site, run, rows):
    """As the table knows what came last."""
    site[IT] = lambda request: items(*[n for n in range(1, 6) if n > int(request.url.params["after"])][:2])
    file = item(each="select coalesce(max(id), 0) as last from item", query={"after": "${asked.last}"})
    file["tables"]["item"]["can_be_empty"] = True
    reports = [run(file) for _ in range(4)]
    assert [(report.failed, report.tables["item"].new) for report in reports] == [([], 2), ([], 2), ([], 1), ([], 0)]
    assert [request.url.params["after"] for request in site.asked] == ["0", "2", "4", "5"]


def test_a_source_that_has_nothing_of_anything_has_failed(site, run):
    site |= {IT: items(1)}
    file = item(none_on=[404])
    file["tables"]["item"]["vanished"] = "delete"
    run(file)
    site[IT] = 404
    report = run(file)
    assert (report.failed, report.tables["item"].gone) == (["the source has nothing of anything it was asked for"], 0)


def test_a_source_asked_too_often_is_waited_for(site, run, waited):
    soon = format_datetime(datetime.now(UTC) + timedelta(seconds=100))
    answers = iter(
        [httpx2.Response(429, headers={"Retry-After": "30"}), httpx2.Response(503, headers={"Retry-After": soon}), 502, items(1)]
    )
    site[IT] = lambda request: next(answers)
    assert run(item()).failed == []
    assert [round(seconds, -1) for seconds in waited] == [40, 100, 60]


@pytest.mark.parametrize(
    ("answer", "told"),
    [(429, "HTTP 429 Too Many Requests, asked 4 times"), (httpx2.ConnectError("no"), "no answer (ConnectError), asked 4 times")],
)
def test_a_source_that_does_not_answer_is_not_asked_for_the_rest(site, run, waited, answer, told):
    def answered(request: httpx2.Request) -> object:
        if isinstance(answer, Exception):
            raise answer
        return answer

    site[IT] = answered
    assert run(item(each={"n": [1, 2, 3, 4, 5]})).failed == [f"{told}: 1, 2, 3", "not asked for any more: 4, 5"]
    assert (len(site.asked), waited) == (12, [60] * 9)


def test_what_a_source_has_no_answer_to_leaves_the_others(site, run, rows):
    """However many there are, as long as it answers in between."""
    site |= {f"{IT}/{n}": 504 if n % 3 else items(n) for n in range(1, 10)}
    report = run(item(url=f"{IT}/${{asked.n}}", each={"n": list(range(1, 10))}))
    assert report.failed == ["HTTP 504 Gateway Timeout, asked 4 times: 1, 2, 4, 5, 7 and 1 more"]
    assert rows("item", "id") == [(3,), (6,), (9,)]


def test_what_cannot_be_asked_for_leaves_the_others(site, run, rows):
    site |= {f"{IT}/{n}": items(n) for n in (1, 3)}
    addresses = [f"{IT}/1", None, "ftp://example.com/2", f"{IT}/3"]
    assert run(item(url="${asked.address}", each={"address": addresses})).failed == [
        "url: there is no asked.address: None",
        "url: it is none that can be asked: ftp://example.com/2",
    ]
    assert rows("item", "id") == [(1,), (3,)]


def test_a_source_that_does_not_let_one_in_is_not_asked_for_the_rest(site, run):
    site[IT] = 401
    file = item(each={"n": [1, 2, 3]}, auth={"as": "bearer", "token": "old"})
    assert run(file).failed == ["HTTP 401 Unauthorized: 1", "not asked for any more: 2, 3"]
    assert len(site.asked) == 1
    # Unless that is how it says that there is nothing.
    file["request"]["none_on"] = [401]
    assert run(file).failed == ["the source has nothing of anything it was asked for"]


def test_a_file_can_say_what_else_is_waited_for(site, run, waited):
    """As some servers have another status for being asked too often, or for an answer that isn't ready."""
    answers = iter([httpx2.Response(403, headers={"Retry-After": "30"}), 202, items(1)])
    site[IT] = lambda request: next(answers)
    assert run(item(wait_on=[403, 202])).failed == []
    assert waited == [35, 60]


def test_a_source_is_not_waited_for_all_day(site, run, waited):
    site[IT] = httpx2.Response(429, headers={"Retry-After": "86400"})
    assert run(item()).failed == ["HTTP 429 Too Many Requests, for another 86405 seconds"]
    assert waited == []


def test_there_is_a_pause_between_two_requests_to_a_server(site, load, database, monkeypatch):
    site |= {f"{IT}/1": 500, f"{IT}/2": {**items(2), "next": f"{IT}/3"}, f"{IT}/3": items(3), "https://example.org/it": items(4)}
    slow = item(url=f"{IT}/${{asked.n}}", each={"n": [1, 2]}, pages={"url": "next"}, pause=5)
    sources = load(slow, {**item(url=f"{IT}/3"), "id": "soon"}, {**item(url="https://example.org/it", pause=60), "id": "elsewhere"})
    paused: list[float] = []
    monkeypatch.setattr("thence.asking.time.sleep", paused.append)
    for source_ in ("it", "soon", "elsewhere"):
        sources.run(source_, database)
    # Before all but the first, also from one source to the next; not where another server is asked.
    assert (len(site.asked), [round(seconds) for seconds in paused]) == (5, [5, 5, 1])


def test_one_that_fails_leaves_the_others(site, run, rows):
    site |= {f"{IT}/1": 500, f"{IT}/2": items(2), f"{IT}/3": "<html>Down for maintenance</html>", f"{IT}/4": {"error": "unknown"}}
    report = run(item(url=f"{IT}/${{asked.n}}", each={"n": [1, 2, 3, 4]}))
    assert report.failed == [
        "HTTP 500 Internal Server Error: 1",
        "its answer is no json (Expecting value: line 1 column 1 (char 0)): <html>Down for maintenance</html>… (3)",
        "nothing for item at items: {'error': 'unknown'} (4)",
    ]
    assert rows("item", "id") == [(2,)]


def test_what_fails_alike_is_told_once(site, run):
    site[IT] = 500
    [failure] = run(item(each={"n": list(range(1, 31))})).failed
    assert failure == "HTTP 500 Internal Server Error: 1, 2, 3, 4, 5 and 25 more"


@pytest.mark.parametrize("answer", [403, httpx2.ReadTimeout("s3cret"), "s", {}])
def test_no_secret_is_told(site, run, monkeypatch, caplog, answer):
    monkeypatch.setenv("KEY", "s3cret")

    def answered(request: httpx2.Request) -> object:
        if isinstance(answer, Exception):
            raise answer
        return answer

    site[IT] = answered
    report = run(item(query={"key": "${env.KEY}"}, headers={"X-Key": "${env.KEY}"}))
    assert len(report.failed) == 1
    assert "s3cret" not in repr(report) + "".join(
        record.getMessage() + repr(record.exc_info) for record in caplog.records if "thence" in record.name
    )


def test_what_a_request_lacks_is_told(site, run):
    assert run(item(headers={"X-Key": "${env.NOT_SET}"})).failed == ["headers: there is no env.NOT_SET"]
    assert run(item(url="example.com/it")).failed == ["url: it is none that can be asked"]
    # A file is only read where the source's own file says so, not where some data does.
    address = "file:///etc/hostname"
    assert run(item(url="${asked.address}", each={"address": [address]})).failed == [f"url: it is none that can be asked: {address}"]
    assert run(item(url="file:items.json")).failed == ["url: it is none of a file, as file:///items.json is"]
    assert site.asked == []


def test_a_file_is_read_as_well(run, rows, tmp_path):
    (tmp_path / "some items.csv").write_text("id;name\n1;Apple\n")
    table = {"item": {"from": "$", "key": "id", "columns": {"id": number("id"), "name": text("name")}}}
    assert run(source(table, {"as": "csv", "delimiter": ";"}, url=f"{tmp_path.as_uri()}/some%20items.csv")).failed == []
    assert rows("item", "id", "name") == [(1, "Apple")]
    assert run(source(table, "csv", url=f"{tmp_path.as_uri()}/none.csv")).failed == ["HTTP 404 Not Found"]
