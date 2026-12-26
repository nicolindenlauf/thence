"""The sources' tables in a database: made and extended as their files describe them, read and written.

Rows are compared with those that are there, so that only what is new or changed is written."""

from collections.abc import Generator, Iterable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import date, datetime
from decimal import Decimal
from itertools import batched
from uuid import UUID

import sqlalchemy as sa
from sqlalchemy.exc import NoSuchTableError

from thence.adapters import Known
from thence.formats import AUTO, Moment
from thence.locks import Locks
from thence.shapes import Held, Shape

# How many rows are asked for at once: databases only take so many values in a query.
_AT_ONCE = 500

# What a database's column may be for a format, besides the same: by what Python makes of either.
_FITS: dict[type, set[type]] = {str: {UUID}, int: {Decimal}, float: {Decimal}, bool: {int}, dict: {list}}


class WrongTable(Exception):
    """A table of the database isn't as the files need it."""


@dataclass(frozen=True)
class Stored:
    """A table as it is in the database."""

    table: sa.Table
    # What tells its rows apart in the database: its primary key, or, without one, the key its files give it.
    identity: tuple[str, ...]

    def columns(self, names: Iterable[str]) -> list[sa.Column]:
        return [self.table.c[name] for name in names]


@contextmanager
def minding_links(connection: sa.Connection) -> Generator[None]:
    """Has a database look after the links between its rows for a while, as SQLite only does where it is told to: rows go with
    the one they are inside of, and none goes that others are linked to."""
    if connection.dialect.name != "sqlite":
        yield
        return

    def set_to(minding: int) -> None:
        connection.exec_driver_sql(f"PRAGMA foreign_keys = {minding}")
        connection.commit()

    before = connection.exec_driver_sql("PRAGMA foreign_keys").scalar_one()
    set_to(1)
    try:
        yield
    finally:
        set_to(before)


class Database:
    def __init__(self, connection: sa.Connection, shapes: Mapping[str, Shape], known: Known, locks: Locks) -> None:
        self._connection, self.locks = connection, locks
        self._shapes, self._known = shapes, known
        self._stored: dict[str, Stored] = {}
        self._there: dict[str, sa.Table | None] = {}
        # The tables being made, as two may be linked to each other.
        self._making: set[str] = set()

    # What a table is

    def make(self, names: Iterable[str]) -> None:
        """Makes tables where they aren't there yet, and adds what others lack: one run after the other, as none can make a table
        that another is making."""
        with self.locks.held("tables"), self._connection.begin():
            for name in names:
                self.stored(name)

    def stored(self, name: str) -> Stored:
        """A table, made or extended where it isn't there yet, or not all of it."""
        if name not in self._stored:
            self._making.add(name)
            self._stored[name] = self._prepared(name)
            self._making.remove(name)
        return self._stored[name]

    def primary(self, name: str) -> str:
        """The single column of a table's primary key, which a link to one of its rows holds."""
        primary = self._primary(name)
        if len(primary) != 1:
            raise WrongTable(f"{name} has no primary key of one column, which a column of another table could hold")
        return primary[0]

    def format(self, name: str, column: str) -> str:
        """The format of what a column of a table holds."""
        held = self._shapes[name].columns.get(column) if name in self._shapes else None
        if held is None:
            has, formats = self._type(name, column), self._known.formats
            fitting = (one for one in self._known.in_one_value if _fits(formats[one].type, has, self._connection.dialect))
            return next(fitting, "json")
        return held.format if held.format is not None else self.format(*self._held(held))

    def _reflected(self, name: str) -> sa.Table | None:
        """A table as the database describes it, if it is there."""
        if name not in self._there:
            schema, _, table = name.rpartition(".")
            try:
                found = sa.Table(table, sa.MetaData(), schema=schema or None, autoload_with=self._connection, resolve_fks=False)
            except NoSuchTableError:
                found = None
            self._there[name] = found
        return self._there[name]

    def _primary(self, name: str) -> tuple[str, ...]:
        there = self._reflected(name)
        if there is not None:
            return tuple(column.name for column in there.primary_key.columns)
        if name not in self._shapes:
            raise WrongTable(f"there is no table {name}")
        return self._shapes[name].primary

    def _type(self, name: str, column: str) -> sa.types.TypeEngine:
        """What a column of a table holds: as its files say, or, where they don't, as the database does."""
        shape, there = self._shapes.get(name), self._reflected(name)
        held = shape.columns.get(column) if shape is not None else None
        if held is None:
            if there is None or column not in there.c:
                raise WrongTable(f"there is no column {name}.{column}")
            return there.c[column].type
        if held.format is None:
            return self._type(*self._held(held))
        type_ = AUTO if held.format == "auto" else self._known.formats[held.format].type
        has = there.c[column].type if there is not None and column in there.c else None
        # A database may have lists of its own, and times without a zone.
        if isinstance(has, sa.ARRAY):
            return has
        return Moment(timezone=False) if isinstance(type_, Moment) and isinstance(has, sa.DateTime) and not has.timezone else type_

    def _held(self, held: Held) -> tuple[str, str]:
        assert held.of is not None
        table, column = held.of
        return table, column if column is not None else self.primary(table)

    def _prepared(self, name: str) -> Stored:
        shape, there = self._shapes.get(name), self._reflected(name)
        if shape is None:
            if there is None:
                raise WrongTable(f"there is no table {name}")
            return Stored(there, self._primary(name))
        # Those its columns are about have to be there first.
        for held in shape.columns.values():
            if held.of is not None and held.of[0] not in self._making:
                self.stored(held.of[0])
        primary = self._primary(name)
        table = self._table(shape, primary)
        if there is None:
            if shape.existing:
                raise WrongTable(f"there is no table {name}, though its file says so")
            table.create(self._connection)
            self._there.pop(name)
        else:
            self._extend(shape, table, there)
        return Stored(table, primary or shape.key)

    def _table(self, shape: Shape, primary: tuple[str, ...]) -> sa.Table:
        schema, _, base = shape.name.rpartition(".")
        table = sa.Table(
            base,
            # Names for what a table is made with, each telling what it is about.
            sa.MetaData(naming_convention={"ix": "ix_%(table_name)s_%(column_0_N_name)s", "uq": "uq_%(table_name)s_%(column_0_N_name)s"}),
            *(self._unmentioned(shape, name) for name in primary if name not in shape.columns),
            *(
                sa.Column(
                    name,
                    self._type(shape.name, name),
                    *([sa.Identity()] if name == shape.auto else []),
                    primary_key=name in primary,
                    autoincrement=name == shape.auto,
                    nullable=name not in shape.required and name not in primary,
                )
                for name in shape.columns
            ),
            schema=schema or None,
        )
        if shape.key and shape.key != primary:
            # A key may have columns without a value, and only one row without the same ones.
            table.append_constraint(sa.UniqueConstraint(*shape.key, postgresql_nulls_not_distinct=not set(shape.key) <= shape.required))
        for index in sorted(shape.indexes):
            sa.Index(None, *(table.c[name] for name in index))
        for names, others, together in self._foreign(shape):
            other = table if others[0] == shape.name else self._stored[others[0]].table
            table.append_constraint(
                sa.ForeignKeyConstraint(names, [other.c[name] for name in others[1]], ondelete="CASCADE" if together else None)
            )
        return table

    def _unmentioned(self, shape: Shape, name: str) -> sa.Column:
        """A column of an existing table's primary key that the files don't fill: the database does."""
        type_ = self._type(shape.name, name)
        number = isinstance(type_, sa.Integer)
        return sa.Column(name, type_, primary_key=True, autoincrement=number, server_default=None if number else sa.FetchedValue())

    def _foreign(self, shape: Shape) -> Iterator[tuple[list[str], tuple[str, list[str]], bool]]:
        """The columns holding what others do, with that table and its columns, and whether a row goes with the other's."""
        for name, parent in shape.parents.items():
            # A database only takes columns that tell the other's rows apart.
            if name not in self._making and set(parent.values()) in (set(self._primary(name)), set(self._shapes[name].key)):
                yield list(parent), (name, list(parent.values())), True
        for name, held in shape.columns.items():
            if held.of is not None and held.of[1] is None and (held.of[0] == shape.name or held.of[0] not in self._making):
                yield [name], (held.of[0], [self.primary(held.of[0])]), False

    def _extend(self, shape: Shape, table: sa.Table, there: sa.Table) -> None:
        for name in shape.columns:
            column = table.c[name]
            if name in there.c:
                if not _fits(column.type, there.c[name].type, self._connection.dialect):
                    raise WrongTable(f"{shape.name}.{name} is {there.c[name].type} in the database, which its file has another format for")
            elif shape.existing:
                raise WrongTable(f"{shape.name} has no column {name}")
            elif name in shape.key or name == shape.auto:
                raise WrongTable(f"{shape.name} has no column {name}, which tells its rows apart: only a new table can get it")
            else:
                # Without a value in the rows that are there, until they are written again.
                added = sa.schema.CreateColumn(sa.Column(name, column.type)).compile(dialect=self._connection.dialect)
                described = self._connection.dialect.identifier_preparer.format_table(table)
                self._connection.exec_driver_sql(f"ALTER TABLE {described} ADD COLUMN {added}")
        have = {tuple(column.name for column in index.columns) for index in there.indexes}
        for index in table.indexes:
            if not shape.existing and tuple(column.name for column in index.columns) not in have:
                index.create(self._connection)

    # What is in it

    def asked_for(self, query: str, known: Mapping[str, object]) -> list[dict[str, object]]:
        """The rows of a query, as expressions can read them."""
        rows = self._connection.execute(sa.text(query), known).mappings()
        return [{name: _plain(value) for name, value in row.items()} for row in rows]

    def find(self, name: str, by: Sequence[str], values: Iterable[tuple], wanted: Iterable[str]) -> Iterator[dict[str, object]]:
        """The rows of a table with one of some values in some of its columns: what they have in those `wanted`."""
        stored = self.stored(name)
        chosen = sa.select(*stored.columns({*by, *wanted}))
        # By which of the columns have a value, as no comparison finds one without.
        alike: dict[tuple[bool, ...], list[tuple]] = {}
        for each in values:
            alike.setdefault(tuple(value is not None for value in each), []).append(tuple(value for value in each if value is not None))
        for have, those in alike.items():
            filled = [column for column, has in zip(stored.columns(by), have, strict=True) if has]
            empty = [column.is_(None) for column, has in zip(stored.columns(by), have, strict=True) if not has]
            for some in batched(those, _AT_ONCE, strict=False):
                # Whole keys: columns looked at one by one would find each value of one with each of another.
                same = [sa.tuple_(*filled).in_(some)] if filled else []
                yield from map(dict, self._connection.execute(chosen.where(*empty, *same)).mappings())

    def insert(self, name: str, rows: list[dict[str, object]]) -> None:
        """Adds rows, each getting what the database numbers it by."""
        if not rows:
            return
        stored = self.stored(name)
        numbered = [column for column in stored.identity if column not in rows[0]]
        if not numbered:
            self._connection.execute(sa.insert(stored.table), rows)
            return
        adding = sa.insert(stored.table).returning(*stored.columns(numbered), sort_by_parameter_order=True)
        for row, made in zip(rows, self._connection.execute(adding, rows).mappings().all(), strict=True):
            row.update(made)

    def update(self, name: str, rows: list[dict[str, object]], columns: Iterable[str]) -> None:
        """Writes some columns of rows that are there."""
        stored = self.stored(name)
        columns = [column for column in columns if column not in stored.identity]
        if rows and columns:
            changing = self._those(stored, sa.update(stored.table)).values({column: sa.bindparam(f"new {column}") for column in columns})
            self._connection.execute(
                changing, [{**_named(row, stored.identity), **{f"new {column}": row[column] for column in columns}} for row in rows]
            )

    def vanish(
        self, name: str, key: Sequence[str], found: set[tuple], within: tuple[Sequence[str], set[tuple]] | None, sets: dict | None
    ) -> int:
        """Deletes the rows that weren't found (of those having some values in some columns, or all), or `sets` columns of them.
        How many: a row that already is as it would be set doesn't count."""
        stored = self.stored(name)
        wanted = {*stored.identity, *key, *(sets or ())}
        rows = (
            self.find(name, *within, wanted)
            if within is not None
            else map(dict, self._connection.execute(sa.select(*stored.columns(wanted))).mappings().all())
        )
        gone = [
            {**row, **(sets or {})}
            for row in rows
            if tuple(row[column] for column in key) not in found
            and (sets is None or any(row[name] != value for name, value in sets.items()))
        ]
        if sets is not None:
            self.update(name, gone, sets)
        elif gone:
            self._connection.execute(self._those(stored, sa.delete(stored.table)), [_named(row, stored.identity) for row in gone])
        return len(gone)

    def _those(self, stored: Stored, statement):
        """A statement about the rows it is given, by what tells them apart (see `_named`)."""

        def same(column: sa.Column) -> sa.ColumnElement[bool]:
            its = sa.bindparam(f"its {column.name}")
            # Only a primary key always has a value, and an index is of no use to a comparison that has none.
            return column == its if column.primary_key else column.is_not_distinct_from(its)

        return statement.where(*map(same, stored.columns(stored.identity)))


def _named(row: Mapping[str, object], identity: Iterable[str]) -> dict[str, object]:
    return {f"its {column}": row[column] for column in identity}


def _fits(declared: sa.types.TypeEngine, there: sa.types.TypeEngine, dialect: sa.Dialect) -> bool:
    # One of ours is another in some databases.
    ours = (declared.impl_instance, declared.load_dialect_impl(dialect)) if isinstance(declared, sa.TypeDecorator) else (declared,)
    wanted, has = {_python(type_) for type_ in ours}, _python(there)
    return has is None or any(has is one or has in _FITS.get(one, set()) for one in wanted if one is not None)


def _python(type_: sa.types.TypeEngine) -> type | None:
    """What Python makes of a type, if it has something of its own for it."""
    try:
        return type_.python_type
    except NotImplementedError:
        return None


def _plain(value: object) -> object:
    if isinstance(value, date | datetime):
        return value.isoformat()
    return float(value) if isinstance(value, Decimal) else str(value) if isinstance(value, UUID) else value
