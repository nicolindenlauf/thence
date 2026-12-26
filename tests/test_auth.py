"""How a request is let in: with a key, a token, a name and a password, a login before it, or in an app's own way."""

import re
from collections.abc import Callable, Generator
from hashlib import sha256
from typing import Any

import httpx2
import pytest

from conftest import IT, item, items, source, text
from thence import Auth, Failed

NAME_AND_PASSWORD = {"name": "me", "password": "${env.SECRET}"}


@pytest.fixture(autouse=True)
def secret(monkeypatch) -> str:
    monkeypatch.setenv("SECRET", "s3:cr&t")
    return "s3:cr&t"


@pytest.mark.parametrize(
    ("auth", "header", "query"),
    [
        ({"as": "key", "header": "X-Api-Key", "key": "${env.SECRET}"}, ("X-Api-Key", "s3:cr&t"), None),
        ({"as": "key", "query": "key", "key": "${env.SECRET}"}, None, ("key", "s3:cr&t")),
        ({"as": "bearer", "token": "${env.SECRET}"}, ("Authorization", "Bearer s3:cr&t"), None),
        ({"as": "basic", **NAME_AND_PASSWORD}, ("Authorization", "Basic bWU6czM6Y3ImdA=="), None),
    ],
)
def test_it_is_sent_with_every_request(site, run, auth, header, query):
    """Also for a page whose address the source gives, which doesn't have the key in it."""
    site |= {IT: items(1, next="/it?page=2"), f"{IT}?page=2": items(2), f"{IT}?key=s3%3Acr%26t": items(1, next="/it?page=2")}
    site[f"{IT}?page=2&key=s3%3Acr%26t"] = items(2)
    assert run(item(auth=auth, pages={"url": "next"})).failed == []
    assert len(site.asked) == 2
    for asked in site.asked:
        assert header is None or asked.headers[header[0]] == header[1]
        assert query is None or asked.url.params[query[0]] == query[1]


def test_a_password_is_proven_without_being_sent(site, run, secret):
    """The server says what to prove it with: once, as long as that counts."""
    counted = []

    def answer(request: httpx2.Request) -> httpx2.Response:
        given = dict(re.findall(r'(\w+)="?([^",]+)', request.headers.get("Authorization", "")))
        if not given:
            return httpx2.Response(401, headers={"WWW-Authenticate": 'Digest realm="shop", nonce="n1", qop="auth", algorithm=SHA-256'})
        hashed = [sha256(part.encode()).hexdigest() for part in (f"me:shop:{secret}", f"GET:{request.url.raw_path.decode()}")]
        proof = ":".join([hashed[0], "n1", given["nc"], given["cnonce"], "auth", hashed[1]])
        assert given["response"] == sha256(proof.encode()).hexdigest()
        counted.append(given["nc"])
        return httpx2.Response(200, json=items(len(counted)))

    site[IT] = answer
    report = run(item(auth={"as": "digest", **NAME_AND_PASSWORD}, each={"n": [1, 2]}))
    assert (report.failed, report.tables["item"].new) == ([], 2)
    assert (len(site.asked), counted) == (3, ["00000001", "00000002"])


def test_a_login_lets_the_others_in(site, run):
    tokens = iter(["first", "second"])
    counts = {"first": 1, "second": 9}

    def answer(request: httpx2.Request) -> object:
        token = request.headers["Authorization"].removeprefix("Bearer ")
        counts[token] -= 1
        return items(counts[token]) if counts[token] >= 0 else 401

    site["https://example.com/token"] = lambda request: {"access_token": next(tokens)}
    site[IT] = answer
    login = {
        "as": "login",
        "url": "https://example.com/token",
        "form": {"grant_type": "client_credentials", "client_secret": "${env.SECRET}"},
        "answer": "json",
    }
    report = run(item(auth=login, headers={"Authorization": "Bearer ${login.access_token}"}, each={"n": [1, 2, 3]}))
    # The first token only counts once: another is asked for, and the request made again.
    assert (report.failed, report.tables["item"].new) == ([], 3)
    assert [address.rpartition("/")[2] for address in site.addresses] == ["token", "it", "it", "token", "it", "it"]
    assert site.asked[0].content == b"grant_type=client_credentials&client_secret=s3%3Acr%26t"


def test_the_cookies_of_a_login_are_sent(site, run):
    site["https://example.com/login"] = httpx2.Response(200, headers={"Set-Cookie": "session=abc"}, text="Welcome")
    site[IT] = lambda request: items(1) if request.headers.get("Cookie") == "session=abc" else 403
    login = {"as": "login", "url": "https://example.com/login", "json": {"user": "me"}, "answer": "text"}
    assert run(item(auth=login)).failed == []


def test_a_login_can_have_to_be_let_in_too(site, run):
    """With a name and a password, or by another login; each request knows what the login right before it answered."""
    site["https://example.com/session"] = lambda request: {"session": request.headers["Authorization"].partition(" ")[0]}
    site["https://example.com/token"] = lambda request: {"token": request.url.params["of"] + " token"}
    site[IT] = lambda request: items(1) if request.headers["X-Token"] == "Basic token" else 403
    session = {"as": "login", "url": "https://example.com/session", "auth": {"as": "basic", **NAME_AND_PASSWORD}, "answer": "json"}
    token = {"as": "login", "url": "https://example.com/token", "query": {"of": "${login.session}"}, "auth": session, "answer": "json"}
    assert run(item(auth=token, headers={"X-Token": "${login.token}"}, each={"n": [1, 2]})).failed == []
    assert [address.rpartition("/")[2] for address in site.addresses] == ["session", "token?of=Basic", "it", "it"]


@pytest.mark.parametrize(
    ("answer", "told"),
    [
        (403, "the login failed: HTTP 403 Forbidden"),
        ({"access_token": "t"}, "HTTP 401 Unauthorized, right after logging in"),
        # Not with what it answered, which may be what lets one in.
        ("token=s3cret", "the login failed: its answer is no json (Expecting value: line 1 column 1 (char 0))"),
    ],
)
def test_a_login_that_fails_is_told(site, run, answer, told):
    site |= {"https://example.com/token": answer, IT: 401}
    login = {"as": "login", "url": "https://example.com/token", "answer": "json"}
    assert run(item(auth=login, headers={"Authorization": "${login.access_token}"})).failed == [told]


def test_a_login_can_be_asked_for_in_an_apps_own_way(site, run, rows):
    site[IT] = lambda request: {"id": 1, "name": request.headers["Authorization"]}
    login = {"as": "login", "url": "https://example.com/login", "by": "browser", "answer": "json"}
    table = {"item": {"from": "$", "key": "name", "columns": {"name": text("name")}}}
    file = source(table, headers={"Authorization": "Bearer ${login.token}"}, auth=login)
    assert run(file, adapters={"browser": lambda request: '{"token": "t0ken"}'}).failed == []
    assert rows("item", "name") == [("Bearer t0ken",)]


class Token(httpx2.Auth):
    """As httpx2 describes one: it asks for a token first, and for another where that no longer counts."""

    def __init__(self, shop: str, secret: str) -> None:
        self._shop, self._secret, self._token = shop, secret, None

    def auth_flow(self, request: httpx2.Request) -> Generator[httpx2.Request, httpx2.Response]:
        for _ in range(2):
            if self._token is None:
                answer = yield httpx2.Request("POST", f"https://example.com/{self._shop}/token", data={"secret": self._secret})
                self._token = answer.json()["token"]
            request.headers["X-Token"] = self._token
            response = yield request
            if response.status_code != httpx2.codes.UNAUTHORIZED:
                return
            self._token = None


def test_an_app_can_have_its_own_way(site, run):
    """Anything made for httpx2: made once, so that it can keep what a server has told it, and asked with as everything else is."""
    made: list[str] = []
    tokens = iter([httpx2.Response(429, headers={"Retry-After": "7"}), {"token": "t1"}, {"token": "t2"}])
    site["https://example.com/eu/token"] = lambda request: next(tokens)
    site[IT] = lambda request: (
        items(int(request.url.params["n"])) if (request.headers["X-Token"], request.url.params["n"]) in {("t1", "1"), ("t2", "2")} else 401
    )

    def make(shop: str, secret: str) -> Token:
        made.append(secret)
        return Token(shop, secret)

    auth = {"as": "shop", "with": {"shop": "eu", "secret": "${env.SECRET}"}}
    report = run(item(auth=auth, each={"n": [1, 2]}, query={"n": "${asked.n}"}), adapters={"shop": Auth(make)})
    assert (report.failed, report.tables["item"].new, made) == ([], 2, ["s3:cr&t"])
    assert [address.rpartition("/")[2] for address in site.addresses] == ["token", "token", "it?n=1", "it?n=2", "token", "it?n=2"]


def test_a_request_is_signed_anew_each_time_it_is_made(site, run):
    """As a signature only counts for a while, or once."""
    signed = iter(["one", "two"])
    answers = iter([503, items(1)])
    site[IT] = lambda request: next(answers)

    def sign(request: httpx2.Request) -> httpx2.Request:
        request.headers["X-Signature"] = next(signed)
        return request

    assert run(item(auth={"as": "signed"}), adapters={"signed": Auth(lambda: httpx2.FunctionAuth(sign))}).failed == []
    assert [request.headers["X-Signature"] for request in site.asked] == ["one", "two"]


def test_it_can_differ_from_one_that_is_asked_for_to_the_next(site, run):
    site[IT] = items(1)
    assert run(item(auth={"as": "bearer", "token": "${asked.token}"}, each={"token": ["a", "b"]})).failed == []
    assert [request.headers["Authorization"] for request in site.asked] == ["Bearer a", "Bearer b"]


def _failing(error: Exception) -> Callable[[httpx2.Request], httpx2.Request]:
    def fail(request: httpx2.Request) -> httpx2.Request:
        raise error

    return fail


@pytest.mark.parametrize(
    ("make", "told"),
    [
        (lambda: httpx2.FunctionAuth(_failing(KeyError("s3cret"))), "auth: KeyError"),
        (lambda: httpx2.FunctionAuth(_failing(Failed("the key is too old"))), "the key is too old"),
        (lambda: _failing(KeyError("s3cret"))(httpx2.Request("GET", IT)), "auth: KeyError"),
        (lambda: _failing(Failed("there is no key"))(httpx2.Request("GET", IT)), "there is no key"),
    ],
)
def test_what_it_fails_with_is_told_without_the_secret(site, run, make, told):
    assert run(item(auth={"as": "shop"}), adapters={"shop": Auth(make)}).failed == [told]
    assert run(item(auth={"as": "bearer", "token": "${env.NOT_SET}"})).failed == ["auth: there is no env.NOT_SET"]
    assert site.asked == []


@pytest.mark.parametrize(
    ("auth", "told"),
    [
        ({"as": "basic", "name": "me"}, "request.auth.password: it is missing"),
        ({"as": "bearer", "token": "${env.}"}, "request.auth.token: 'env.' is no JSONata"),
        ({"as": "key", "key": "k"}, "request.auth: either `header` or `query` has to say where the key is sent"),
        (
            {"as": "key", "key": "k", "header": "A", "query": "a"},
            "request.auth: either `header` or `query` has to say where the key is sent",
        ),
        ({"as": "login", "url": "https://example.com"}, "request.auth.answer: it is missing"),
        ({"as": "login", "url": "${}", "answer": "json"}, "request.auth.url: '' is no JSONata"),
        ({"as": "login", "url": "a", "answer": "json", "by": "phone"}, "request.auth.by: 'phone' is none of the adapters"),
        ({"as": "store"}, "request.auth: 'store' is none of key, bearer, basic, digest, login, shop"),
        ({"as": "shop"}, "request.auth.with: missing a required argument: 'key'"),
        ({"as": "shop", "with": {"key": "${env.}"}}, "request.auth.with: 'env.' is no JSONata"),
        ({"as": "shop", "key": "k"}, "request.auth.key: there is nothing of this name"),
        ({}, "request.auth.as: it is missing"),
    ],
)
def test_a_mistake_is_told_with_its_place(load, auth: dict[str, Any], told):
    with pytest.raises(ValueError, match=f"^0.json: {re.escape(told)}"):
        load(item(auth=auth), adapters={"shop": Auth(lambda key: httpx2.Auth())})
