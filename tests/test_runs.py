"""When a source runs, and what is known of its runs: once at a time, in turns with those it would get in the way of, and over once
its process is."""

import logging
import subprocess
import sys
from collections.abc import Callable, Iterator
from concurrent.futures import Future, ThreadPoolExecutor
from datetime import UTC, datetime, timedelta
from threading import Event
from time import monotonic, sleep
from types import SimpleNamespace
from typing import Any, cast

import httpx2
import pytest
import sqlalchemy as sa
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from conftest import IT, item, items
from thence import Count, Report, Sources, State
from thence.locks import locks
from thence.run import Run


class Slow:
    """A server that takes its time for one address, until it is told to go on."""

    def __init__(self) -> None:
        self.asked, self.goes_on = Event(), Event()

    def __call__(self, request: httpx2.Request) -> dict:
        self.asked.set()
        assert self.goes_on.wait(5)
        return items(1)


@pytest.fixture
def slow(site) -> Iterator[Slow]:
    site[IT] = slow = Slow()
    yield slow
    slow.goes_on.set()


@pytest.fixture
def start(database, monkeypatch) -> Iterator[Callable[[Sources, str], Future[Report | None]]]:
    """Runs a source beside the test."""
    # What waits for its turn looks for it more often.
    monkeypatch.setattr("thence.runs.sleep", lambda seconds: sleep_(seconds / 50))
    with ThreadPoolExecutor() as pool:
        yield lambda sources, id_: pool.submit(sources.run, id_, database)


# The tests' runs don't wait (see `load`).
sleep_ = sleep


def until(state: Callable[[], bool]) -> None:
    """Waits for something that another run does."""
    end = monotonic() + 10
    while not state():
        assert monotonic() < end, "it never came to that"
        sleep_(0.01)


def other(id_: str, table: str, **request: object) -> dict[str, Any]:
    """A source of items like `item`, which fills another table."""
    file = item("items")
    return {
        "id": id_,
        "answer": "json",
        "tables": {table: file["tables"]["item"]},
        "request": {"url": f"https://example.com/{id_}", **request},
    }


def test_a_source_that_still_runs_is_not_run_again(load, database, slow, start, caplog):
    caplog.set_level(logging.INFO)
    sources = load(item())
    first = start(sources, "it")
    assert slow.asked.wait(10)
    assert sources.run("it", database) is None
    assert "it: it still runs, so this run is dropped" in caplog.messages
    # Another app, or another process, that has the same database doesn't either.
    assert load(item()).run("it", database) is None
    slow.goes_on.set()
    assert first.result().tables["item"].new == 1
    assert sources.run("it", database).tables["item"] == Count(rows=1)


def test_how_a_source_is_doing_is_told(site, load, database, start):
    site |= {f"{IT}/1": items(1), f"{IT}/2": (slow := Slow())}
    sources = load(item(url=f"{IT}/${{asked.n}}", each={"n": [1, 2]}), other("other", "other"))
    assert sources.states(database) == {"it": State(), "other": State()}

    before = datetime.now(UTC)
    run = start(sources, "it")
    assert slow.asked.wait(10)
    state = sources.states(database)["it"]
    assert (state.running, state.done, state.of, state.waits_for, state.ended, state.as_of) == (True, 1, 2, (), None, None)
    assert before <= state.started <= datetime.now(UTC)

    slow.goes_on.set()
    report = run.result()
    state = sources.states(database)["it"]
    assert (state.running, state.failed, state.done, state.of, state.report) == (False, False, 0, 0, report)
    assert state.as_of == state.started < state.ended
    assert sources.states(database)["other"] == State()

    # One that fails leaves the tables as they are: as of the last that didn't.
    site[f"{IT}/1"] = 500
    failed = sources.run("it", database)
    after = sources.states(database)["it"]
    assert (after.failed, after.report, after.as_of) == (True, failed, state.as_of)
    assert after.started > state.ended


def test_that_it_waits_for_its_server_is_told(site, load, database, monkeypatch):
    answers = iter([httpx2.Response(429, headers={"Retry-After": "60"}), items(1)])
    site[IT] = lambda request: next(answers)
    sources = load(item())
    seen = []
    monkeypatch.setattr("thence.runs.sleep", lambda seconds: seen.append(sources.states(database)["it"].waits_until))
    assert sources.run("it", database).failed == []
    assert timedelta(seconds=55) < seen[0] - datetime.now(UTC) < timedelta(seconds=65)
    assert sources.states(database)["it"].waits_until is None


KILLED = """
import sys, time
from thence import Sources
def ask(request):
    print("asked", flush=True)
    time.sleep(60)
Sources(sys.argv[1], adapters={"slow": ask}).run("it", sys.argv[2])
"""


def test_a_run_whose_process_was_killed_is_over(load, database, tmp_path):
    """Without anything to clean up, or to wait for."""
    sources = load(item(by="slow"), adapters={"slow": lambda request: '{"items": [{"id": 1}]}'})
    [folder] = [path for path in tmp_path.iterdir() if path.is_dir() and (path / "0.json").exists()]
    address = database.url.render_as_string(hide_password=False)
    process = subprocess.Popen([sys.executable, "-c", KILLED, str(folder), address], stdout=subprocess.PIPE, text=True)
    assert process.stdout is not None
    assert process.stdout.readline() == "asked\n"
    assert (sources.states(database)["it"].running, sources.states(database)["it"].of) == (True, 1)
    assert sources.run("it", database) is None

    process.kill()
    process.wait()
    until(lambda: not sources.states(database)["it"].running)
    state = sources.states(database)["it"]
    assert (state.of, state.ended, state.as_of) == (0, None, None)
    assert sources.run("it", database).tables["item"].new == 1


@pytest.mark.parametrize("in_the_way", ["fills the same table", "reads what it fills", "fills what it reads"])
def test_a_source_waits_for_one_that_would_get_in_its_way(site, load, database, start, slow, in_the_way):
    site |= {"https://example.com/other": items(1, 2)}
    reads_items = {"each": "select max(id) as last from item"}
    match in_the_way:
        case "fills the same table":
            files = item(), other("other", "item")
        case "reads what it fills":
            files = item(), other("other", "other", **reads_items)
        case _:
            files = {**item(**reads_items), "tables": {"other": item()["tables"]["item"]}}, other("other", "item")
    sources = load(*files)
    if in_the_way != "fills the same table":
        # Each has completed before, as one that needs another can't run without.
        slow.goes_on.set()
        assert [sources.run(id_, database).failed for id_ in sources.ordered(sources)] == [[], []]
        slow.goes_on.clear()
        slow.asked.clear()

    first = start(sources, "it")
    assert slow.asked.wait(10)
    second = start(sources, "other")
    until(lambda: sources.states(database)["other"].waits_for == ("it",))
    state = sources.states(database)["other"]
    assert (state.running, state.done, state.of) == (True, 0, 0)
    # It is a run of its own, so another is dropped as well.
    assert sources.run("other", database) is None
    slow.goes_on.set()
    assert (first.result().failed, second.result().failed) == ([], [])
    states = sources.states(database)
    assert states["it"].ended <= states["other"].started


def test_others_run_beside_it_where_the_database_can(site, load, database, start, slow):
    """Only one can write to SQLite at once."""
    site["https://example.org/other"] = items(1, 2)
    sources = load(item(), other("other", "other", url="https://example.org/other"))
    first = start(sources, "it")
    assert slow.asked.wait(10)
    second = start(sources, "other")
    if database.dialect.name == "sqlite":
        until(lambda: sources.states(database)["other"].waits_for == ("it",))
    else:
        assert second.result(10).tables["other"].new == 2
    assert not first.done()
    slow.goes_on.set()
    assert (first.result().failed, second.result().failed) == ([], [])


def test_several_run_side_by_side_each_after_those_it_needs(site, load, database, slow, monkeypatch):
    """Into SQLite one after the other, as only one can write to it at once."""
    monkeypatch.setattr("thence.runs.sleep", lambda seconds: sleep_(seconds / 50))
    site |= {f"https://example.com/{id_}": items(1) for id_ in ("first", "middle", "last", "quick")}
    site["https://example.org/slow"] = slow
    sources = load(
        # It needs the first, though the one between them isn't asked for.
        other("last", "last", each="select max(id) as id from middle"),
        other("middle", "middle", each="select max(id) as id from first"),
        other("slow", "slow", url="https://example.org/slow"),
        other("quick", "quick"),
        other("first", "first"),
    )
    assert [sources.run(id_, database).failed for id_ in ("first", "middle")] == [[], []]

    side_by_side = database.dialect.name != "sqlite"
    if not side_by_side:
        slow.goes_on.set()
    over = []
    for id_, report in sources.run_all(["last", "slow", "quick", "first"], database):
        assert report.failed == []
        over.append(id_)
        if len(over) == 3:
            slow.goes_on.set()
    assert sorted(over) == ["first", "last", "quick", "slow"]
    assert over.index("first") < over.index("last")
    # The others didn't wait for it.
    assert not side_by_side or over[-1] == "slow"


@pytest.mark.parametrize(("connections", "more"), [(15, {}), (2, {"at_once": 2})])
def test_those_side_by_side_get_by_with_the_connections_there_are(site, load, database, connections, more):
    """Each has one while it runs. An app's engine has 15, where nothing else is said."""
    ids = [f"s{n}" for n in range(20)]
    site |= {f"https://{id_}.com/": items(1) for id_ in ids}
    sources = load(*(other(id_, id_, url=f"https://{id_}.com/") for id_ in ids))
    engine = sa.create_engine(database.url, pool_size=connections, max_overflow=0, pool_timeout=0.01)
    assert {id_: report.failed for id_, report in sources.run_all(ids, engine, **more)} == {id_: [] for id_ in ids}
    engine.dispose()


def test_one_whose_run_breaks_off_leaves_the_others(site, load, database, monkeypatch, caplog):
    """For a reason that none of it foresees."""
    site |= {IT: items(1), "https://example.com/other": items(1)}
    sources = load(item(), other("other", "other"))
    whole = Run.run
    monkeypatch.setattr(Run, "run", lambda self: whole(self) if "other" in self._written else 1 / 0)
    reports = dict(sources.run_all(sources, database))
    broken_off = Report({"item": Count()}, ["its run broke off (ZeroDivisionError)"])
    assert (reports["it"], reports["other"].failed) == (broken_off, [])
    state = sources.states(database)["it"]
    assert (state.running, state.failed, state.report, state.as_of) == (False, True, broken_off, None)
    assert any(record.exc_info for record in caplog.records)
    # On its own, it raises that.
    with pytest.raises(ZeroDivisionError):
        sources.run("it", database)


def test_one_without_a_database_leaves_the_others(site, load, database, monkeypatch, caplog):
    """Then its state can't say so."""
    site |= {IT: items(1), "https://example.com/other": items(1)}
    sources = load(item(), other("other", "other"))
    gone, whole = OperationalError("", {}, Exception()), Sources.run

    def run(self, id_, database):
        if id_ == "it":
            raise gone
        return whole(self, id_, database)

    monkeypatch.setattr(Sources, "run", run)
    reports = dict(sources.run_all(sources, database))
    assert (reports["it"].failed, reports["other"].failed) == (["its run broke off (OperationalError)"], [])
    assert any(record.exc_info for record in caplog.records)


def test_a_server_is_asked_for_one_thing_at_a_time(site, load, database, start, slow):
    """Whichever sources ask it: otherwise the pause between two requests would be none."""
    if database.dialect.name == "sqlite":
        pytest.skip("only one runs at a time")
    site["https://example.com/other"] = items(1)
    sources = load(item(), other("other", "other"))
    first = start(sources, "it")
    assert slow.asked.wait(10)
    second = start(sources, "other")
    until(lambda: sources.states(database)["other"].of == 1)
    sleep_(0.1)
    assert (site.addresses, second.done()) == ([IT], False)
    slow.goes_on.set()
    assert (first.result().failed, second.result().failed, len(site.asked)) == ([], [], 2)


def test_the_first_runs_can_start_together(site, load, database, start):
    """Though each finds that nothing is there yet, not even the table of the runs."""
    ids = [f"s{n}" for n in range(6)]
    site |= {f"https://example.com/{id_}": items(1) for id_ in ids}
    sources = load(*(other(id_, id_) for id_ in ids))
    assert [run.result().failed for run in [start(sources, id_) for id_ in ids]] == [[]] * 6


def test_a_source_does_not_run_before_those_it_needs_have_completed(site, load, database):
    """It would find nothing, or not all, and call that complete."""
    site |= {"https://example.com/list": 500, IT: items(1)}
    sources = load(item(each="select id from listed"), other("list", "listed"))
    for ready in (False, True):
        report = sources.run("it", database)
        assert (report.failed, report.tables["item"].rows) == (["it needs list, which has not completed yet"], 0)
        assert sources.states(database)["it"].as_of is None
        assert sources.run("list", database).failed != [] or ready
        site["https://example.com/list"] = items(1)
    assert sources.run("it", database).failed == []


def test_a_run_ends_if_another_has_begun_since_its_database_was_gone(site, load, database, start):
    """As its locks were gone too. Otherwise it goes on."""
    if database.dialect.name == "sqlite":
        pytest.skip("a file is never gone")
    processes: list[int] = []
    event.listen(database, "connect", lambda connection, _: processes.append(connection.info.backend_pid))
    first, second = Slow(), Slow()
    slow = iter([first, second])
    site[IT] = lambda request: next(slow, lambda request: items(2))(request)
    file = item(each={"n": [1, 2]}, query={"n": "${asked.n}"})
    sources = load(file)
    run = start(sources, "it")
    assert first.asked.wait(10)
    with database.begin() as connection:
        connection.execute(sa.text(f"select pg_terminate_backend({processes[0]})"))
    until(lambda: not sources.states(database)["it"].running)
    # As another process would.
    another = start(load(file), "it")
    assert second.asked.wait(10)
    first.goes_on.set()
    [gone, why] = run.result().failed
    assert (gone[-3:], why) == (": 1", "another run has begun since the database was gone: 2")
    second.goes_on.set()
    assert another.result().failed == []


def test_a_database_in_memory_needs_no_locks(site, load):
    site[IT] = items(1)
    database = sa.create_engine("sqlite://", poolclass=sa.StaticPool)
    sources = load(item())
    assert [sources.run("it", database).tables["item"].new for _ in range(2)] == [1, 0]
    assert not sources.states(database)["it"].running


def test_the_runs_have_their_table_from_the_start(load, database):
    sources = load(item())
    sources.prepare(database)
    assert {"item", "thence_run"} <= set(sa.inspect(database).get_table_names())
    assert "thence_run" not in sources.tables
    with pytest.raises(ValueError, match="thence_run is where the runs are kept"):
        load(other("it", "thence_run"))


def test_a_database_without_locks_is_told(load):
    connection = cast(sa.Connection, SimpleNamespace(dialect=SimpleNamespace(name="oracle")))
    with pytest.raises(ValueError, match="keep runs apart in oracle, only in postgresql and sqlite"):
        locks(connection)
