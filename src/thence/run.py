"""A run of a source: asks for everything its file names, reads each answer as it says, and writes it to its tables.

What isn't as the file says is left empty and told, never guessed. An answer is written as a whole, or not at all."""

import logging
from collections import defaultdict
from collections.abc import Callable, Generator, Iterable, Iterator, Mapping
from contextlib import contextmanager
from dataclasses import dataclass, field
from itertools import product

import sqlalchemy as sa
from sqlalchemy.exc import SQLAlchemyError

from thence.adapters import Known
from thence.asking import Asker, Failed, Unreachable
from thence.database import Database, WrongTable
from thence.expressions import REFUSED
from thence.formats import WrongFormat, in_json, read
from thence.shapes import is_required, linked
from thence.source import Auto, Column, Filling, Given, Link, Nested, Records, Row, Rows, Source, Table, Value

logger = logging.getLogger(__name__)

# How many of what a problem is about are named (it counts the others), and how much of a value is shown.
_NAMED, _SHOWN = 5, 60


@dataclass
class Count:
    """How many rows a source has for a table, how many of them are new or have changed, and how many it no longer has."""

    rows: int = 0
    new: int = 0
    changed: int = 0
    gone: int = 0


@dataclass
class Report:
    """What a run found."""

    # By table.
    tables: dict[str, Count]
    # What didn't come, by why: its rows are as they were.
    failed: list[str] = field(default_factory=list)
    # What isn't as the file says: values not of their format, columns no record has anything for, rows left out.
    problems: list[str] = field(default_factory=list)
    # What records have that the file never mentions.
    unused: list[str] = field(default_factory=list)


@dataclass
class _Place:
    """A record: what expressions about it know besides, and what messages call it."""

    record: object
    known: Mapping[str, object]
    title: str
    # The columns it has something for that isn't as the file says.
    wrong: set[str] = field(default_factory=set)


@dataclass
class _Written:
    """What was written to a table: how many rows, and the keys of those that each place of the file has found, as several may
    fill it."""

    count: Count = field(default_factory=Count)
    places: defaultdict[str, set[tuple]] = field(default_factory=lambda: defaultdict(set))
    # The keys of records that were left out. The source has them, so their rows haven't vanished.
    left_out: set[tuple] = field(default_factory=set)
    # Whether one was left out whose key can't be read: then nobody knows which rows have vanished.
    has_unknown: bool = False
    # By nested place, the outer rows that it found nothing in, as long as it hasn't in any (see `Run._write_nested`).
    without_any: defaultdict[str, set[tuple]] = field(default_factory=lambda: defaultdict(set))

    @property
    def found(self) -> set[tuple]:
        return set().union(*self.places.values())

    def add(self, other: _Written) -> None:
        for name, number in vars(other.count).items():
            setattr(self.count, name, getattr(self.count, name) + number)
        for all_, its in ((self.places, other.places), (self.without_any, other.without_any)):
            for place, keys in its.items():
                all_[place] |= keys
        self.left_out |= other.left_out
        self.has_unknown |= other.has_unknown


@dataclass
class _Level:
    """The records that columns are read of, over a run: how many, the fields they had, and the columns any had a value for."""

    of: str
    columns: Mapping[str, Column]
    records: int = 0
    fields: set[str] = field(default_factory=set)
    filled: set[str] = field(default_factory=set)


class Run:
    def __init__(
        self,
        source: Source,
        reads: Iterable[str],
        connection: sa.Connection,
        database: Database,
        asker: Asker,
        run: Mapping[str, str],
        progress: Callable[[int, int], object],
        known: Known,
    ) -> None:
        self._source, self._reads, self._asker, self._run, self._progress = source, reads, asker, run, progress
        self._connection, self._database, self._known = connection, database, known
        self._empty_is_nothing = source.answer.reader.empty_is_nothing
        # Data can have a list without anything in it, a page can't.
        self._can_say_none = source.answer.reader.language == "jsonata"
        self._fillings = list(source.fillings())
        # By table, what the run has written, and what of the answer it is at: that only counts once all of it is.
        self._written = self._nothing()
        self._writing = self._nothing()
        # Whose rows to look through once all of the answer is written, as some may be missing: those having some values in some
        # columns.
        self._looking: list[tuple[Filling, list[str], set[tuple]]] = []
        # The nested places that have found records in any other, or that it has none.
        self._have_any: set[str] = set()
        # By table and column, the primary keys of the rows that links have found by their values there: of all with the same one.
        self._links: dict[tuple[str, str], dict[object, list[object]]] = {}
        # What failed and what isn't as the file says: by message, what it is about.
        self._failed: dict[str, list[str]] = {}
        self._told: dict[str, list[str]] = {}
        # By what its columns are of (see `_columns`).
        self._levels: dict[int, _Level] = {}

    def _nothing(self) -> dict[str, _Written]:
        return {filling.table: _Written() for filling in self._fillings}

    def run(self) -> Report:
        there, given_up, asked_for = False, False, []
        try:
            self._database.make([*self._written, *self._reads])
            with self._connection.begin():
                asked_for = self._asked_for()
        # A table that isn't as the file needs it, or a query the database can't answer.
        except (WrongTable, SQLAlchemyError) as error:
            self._fail(error)
        self._progress(0, len(asked_for))
        for done, asked in enumerate(asked_for, 1):
            title = self._title(asked)
            logger.info("%s: asking for %s", self._source.id, title)
            try:
                answer = self._asker.answer(asked)
                if answer is None:
                    self._tell("the source has nothing of it", title)
                there = there or answer is not None
                with self._writes():
                    self._write_answer(answer, asked, title)
            except Exception as error:
                # What an adapter failed with is behind what is told of it.
                unforeseen = not isinstance(error, Failed) or error.__cause__ is not None
                logger.warning("%s: %s: %s", self._source.id, title, _first_line(error), exc_info=unforeseen)
                self._fail(error, title if asked else None)
                # Of rows that aren't there after all.
                self._links.clear()
                if given_up := isinstance(error, Unreachable):
                    for left in asked_for[done:]:
                        self._fail(Failed("not asked for any more"), self._title(left))
                    break
            else:
                for table, written in self._writing.items():
                    self._written[table].add(written)
            self._writing = self._nothing()
            self._progress(done, len(asked_for))
        if asked_for and not self._failed and not there:
            # As an address says that is none any more.
            self._fail(Failed("the source has nothing of anything it was asked for"))
        # Only once it was asked for all there is, what isn't there is missing.
        if not given_up and (looking := list(self._to_look_at(asked_for != [] and not self._failed))):
            try:
                with self._writes():
                    gone = [
                        (filling.table, self._vanish(filling, self._written[filling.table], within, self._source.id))
                        for filling, within in looking
                    ]
            # Something else may be linked to one of them.
            except (Unreachable, SQLAlchemyError) as error:
                self._fail(error)
            else:
                for name, number in gone:
                    self._written[name].count.gone += number
        for written in self._written.values():
            written.count.rows = len(written.found)
        counts = {table: written.count for table, written in self._written.items()}
        return Report(counts, _grouped(self._failed), self._problems(), self._unused())

    def _title(self, asked: Mapping[str, object]) -> str:
        """What messages call one of what the source is asked for."""
        return " ".join(map(str, asked.values())) or self._source.id

    def _to_look_at(self, complete: bool) -> Iterator[tuple[Filling, tuple[list[str], set[tuple]] | None]]:
        """The places whose rows are looked through once all answers are written: all of a table, if everything came, and the nested
        ones of outer rows that had none before others had any. The last first, as their rows may be linked to those of the others."""
        for filling in reversed(self._fillings):
            match filling.rows:
                case Table(vanished=vanished, within=[]) if complete and vanished != "keep":
                    yield filling, None
                case Nested(parent=parent) if filling.place in self._have_any:
                    if rows := self._written[filling.table].without_any[filling.place]:
                        yield filling, (list(parent), rows)

    @contextmanager
    def _writes(self) -> Generator[None]:
        """What is written together, as long as it is this run's turn."""
        if not self._database.locks.still_held():
            raise Unreachable("another run has begun since the database was gone")
        with self._connection.begin():
            yield

    def _asked_for(self) -> list[dict[str, object]]:
        """What the source is asked for one by one."""
        request = self._source.request
        if isinstance(request.each, dict):
            return [dict(zip(request.each, values, strict=True)) for values in product(*request.each.values())]
        return [{}] if request.query_of_each is None else self._database.asked_for(request.query_of_each, self._run)

    # Writing

    def _write_answer(self, answer: object | None, asked: Mapping[str, object], title: str) -> None:
        """Writes an answer to every table. None: the source has nothing of what was asked for."""
        known = {"run": self._run, "asked": asked, "answer": answer}
        self._looking = []
        for filling in self._fillings:
            if not isinstance(table := filling.rows, Table):
                continue
            records = [] if answer is None else self._inside(table.from_, _Place(answer, known, title)) or []
            if answer is not None and not records and not table.can_be_empty:
                raise Failed(
                    f"nothing for {filling.table} at {table.from_}", _shown(answer) if isinstance(answer, str | list | dict) else ""
                )
            self._write(filling, records, [{}] * len(records))
            if table.vanished != "keep" and table.within:
                columns = {name: table.columns[name] for name in table.within}
                [its] = self._columns(filling.table, columns, [_Place(None, known, title)], None)
                if None not in its.values():
                    self._looking.append((filling, table.within, {tuple(its.values())}))
        # The last first here too.
        for filling, columns, values in reversed(self._looking):
            writing = self._writing[filling.table]
            if isinstance(filling.rows, Nested) and filling.place not in self._have_any:
                writing.without_any[filling.place] |= values
            else:
                writing.count.gone += self._vanish(filling, writing, (columns, values), title)

    def _inside(self, given: Given, place: _Place) -> list[_Place] | None:
        """The records that an expression finds in one: None where there is nothing."""
        found = self._source.answer.expression(given).records(place.record, place.known)
        if found is None:
            return None
        return [_Place(record, {**place.known, "parent": place.record, "position": n}, place.title) for n, record in enumerate(found, 1)]

    def _write(self, filling: Filling, places: list[_Place], given: list[dict[str, object]]) -> list[dict[str, object] | None]:
        """Writes records as rows of a table, with what is inside of them; `given` has what is known of each already (whose row it
        is). Their rows, by which the database has them: none for one that is left out."""
        name, rows, writing = filling.table, filling.rows, self._writing[filling.table]
        found = writing.places[filling.place]
        # A record that others have in common is written once; so is what is inside of it, though it comes with each.
        common = isinstance(rows, Row)
        before = set() if self._comes_again(filling) else self._written[name].places[filling.place]
        written: dict[tuple, tuple[_Place, dict[str, object]]] = {}
        kept: list[dict[str, object] | None] = []
        for place, row in zip(places, self._rows(filling, places, given), strict=True):
            key = tuple(row[column] for column in rows.key) if rows.key else (object(),)
            # What its key has wrong would make it another row.
            lacking = [
                column
                for column, value in row.items()
                if value is None and (self._is_required(filling, column) or (column in rows.key and f"{name}.{column}" in place.wrong))
            ]
            if lacking:
                self._tell(f"{name}: left out, without {', '.join(lacking)}", place.title)
                if any(column in rows.key for column in lacking):
                    writing.has_unknown = True
                else:
                    writing.left_out.add(key)
                kept.append(None)
            elif key in written and common:
                if row != written[key][1]:
                    self._tell(f"{name}: there with different values, the first are kept", place.title)
                kept.append(written[key][1])
            elif key in written or key in before or (key in found and not common):
                self._tell(f"{name}: there more than once, the first is kept", place.title)
                kept.append(None)
            else:
                written[key] = (place, row)
                kept.append(row)
        self._store(filling, written)
        found.update(written)
        for nested in rows.tables.values():
            self._write_nested(next(one for one in self._fillings if one.rows is nested), nested, written.values())
        return kept

    @staticmethod
    def _comes_again(filling: Filling) -> bool:
        above: Filling | None = filling
        while above is not None and not isinstance(above.rows, Row):
            above = above.above
        return above is not None

    def _write_nested(self, filling: Filling, nested: Nested, rows: Iterable[tuple[_Place, dict[str, object]]]) -> None:
        """Writes the records inside those of another table's rows. As long as none has any, that may be a mistake in the file, or
        the source has another name for them: then none has vanished, unless the file says that there may be none."""
        places: list[_Place] = []
        given: list[dict[str, object]] = []
        within = set()
        for place, row in rows:
            whose = {column: row[its] for column, its in nested.parent.items()}
            records = self._inside(nested.from_, place)
            if nested.can_be_empty or records or (records is not None and self._can_say_none):
                self._have_any.add(filling.place)
            places += records or []
            given += [whose] * len(records or [])
            within.add(tuple(whose.values()))
        self._write(filling, places, given)
        if nested.vanished != "keep":
            self._looking.append((filling, list(nested.parent), within))

    def _store(self, filling: Filling, written: Mapping[tuple, tuple[_Place, dict[str, object]]]) -> None:
        """Writes rows, by their keys: those that are new, and those that have changed."""
        name, rows = filling.table, filling.rows
        identity = self._database.stored(name).identity
        found = self._database.find(name, rows.key, written, {*filling.columns, *identity}) if rows.key else ()
        there: dict[tuple, dict[str, object]] = {}
        for row in found:
            key = tuple(row[column] for column in rows.key)
            if key in there:
                raise WrongTable(f"{name} has several rows with the same {', '.join(rows.key)}, its key: {', '.join(map(str, key))}")
            there[key] = row
        once = [column for column, one in rows.columns.items() if not isinstance(one, Auto) and one.once]
        new, changed = [], {}
        for key, (_, row) in written.items():
            if key not in there:
                new.append(row)
                continue
            row.update({column: there[key][column] for column in (*once, *identity)})
            if any(there[key][column] != value for column, value in row.items()):
                changed[key] = row
        itself = self._to_itself(filling)
        self._database.insert(name, new)
        self._database.update(name, list(changed.values()), filling.columns - itself.keys())
        if itself:
            # Now that all of its rows are there.
            links = self._columns(name, itself, [place for place, _ in written.values()], self._levels[id(rows)])
            others = {}
            for (key, (_, row)), its in zip(written.items(), links, strict=True):
                row.update(its)
                if any(value != (there[key][column] if key in there else None) for column, value in its.items()):
                    others[key] = row
            self._database.update(name, list(others.values()), itself)
            changed |= {key: row for key, row in others.items() if key in there}
        self._writing[name].count.new += len(new)
        self._writing[name].count.changed += len(changed)

    @staticmethod
    def _to_itself(filling: Filling) -> dict[str, Column]:
        """A table's links to rows of its own: which one is only known once they are there."""
        return {name: one for name, one in filling.rows.columns.items() if isinstance(one, Link) and linked(one)[0] == filling.table}

    def _vanish(self, filling: Filling, written: _Written, within: tuple[list[str], set[tuple]] | None, title: str) -> int:
        """Does what its file says to the rows of a table that the source no longer has. How many there are."""
        name, table, sets = filling.table, filling.rows, None
        assert isinstance(table, Table | Nested)
        if written.has_unknown:
            self._tell(f"{name}: no row is taken as vanished, as a record's key can't be read", title)
            return 0
        if isinstance(table.vanished, dict):
            columns = {column: table.columns[column].model_copy(update={"from_": given}) for column, given in table.vanished.items()}
            [sets] = self._columns(name, columns, [_Place(None, {"run": self._run}, name)], None)
        return self._database.vanish(name, table.key, written.found | written.left_out, within, sets)

    # Reading

    def _rows(self, filling: Filling, places: list[_Place], given: list[dict[str, object]]) -> list[dict[str, object]]:
        """The rows that records are, but for their links to each other."""
        name, rows, level = filling.table, filling.rows, self._level(filling.table, filling.rows, places)
        key = {column: one for column, one in rows.columns.items() if column in rows.key}
        others = {column: one for column, one in rows.columns.items() if column not in {*key, *self._to_itself(filling)}}
        read = [{**whose, **row} for whose, row in zip(given, self._columns(name, key, places, level), strict=True)]
        # From here on, messages can call a record by its key.
        for place, row in zip(places, read, strict=True):
            place.title = ", ".join(str(row[column]) for column in rows.key) or place.title
        return [{**row, **its} for row, its in zip(read, self._columns(name, others, places, level), strict=True)]

    @staticmethod
    def _is_required(filling: Filling, column: str) -> bool:
        # Whose row it is, no row is without.
        return column in filling.parent or is_required(column, filling.rows.columns[column], filling.rows.key)

    def _columns(self, of: str, columns: Mapping[str, Column], places: list[_Place], level: _Level | None) -> list[dict[str, object]]:
        """What records have in some columns: column by column, so that the database is asked once for all of them."""
        read = {name: self._column(f"{of}.{name}", column, places) for name, column in columns.items() if not isinstance(column, Auto)}
        if level is not None:
            level.filled.update(name for name, values in read.items() if any(value is not None for value in values))
        return [{name: values[n] for name, values in read.items()} for n in range(len(places))]

    def _column(self, of: str, column: Value | Records | Link | Row, places: list[_Place]) -> list:
        match column:
            case Value():
                return [self._value(of, column, place) for place in places]
            case Link():
                return self._linked(of, column, places)
            case Records():
                return self._records(of, column, places)
            case Row():
                return self._written_along(of, column, places)

    def _value(self, of: str, column: Value, place: _Place) -> object:
        found = None
        try:
            found = self._source.answer.expression(column.from_).value(place.record, place.known)
            return read(found, column, self._empty_is_nothing)
        except WrongFormat as error:
            self._tell_wrong(of, f" is no {column.format}{f' ({error})' if str(error) else ''}", place, _shown(found))
        except REFUSED as error:
            self._tell_wrong(of, ": its expression fails", place, _first_line(error))
        return None

    def _linked(self, of: str, column: Link, places: list[_Place]) -> list:
        """The primary keys of the rows that records are linked to."""
        table, by = linked(column)
        # Read as the values are that it is compared with.
        its = Value.model_validate({"from": column.from_, "format": self._database.format(table, by)}, context=self._known)
        values = [self._value(of, its, place) for place in places]
        known = self._links.setdefault((table, by), {})
        if unknown := {(value,) for value in values if value is not None and value not in known}:
            primary = self._database.primary(table)
            for row in self._database.find(table, [by], unknown, [primary]):
                known.setdefault(row[by], []).append(row[primary])
        held = []
        for value, place in zip(values, places, strict=True):
            found = known.get(value, [])
            if value is not None and len(found) != 1 and (found or not column.can_be_empty):
                self._tell_wrong(of, f" is {'several' if found else 'no'} {column.link}", place, _shown(value))
            held.append(found[0] if len(found) == 1 else None)
        return held

    def _written_along(self, of: str, column: Row, places: list[_Place]) -> list:
        """The primary keys of the rows of another table that records have a record for."""
        inside = [self._only(of, self._inside(column.from_, place) or [], place) for place in places]
        records = [one for one in inside if one is not None]
        rows = iter(self._write(next(one for one in self._fillings if one.rows is column), records, [{} for _ in records]))
        primary = self._database.primary(column.table)
        held = []
        for one, place in zip(inside, places, strict=True):
            row = None if one is None else next(rows)
            if one is not None and row is None:
                # Its record was left out, which is told of that.
                place.wrong.add(of)
            held.append(None if row is None else row[primary])
        return held

    def _records(self, of: str, column: Records, places: list[_Place]) -> list:
        """The records inside of others (or each one's only one), as JSON has them."""
        inside = [self._inside(column.from_, place) for place in places]
        every = [one for records in inside for one in records or []]
        rows = iter(self._columns(of, column.columns, every, self._level(of, column, every)))
        held = []
        for place, records in zip(places, inside, strict=True):
            its: dict[object, dict[str, object]] = {}
            for _ in records or []:
                row = next(rows)
                key = tuple(row[name] for name in column.key) if column.key else object()
                if lacking := [name for name, one in column.columns.items() if row[name] is None and is_required(name, one, column.key)]:
                    self._tell(f"{of}: left out, without {', '.join(lacking)}", place.title)
                else:
                    its.setdefault(key, {name: in_json(value) for name, value in row.items()})
            if column.format == "list of records":
                held.append(None if records is None else list(its.values()))
            else:
                held.append(self._only(of, list(its.values()), place))
        return held

    def _only[Each](self, of: str, found: list[Each], place: _Place) -> Each | None:
        if len(found) > 1:
            self._tell_wrong(of, " is several records", place)
        return found[0] if len(found) == 1 else None

    # Telling

    def _tell(self, message: str, about: str) -> None:
        self._told.setdefault(message, []).append(about)

    def _tell_wrong(self, of: str, what: str, place: _Place, shown: str = "") -> None:
        """What isn't as the file says about a column of a record."""
        place.wrong.add(of)
        self._tell(f"{of}{what}", f"{shown} ({place.title})" if shown else place.title)

    def _fail(self, error: Exception, title: str | None = None) -> None:
        """`title`: of what it was asked for, where that is one of several."""
        shown = error.shown if isinstance(error, Failed) else ""
        about = f"{shown} ({title})" if shown and title else shown or title
        self._failed.setdefault(_first_line(error), []).extend([about] if about else [])

    def _level(self, of: str, place: Rows | Records, places: list[_Place]) -> _Level:
        """What is known of the records that a place of the file has columns for, with those there are now."""
        level = self._levels.setdefault(id(place), _Level(of, place.columns))
        level.records += len(places)
        level.fields.update(str(name) for one in places if isinstance(one.record, dict) for name in one.record)
        return level

    def _mentioned(self, columns: Mapping[str, Column], tables: Mapping[str, Nested]) -> Iterator[str]:
        """Every name in some expressions, and in those of what is inside of them."""
        for column in columns.values():
            if not isinstance(column, Auto):
                yield from self._source.answer.expression(column.from_).names
            if isinstance(column, Records | Row):
                yield from self._mentioned(column.columns, column.tables if isinstance(column, Row) else {})
        for nested in tables.values():
            yield from self._source.answer.expression(nested.from_).names
            yield from self._mentioned(nested.columns, nested.tables)

    def _problems(self) -> list[str]:
        told = _grouped(self._told)
        for level in self._levels.values():
            for name, column in level.columns.items():
                # Of a single record, a column without a value says nothing about the file.
                if level.records > 1 and name not in level.filled and not isinstance(column, Auto) and column.from_ is not None:
                    told.append(f"{level.of}.{name}: none of {level.records} records has {column.from_}")
        for filling in self._fillings:
            if filling.above is None or not isinstance(nested := filling.rows, Nested) or filling.place in self._have_any:
                continue
            level = self._levels.get(id(filling.above.rows))
            kept = self._written[filling.table].without_any[filling.place]
            if level is not None and (level.records > 1 or kept):
                so = ", so no row is taken as vanished" if kept else ""
                told.append(f"{filling.table}: none of {level.records} records has {nested.from_}{so}")
        return told

    def _unused(self) -> list[str]:
        unused = []
        for place in (one.rows for one in self._fillings):
            if (level := self._levels.get(id(place))) is not None:
                unused += [f"{level.of}: {name}" for name in sorted(level.fields - set(self._mentioned(place.columns, place.tables)))]
        return unused


def _grouped(told: Mapping[str, list[str]]) -> list[str]:
    """Messages, each with some of what it is about."""

    def named(about: list[str]) -> str:
        others = len(about) - _NAMED
        return f"{', '.join(about[:_NAMED])}{f' and {others} more' if others > 0 else ''}"

    return [f"{message}: {named(about)}" if about else message for message, about in told.items()]


def _first_line(error: Exception) -> str:
    return str(error).partition("\n")[0] or type(error).__name__


def _shown(value: object) -> str:
    text = repr(value)
    return text if len(text) <= _SHOWN else f"{text[:_SHOWN]}…"
