"""The sources of a folder, a JSON file each (which can have comments), and what an app does with them: run one by its id."""

import json
import logging
import re
from collections.abc import Generator, Iterable, Iterator, Mapping
from contextlib import closing, contextmanager
from datetime import datetime
from graphlib import TopologicalSorter
from importlib.metadata import version
from pathlib import Path
from queue import SimpleQueue
from threading import Semaphore, Thread
from zoneinfo import ZoneInfo

import httpx2
import sqlalchemy as sa
from pydantic import ValidationError

from thence.adapters import Adapter, Known
from thence.asking import Asker, Server, Servers
from thence.database import Database, minding_links
from thence.locks import kind_of_locks, locks
from thence.run import Count, Report, Run
from thence.runs import RUNS, State, Turn, states
from thence.shapes import Shape, linked, shapes
from thence.source import Column, Link, Records, Source, described

logger = logging.getLogger(__name__)

# How many sources run side by side at most, where nothing else is said: an engine has connections for 15, if its app hasn't said
# otherwise either.
AT_ONCE = 10


class Sources(Mapping[str, Source]):
    """The sources of a folder, by their ids. Every mistake in their files is told at once (ValueError), before anything runs.

    `user_agent` is what they are asked as, `zone` the time zone that a run's date and time are in. `adapters` are the app's own
    ways to ask, to read an answer (`Reader`) and what columns can hold (`Format`), by the names that the files have for them.
    `transport` is what sends the requests, where it isn't the network (e.g. in tests: httpx2.MockTransport)."""

    def __init__(
        self,
        folder: str | Path,
        *,
        user_agent: str = f"thence/{version('thence')}",
        zone: str = "UTC",
        adapters: Mapping[str, Adapter] | None = None,
        transport: httpx2.BaseTransport | None = None,
    ) -> None:
        self._user_agent, self._zone, self._transport = user_agent, ZoneInfo(zone), transport
        self._known = Known(adapters or {})
        self._sources = _read(Path(folder), self._known)
        self._shapes = shapes(self._sources.values())
        if RUNS.name in self._shapes:
            raise ValueError(f"{RUNS.name} is where the runs are kept, so no source can write to it")
        # The tables that each fills, and those of these sources that it reads: those it is linked to, and those its query names
        # (see Request.each).
        self._fills = {id_: {filling.table for filling in source.fillings()} for id_, source in self._sources.items()}
        self._reads = {id_: self._read_by(source) for id_, source in self._sources.items()}
        self.ordered(self._sources)
        # Several sources may be on one.
        self._servers = Servers(Server)

    def __getitem__(self, id_: str) -> Source:
        return self._sources[id_]

    def __iter__(self) -> Iterator[str]:
        return iter(self._sources)

    def __len__(self) -> int:
        return len(self._sources)

    @property
    def tables(self) -> Mapping[str, Shape]:
        """The tables that the files describe together, by their names: e.g. to make an app's models of them."""
        return self._shapes

    def schema(self) -> dict[str, object]:
        """The JSON schema of a source's file, for editors: with the names of the app's own adapters."""
        return described(self._known)

    def _read_by(self, source: Source) -> list[str]:
        tables = {linked(link)[0] for filling in source.fillings() for link in _links(filling.rows.columns)}
        query = source.request.query_of_each or ""
        return [name for name in self._shapes if name in tables or _is_read(name, query)]

    def needs(self, id_: str) -> frozenset[str]:
        """The sources that fill the tables a source reads."""
        return frozenset(needed for name in self._reads[id_] for needed in self._shapes[name].filled_by) - {id_}

    def _needed(self, id_: str) -> set[str]:
        """The sources that one needs, and all that those need."""
        return {needed for direct in self.needs(id_) for needed in (direct, *self._needed(direct))}

    def ordered(self, ids: Iterable[str]) -> list[str]:
        """Some sources, each after those of them that it needs."""
        ids = list(ids)
        found: list[str] = []

        def add(id_: str, waiting: tuple[str, ...]) -> None:
            if id_ in waiting:
                raise ValueError(f"{' needs '.join([*waiting[waiting.index(id_) :], id_])}: none of them can be first")
            for needed in sorted(self.needs(id_)):
                add(needed, (*waiting, id_))
            if id_ not in found:
                found.append(id_)

        for id_ in ids:
            add(id_, ())
        return [id_ for id_ in found if id_ in ids]

    def prepare(self, database: str | sa.URL | sa.Engine) -> None:
        """Makes the tables of all sources where there are none yet, and adds what they lack, as a run does with its own: so that
        an app can read them before anything was fetched."""
        with self._tables(database) as (_, tables):
            tables.make([RUNS.name, *self._shapes])

    def run(self, id_: str, database: str | sa.URL | sa.Engine) -> Report | None:
        """Runs a source: asks for what its file says, and writes it to its tables in a database, which are made where there are
        none yet. While the source still runs, another run of it is dropped: None. It waits for others that would get in its way
        (see State.waits_for)."""
        source = self._sources[id_]
        with self._tables(database) as (connection, tables), minding_links(connection):
            turn = Turn(id_, connection, tables)
            if not turn.comes(self._fills[id_], self._reads[id_]):
                logger.info("%s: it still runs, so this run is dropped", id_)
                return None
            if lacking := turn.lacks(self.needs(id_)):
                why = f"it needs {' and '.join(lacking)}, which {'has' if len(lacking) == 1 else 'have'} not completed yet"
                report = self._without_any(id_, why)
            else:
                now = datetime.now(self._zone)
                run = {"id": id_, "date": now.date().isoformat(), "time": now.isoformat()}
                asker = Asker(source, run, self._user_agent, turn.wait, self._servers, self._known, self._transport)
                try:
                    with closing(asker):
                        report = Run(source, self._reads[id_], connection, tables, asker, run, turn.is_at, self._known).run()
                except Exception as error:
                    turn.ends(self._broken_off(id_, error))
                    raise
            turn.ends(report)
            return report

    def _without_any(self, id_: str, why: str) -> Report:
        """What a run found that didn't ask for anything, or isn't known to."""
        return Report({table: Count() for table in self._fills[id_]}, [why])

    def _broken_off(self, id_: str, error: Exception) -> Report:
        return self._without_any(id_, f"its run broke off ({type(error).__name__})")

    def run_all(
        self, ids: Iterable[str], database: str | sa.URL | sa.Engine, at_once: int = AT_ONCE
    ) -> Iterator[tuple[str, Report | None]]:
        """Runs several sources side by side, each after those of them that it needs, and gives each with its report as soon as it is
        over. No more than `at_once`, as each holds a connection to the database while it runs. Into a database that only one can
        write to at once, they run one after the other."""
        if at_once < 1:
            raise ValueError(f"at_once: with {at_once}, none can run")
        ids, engine = list(dict.fromkeys(ids)), _engine(database)
        if kind_of_locks(engine.dialect.name).side_by_side:
            return self._side_by_side(ids, engine, at_once)
        return ((id_, self._run_beside_others(id_, engine)) for id_ in self.ordered(ids))

    def _side_by_side(self, ids: list[str], engine: sa.Engine, at_once: int) -> Iterator[tuple[str, Report | None]]:
        over: SimpleQueue[tuple[str, Report | None]] = SimpleQueue()
        free = Semaphore(at_once)

        def run(id_: str) -> None:
            with free:
                report = self._run_beside_others(id_, engine)
            over.put((id_, report))

        order = TopologicalSorter({id_: self._needed(id_).intersection(ids) for id_ in ids})
        order.prepare()
        while order.is_active():
            for id_ in order.get_ready():
                # They don't keep the process from ending, as their locks go with it.
                Thread(target=run, args=(id_,), name=id_, daemon=True).start()
            id_, report = over.get()
            order.done(id_)
            yield id_, report

    def _run_beside_others(self, id_: str, engine: sa.Engine) -> Report | None:
        """A run that leaves the others alone, whatever breaks it off."""
        try:
            return self.run(id_, engine)
        except Exception as error:
            logger.exception("%s: its run broke off", id_)
            return self._broken_off(id_, error)

    def states(self, database: str | sa.URL | sa.Engine) -> dict[str, State]:
        """How each source is doing, by its id: whether it runs and how far it is, and what its last run found."""
        with _connected(database) as connection, locks(connection) as held:
            return states(connection, held, {id_: self._in_the_way_of(id_) for id_ in self._sources})

    def _in_the_way_of(self, id_: str) -> set[str]:
        """The sources that don't run at once with one: those that fill a table which it fills or reads, or read one it fills."""
        fills, reads = self._fills[id_], self._reads[id_]
        return {
            other
            for other in self._sources
            if other != id_ and (not self._fills[other].isdisjoint({*fills, *reads}) or not fills.isdisjoint(self._reads[other]))
        }

    @contextmanager
    def _tables(self, database: str | sa.URL | sa.Engine) -> Generator[tuple[sa.Connection, Database]]:
        with _connected(database) as connection, locks(connection) as held:
            yield connection, Database(connection, {**self._shapes, RUNS.name: RUNS}, self._known, held)


@contextmanager
def _connected(database: str | sa.URL | sa.Engine) -> Generator[sa.Connection]:
    with _engine(database).connect() as connection:
        yield connection


def _engine(database: str | sa.URL | sa.Engine) -> sa.Engine:
    """What connects to a database. A mistake in its address is told here, before anything runs."""
    if isinstance(database, sa.Engine):
        return database
    address = sa.make_url(database)
    # That it is of another kind comes first: no driver would help.
    kind_of_locks(address.get_backend_name())
    try:
        return sa.create_engine(address, poolclass=sa.NullPool)
    except ImportError as error:
        raise ValueError(f"the driver for {address.drivername} can't be loaded ({error})") from error


def _is_read(table: str, query: str) -> bool:
    """Whether a query names a table where SQL has them: after `join`, or in the list after `from`."""
    name = r"\.".join(rf"[\"`\[]?{re.escape(part)}[\"`\]]?" for part in table.split("."))
    others = r"(?:[\w.\"`\[\]]+(?:\s+(?:as\s+)?\w+)?\s*,\s*)*"
    return re.search(rf"\b(?:from\s+{others}|join\s+){name}(?![\w.])", query, re.IGNORECASE) is not None


def _links(columns: Mapping[str, Column]) -> Iterator[Link]:
    for column in columns.values():
        if isinstance(column, Link):
            yield column
        elif isinstance(column, Records):
            yield from _links(column.columns)


def _read(folder: Path, known: Known) -> dict[str, Source]:
    if not folder.is_dir():
        raise ValueError(f"there is no folder {folder}")
    found: dict[str, Source] = {}
    mistakes = []
    for path in sorted(each for each in folder.iterdir() if each.suffix in _FILES):
        try:
            written = without_comments(path.read_text(encoding="utf-8-sig"))
            source = Source.model_validate(json.loads(written, object_pairs_hook=_each_once), context=known)
        except _Twice as error:
            mistakes.append(f"{path.name}: {error}")
            continue
        except (json.JSONDecodeError, UnicodeDecodeError) as error:
            mistakes.append(f"{path.name}: it is no JSON ({error})")
            continue
        except ValidationError as error:
            mistakes += [
                f"{path.name}: {mistake}"
                for each in error.errors()
                for mistake in _told(each["loc"], _WORDS.get(each["type"], each["msg"]))
            ]
            continue
        if source.id in found:
            mistakes.append(f"{path.name}: another file has the id {source.id} too")
        found[source.id] = source
    if mistakes:
        raise ValueError("\n".join(mistakes))
    return found


# JSON, and JSON with comments (jsonc.org).
_FILES = (".json", ".jsonc")
# A text, which may have what looks like a comment in it, or a comment.
_TEXT_OR_COMMENT = re.compile(r'("(?:[^"\\]|\\.)*")|//[^\n]*|/\*.*?\*/', re.DOTALL)


def without_comments(written: str) -> str:
    """JSON with comments as JSON: with spaces in their place, so that a mistake is still told where it is."""
    return _TEXT_OR_COMMENT.sub(lambda found: found[1] or re.sub(r"[^\n]", " ", found[0]), written)


class _Twice(ValueError):
    pass


def _each_once(pairs: list[tuple[str, object]]) -> dict[str, object]:
    """What has names in a file, e.g. its columns. JSON only takes the last of several with the same."""
    together = dict(pairs)
    if len(together) < len(pairs):
        names = [name for name, _ in pairs]
        raise _Twice(f"{', '.join(name for name in together if names.count(name) > 1)} is there twice, side by side")
    return together


# What Pydantic says about the most common mistakes, by its names for them, in words for who writes a file.
_WORDS = {"extra_forbidden": "there is nothing of this name", "missing": "it is missing"}


def _told(place: tuple[int | str, ...], message: str) -> list[str]:
    """A mistake, or several, by its place in the file."""
    message = message.removeprefix("Value error, ")
    steps, named = iter(map(str, place)), []
    for step in steps:
        named.append(step)
        if step == "columns" and (name := next(steps, None)) is not None:
            named.append(name)
            # What kind of column it was taken for.
            next(steps, None)
        # And what kind of a way to be let in.
        if step == "auth":
            next(steps, None)
    return [f"{'.'.join(named)}: {message}"] if named else message.splitlines()
