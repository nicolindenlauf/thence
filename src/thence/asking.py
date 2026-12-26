"""Asks a source: fills in its request, logs in, turns the pages, and waits where it is told to.

What failed is told without what was asked, as a secret may be a part of that: of an address, or of a header. Nor with what a
login answered."""

import math
import os
import time
from collections import defaultdict
from collections.abc import Callable, Generator, Iterator, Mapping
from contextlib import AbstractContextManager, ExitStack
from dataclasses import dataclass, field
from datetime import UTC, datetime
from email.utils import parsedate_to_datetime
from pathlib import Path
from threading import Lock
from typing import Any, cast
from urllib.parse import quote

import httpx2
from lxml import etree

from thence import answers
from thence.adapters import Asks, Known
from thence.expressions import fill
from thence.source import Answer, Ask, Login, Source, auth_settings

# The statuses of a server that can't answer now but may soon, and how often it is asked before giving up.
_LATER = {httpx2.codes.TOO_MANY_REQUESTS, httpx2.codes.BAD_GATEWAY, httpx2.codes.SERVICE_UNAVAILABLE, httpx2.codes.GATEWAY_TIMEOUT}
_TRIES = 4
# How many requests in a row can go without an answer before it isn't asked for anything else.
_UNANSWERED = 3
# The seconds to wait where such a server doesn't say how long, those added where it does, as clocks differ, and the most.
_WAIT, _MARGIN, _LONGEST = 60, 5, 900
# What is raised about an answer that isn't written in what its file says.
_UNREADABLE = (ValueError, LookupError, OSError, EOFError, etree.LxmlError)


class Failed(Exception):
    """What was asked for didn't come. Its text says why (without a secret of the request in it), `shown` what came instead."""

    def __init__(self, why: str, shown: str = "") -> None:
        super().__init__(why)
        self.shown = shown


class Unreachable(Failed):
    """Nor would anything else: the source doesn't answer any more, it doesn't let anyone in, or it is another run's turn."""


class _Unread(Failed):
    """An answer that isn't what its file says."""


class _NoMore(Exception):
    """There is no other page."""


@dataclass
class Server:
    """A server, as all runs of a process know it: it is asked for one thing at a time."""

    asking: Lock = field(default_factory=Lock)
    # When it was last asked (time.monotonic).
    asked_at: float = -math.inf


# By their names.
Servers = defaultdict[str, Server]


@dataclass(frozen=True)
class _Change:
    """What a page is asked for with, other than the first: an address of its own, and what changes in what is sent."""

    address: httpx2.URL | None = None
    query: Mapping[str, object] = field(default_factory=dict)
    json: Mapping[str, object] = field(default_factory=dict)


class Asker:
    """Asks a source during one run: it is let in once, and keeps the pause between two requests to a server, also after those of
    other runs."""

    def __init__(
        self,
        source: Source,
        run: Mapping[str, object],
        user_agent: str,
        wait: Callable[[float], object],
        servers: Servers,
        known: Known,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._request, self._reading = source.request, source.answer
        # The app's own ways to ask, and those that this run has opened.
        self._adapters, self._open, self._opened = known.asks, ExitStack(), dict[str, Asks]()
        # What requests are filled in with, besides what is asked for.
        self._known: dict[str, object] = {"run": run, "env": dict(os.environ)}
        # What the logins answered that still count, by the login's place in the file.
        self._logins: dict[int, object] = {}
        # What lets requests in, by what the file says of it.
        self._ways_in, self._auths = known.auths, dict[str, httpx2.Auth]()
        self._later = _LATER | {*source.request.wait_on}
        self._wait, self._unanswered = wait, 0
        self._client = httpx2.Client(headers={"User-Agent": user_agent}, timeout=source.request.timeout, transport=transport)
        self._servers = servers

    def close(self) -> None:
        self._client.close()
        self._open.close()

    def answer(self, asked: Mapping[str, object]) -> object | None:
        """The answer for one of what the source is asked for, or None where the source has none. One that comes in pages is a list
        of them, or of what is in them, where each is a list itself."""
        pages = list(self._pages(asked))
        if not pages or self._request.pages is None:
            return pages[0] if pages else None
        return [each for page in pages for each in (page if isinstance(page, list) else [page])]

    def _pages(self, asked: Mapping[str, object]) -> Iterator[object]:
        change, number = _Change(), 1
        seen = {repr(change)}
        while True:
            response = self._let_in(self._request, asked, change)
            if response is None or response.status_code in self._request.none_on:
                return
            if response.status_code == httpx2.codes.UNAUTHORIZED:
                raise Unreachable(_status(response))
            try:
                page = _read(response, self._reading)
            except _Unread as error:
                raise Failed(str(error), f"{' '.join(response.text[:80].split())}…") from error.__cause__
            yield page
            number += 1
            if (change := self._following(page, response, asked, number)) is None:
                return
            if repr(change) in seen:
                raise Failed("its pages go round in circles")
            seen.add(repr(change))

    def _following(self, page: object, response: httpx2.Response, asked: Mapping[str, object], number: int) -> _Change | None:
        """How the page after one is asked for, if there is one."""
        pages = self._request.pages
        if pages is None:
            return None
        known = {**self._known, "asked": asked, "page": number, "links": response.links, "headers": dict(response.headers)}

        def found(text: str) -> object:
            value = self._reading.expression(text).value(page, known)
            if isinstance(value, list):
                value = value[0] if len(value) == 1 else value or None
            if value is None or value is False or value == "":
                raise _NoMore
            return value

        def filled(given: object) -> Any:
            if isinstance(given, dict):
                return {name: filled(each) for name, each in given.items()}
            return [filled(each) for each in given] if isinstance(given, list) else found(given) if isinstance(given, str) else given

        try:
            if pages.while_ is not None and not found(pages.while_):
                return None
            address = None if pages.url is None else response.url.join(str(found(pages.url)))
            change = _Change(address, filled(pages.query), filled(pages.json_))
        except _NoMore:
            return None
        # It is asked with the same headers, which may be what lets one in.
        if address is not None and _is_elsewhere(address, response.url):
            raise Failed("its next page is on another server")
        return change

    def _let_in(self, ask: Ask, asked: Mapping[str, object], change: _Change) -> httpx2.Response | None:
        """The answer to a request, made after its login, if it has one, and that again where it no longer counts. None: there is
        nothing."""
        known = {**self._known, "asked": asked}
        if not isinstance(login := ask.auth, Login):
            return self._send(ask, known, change)
        place = id(login)
        for _ in range(2):
            if place not in self._logins:
                try:
                    let_in = self._let_in(login, asked, _Change())
                    self._logins[place] = None if let_in is None else _read(let_in, login.answer)
                except Failed as error:
                    raise Unreachable(f"the login failed: {error}") from error.__cause__
            response = self._send(ask, {**known, "login": self._logins[place]}, change)
            if response is None or response.status_code != httpx2.codes.UNAUTHORIZED:
                return response
            del self._logins[place]
        raise Unreachable(f"{_status(response)}, right after logging in")

    def _send(self, ask: Ask, known: Mapping[str, object], change: _Change) -> httpx2.Response | None:
        for left in reversed(range(_TRIES)):
            # Made anew each time, as what lets it in may only count for a while, or once.
            request = self._filled(ask, known, change)
            if ask.by is None and request.url.scheme == "file":
                return _file(request)
            try:
                response = self._signed(ask, request, known)
            except httpx2.TransportError as error:
                why, seconds = f"no answer ({type(error).__name__})", _WAIT
            except httpx2.RequestError as error:
                raise Failed(type(error).__name__) from None
            else:
                if response is None or response.status_code not in self._later:
                    self._unanswered = 0
                    return response
                why, seconds = _status(response), _seconds_to_wait(response)
            if seconds > _LONGEST:
                raise Unreachable(f"{why}, for another {seconds:.0f} seconds")
            if left > 0:
                self._wait(seconds)
        # It may be only this that it has no answer to.
        self._unanswered += 1
        raise (Unreachable if self._unanswered == _UNANSWERED else Failed)(f"{why}, asked {_TRIES} times")

    def _signed(self, ask: Ask, request: httpx2.Request, known: Mapping[str, object]) -> httpx2.Response | None:
        """The answer to a request with what lets it in, which may take others, before or after. Where a server can't answer one of
        them now, that is the answer."""
        given = self._fill("with", ask.with_, known)
        flow = self._auth(ask, known).sync_auth_flow(request)
        response: httpx2.Response | None = None
        while (following := _step(flow, response)) is not None:
            response = self._asked(following, ask.by, given)
            if response is None or response.status_code in self._later:
                flow.close()
                break
        return response

    def _auth(self, ask: Ask, known: Mapping[str, object]) -> httpx2.Auth:
        """What lets a request in: the same as long as its file says the same of it, as it may keep what a server has told it."""
        if ask.auth is None or isinstance(ask.auth, Login):
            return httpx2.Auth()
        settings = self._fill("auth", auth_settings(ask.auth), known)
        its = f"{ask.auth.as_} {settings!r}"
        if its not in self._auths:
            try:
                self._auths[its] = self._ways_in[ask.auth.as_].make(**settings)
            except Failed as error:
                raise Unreachable(str(error)) from error.__cause__
            except Exception as error:
                # Its text may have a secret in it.
                raise Unreachable(f"auth: {type(error).__name__}") from error
        return self._auths[its]

    def _asked(self, request: httpx2.Request, by: str | None, given: Mapping[str, object]) -> httpx2.Response | None:
        """The answer to a request, asked for once the last one to its server is long enough ago."""
        server = self._servers[request.url.host]
        with server.asking:
            left = self._request.pause - (time.monotonic() - server.asked_at)
            if left > 0:
                time.sleep(left)
            try:
                return self._sent(request) if by is None else self._by(by, request, given)
            finally:
                server.asked_at = time.monotonic()

    def _sent(self, request: httpx2.Request) -> httpx2.Response:
        """The answer to a request, wherever its server sends it on to. Another server is only asked for the address: what else the
        file says may be what lets one in."""
        response, before = self._client.send(request), list[httpx2.Response]()
        while (following := response.next_request) is not None:
            before.append(response)
            if len(before) > self._client.max_redirects:
                raise Failed("its server sends it on and on")
            if _is_elsewhere(following.url, response.url):
                if following.read():
                    raise Failed("it would be sent on to another server, with what is sent along")
                following = self._client.build_request(following.method, following.url)
            response = self._client.send(following)
        response.history = before
        return response

    def _by(self, name: str, request: httpx2.Request, given: Mapping[str, object]) -> httpx2.Response | None:
        """What one of the app's own ways to ask answers."""
        try:
            if name not in self._opened:
                adapter = self._adapters[name]
                # It stays open as long as the run, e.g. a browser.
                self._opened[name] = self._open.enter_context(adapter) if isinstance(adapter, AbstractContextManager) else adapter
            answer = self._opened[name](request, **given)
        # What sends requests as this does is asked again where this is.
        except Failed, httpx2.TransportError:
            raise
        except Exception as error:
            # Its text may have a secret of the request in it.
            raise Failed(f"{name}: {type(error).__name__}") from error
        match answer:
            case None:
                return None
            case str():
                response = httpx2.Response(200, text=answer)
            case bytes():
                response = httpx2.Response(200, content=answer)
            case httpx2.Response():
                response = answer
            case _:
                raise Failed(f"{name}: it gave a {type(answer).__name__}, which is no answer")
        response.request = request
        return response

    def _fill(self, name: str, given: object, known: Mapping[str, object], escape: Callable[[str], str] = str) -> Any:
        """Something of a request with what is known filled in."""
        try:
            return fill(given, known, escape)
        except ValueError as error:
            raise Failed(f"{name}: {error}") from None

    def _filled(self, ask: Ask, known: Mapping[str, object], change: _Change) -> httpx2.Request:
        def filled(name: str, given: object, escape: Callable[[str], str] = str) -> Any:
            return self._fill(name, given, known, escape)

        address, query = change.address, change.query
        # A page's address of its own has its parameters in it.
        if address is None:
            query = {**filled("query", ask.query), **query}
            try:
                address = httpx2.URL(filled("url", ask.url, lambda part: quote(part, safe="")))
            except httpx2.InvalidURL, TypeError:
                raise Failed("url: it is none") from None
        if added := {name: value for name, value in query.items() if value is not None}:
            address = address.copy_merge_params(cast(dict[str, str], added))
        # Only where its file says so: an address that came from another source must not reach what is here.
        if address.scheme == "file" and ask.url.startswith("file:"):
            return httpx2.Request("GET", address)
        if ask.by is None and address.scheme not in ("http", "https"):
            raise Failed("url: it is none that can be asked")
        body = filled("json", ask.json_)
        sent = {
            "json": _merged(body, change.json) if change.json else body,
            "data": filled("form", ask.form),
            "content": filled("text", ask.text),
        }
        return self._client.build_request(
            ask.method or ("GET" if all(body is None for body in sent.values()) else "POST"),
            address,
            headers={name: str(value) for name, value in filled("headers", ask.headers).items()},
            **{name: body for name, body in sent.items() if body is not None},
        )


def _step(flow: Generator[httpx2.Request, httpx2.Response], response: httpx2.Response | None) -> httpx2.Request | None:
    """The next request that being let in takes, after the answer to the one before. None: that was the last."""
    try:
        return next(flow) if response is None else flow.send(response)
    except StopIteration:
        return None
    except Failed:
        raise
    except Exception as error:
        # Its text may have a secret in it.
        raise Failed(f"auth: {type(error).__name__}") from error


def _merged(sent: object, change: object) -> Any:
    """What is sent along, with some of it changed."""
    if not isinstance(sent, Mapping) or not isinstance(change, Mapping):
        return change
    return {**sent, **{name: _merged(sent.get(name), each) for name, each in change.items()}}


def _is_elsewhere(address: httpx2.URL, before: httpx2.URL) -> bool:
    """Whether an address is on another server than the one before it. The same one, only encrypted now, is not."""
    return address.netloc != before.netloc or address.scheme not in (before.scheme, "https")


def _file(request: httpx2.Request) -> httpx2.Response:
    """A file, as a server would answer with it."""
    try:
        path = Path.from_uri(str(request.url))
    except ValueError:
        raise Failed("url: it is none of a file, as file:///items.json is") from None
    return httpx2.Response(200, content=path.read_bytes(), request=request) if path.is_file() else httpx2.Response(404, request=request)


def _read(response: httpx2.Response, answer: Answer) -> object:
    if not response.is_success:
        raise Failed(_status(response))
    try:
        return answers.read(response.content, response.charset_encoding, answer)
    except _UNREADABLE as error:
        raise _Unread(_unread(answer, error)) from None
    # It may be a mistake in what reads it.
    except Exception as error:
        raise _Unread(_unread(answer, error)) from error


def _unread(answer: Answer, error: Exception) -> str:
    return f"its answer is no {answer.as_} ({str(error).partition('\n')[0] or type(error).__name__})"


def _status(response: httpx2.Response) -> str:
    # Another server than the one asked may refuse it as it lacks what lets one in (see Asker._sent).
    sent_on = ", where it was sent on to" if response.history else ""
    return f"HTTP {response.status_code} {response.reason_phrase}".strip() + sent_on


def _seconds_to_wait(response: httpx2.Response) -> float:
    given = response.headers.get("Retry-After", "")
    if given.isdigit():
        return int(given) + _MARGIN
    try:
        return max((parsedate_to_datetime(given) - datetime.now(UTC)).total_seconds(), 0) + _MARGIN
    except ValueError:
        return _WAIT
