"""How the sources' runs are doing, in a table of their own, and whose turn it is.

A source runs once at a time: a second run of it is dropped. Those of others wait where they would get in each other's way."""

from collections.abc import Collection, Iterable, Mapping
from contextlib import suppress
from dataclasses import asdict, dataclass
from datetime import UTC, datetime, timedelta
from time import sleep

import sqlalchemy as sa
from sqlalchemy.exc import OperationalError

from thence.database import Database
from thence.formats import FORMATS
from thence.locks import Locks
from thence.run import Count, Report
from thence.shapes import Held, Shape

RUNS = Shape(
    name="thence_run",
    filled_by=frozenset(),
    columns={
        "source": Held("text"),
        **dict.fromkeys(("started", "waits_until", "ended", "as_of"), Held("time")),
        **dict.fromkeys(("done", "of"), Held("int")),
        "failed": Held("bool"),
        "report": Held("json"),
    },
    key=("source",),
    required=frozenset({"source"}),
    parents={},
    indexes=frozenset(),
    existing=False,
)


# As they are read here, without looking them up.
_TABLE = sa.table(RUNS.name, *(sa.column(name, FORMATS[column.format].type) for name, column in RUNS.columns.items() if column.format))
# What is only known of a run while it goes on.
_GOING_ON = ("done", "of", "waits_until")


@dataclass(frozen=True)
class State:
    """How a source is doing."""

    # Whether a run of it goes on. One that was killed doesn't.
    running: bool = False
    # Of that one: how many of what it asks for one by one are done, and how many there are.
    done: int = 0
    of: int = 0
    # The sources it waits for, as they are running: each fills a table that this one fills or reads, or reads one it fills.
    waits_for: tuple[str, ...] = ()
    # Until when it waits for its server, which was asked too often, or didn't answer.
    waits_until: datetime | None = None
    # When the last run started, which may go on still.
    started: datetime | None = None
    # When its last run that is over was, whether it failed, and what it found.
    ended: datetime | None = None
    failed: bool = False
    report: Report | None = None
    # When the last run that completed had started: what is in its tables is as of then.
    as_of: datetime | None = None


def _lock_of(source: str) -> str:
    return f"source-{source}"


class Turn:
    """A source's turn to run."""

    def __init__(self, source: str, connection: sa.Connection, database: Database) -> None:
        self._source, self._connection, self._database, self._locks = source, connection, database, database.locks
        self._started = datetime.now(UTC)

    def comes(self, fills: Iterable[str], reads: Iterable[str]) -> bool:
        """Whether it comes: not while the source still runs. Waits for others that fill a table which it fills or reads, or that
        read one which it fills."""
        if not self._locks.take({_lock_of(self._source): False}):
            return False
        self._database.make([RUNS.name])
        with self._connection.begin():
            if not any(self._database.find(RUNS.name, ["source"], [(self._source,)], ["source"])):
                self._database.insert(RUNS.name, [{"source": self._source}])
        self._starts()
        tables = {**dict.fromkeys(map(_lock_of_table, reads), True), **dict.fromkeys(map(_lock_of_table, fills), False)}
        while not self._locks.take(tables if self._locks.side_by_side else {"all": False}):
            sleep(1)
        self._starts()
        return True

    def _starts(self) -> None:
        self._started = datetime.now(UTC)
        self._note(started=self._started, **dict.fromkeys(_GOING_ON))

    def _note(self, **columns: object) -> None:
        with self._connection.begin():
            self._database.update(RUNS.name, [{"source": self._source, **columns}], columns)

    def lacks(self, needs: Collection[str]) -> list[str]:
        """Those of some sources that haven't completed a run yet."""
        with self._connection.begin():
            there = {
                row["source"]: row["as_of"] for row in self._database.find(RUNS.name, ["source"], [(id_,) for id_ in needs], ["as_of"])
            }
        return sorted(id_ for id_ in needs if there.get(id_) is None)

    def is_at(self, done: int, of: int) -> None:
        # Where the database is gone, nobody can know: it may be back for what comes next.
        with suppress(OperationalError):
            self._note(done=done, of=of)

    def wait(self, seconds: float) -> None:
        """Waits for its server."""
        self._note(waits_until=datetime.now(UTC) + timedelta(seconds=seconds))
        sleep(seconds)
        self._note(waits_until=None)

    def ends(self, report: Report) -> None:
        failed = bool(report.failed)
        completed = {} if failed else {"as_of": self._started}
        self._note(ended=datetime.now(UTC), failed=failed, report=asdict(report), **completed, **dict.fromkeys(_GOING_ON))


def _lock_of_table(name: str) -> str:
    return f"table-{name}"


def states(connection: sa.Connection, held: Locks, in_the_way: Mapping[str, Collection[str]]) -> dict[str, State]:
    """How sources are doing, each given with those that don't run at once with it."""
    with connection.begin():
        if not sa.inspect(connection).has_table(RUNS.name):
            return dict.fromkeys(in_the_way, State())
        rows = {row["source"]: row for row in connection.execute(sa.select(*_TABLE.c)).mappings()}
    locked = held.held_by_any(map(_lock_of, in_the_way))
    running = {id_ for id_ in in_the_way if _lock_of(id_) in locked}
    # Those whose turn it is, not those that wait themselves.
    begun = {id_ for id_ in running if id_ in rows and rows[id_]["of"] is not None}

    def state(id_: str) -> State:
        # One that was killed may have left how far it was.
        left_out = {"source"} if id_ in running else {"source", *_GOING_ON}
        row = {name: value for name, value in rows.get(id_, {}).items() if value is not None and name not in left_out}
        if (report := row.get("report")) is not None:
            counts = {name: Count(**count) for name, count in report["tables"].items()}
            row["report"] = Report(counts, report["failed"], report["problems"], report["unused"])
        waited = (begun & {*in_the_way[id_]} if held.side_by_side else begun) if id_ in running - begun else ()
        return State(running=id_ in running, waits_for=tuple(sorted(waited)), **row)

    return {id_: state(id_) for id_ in in_the_way}
