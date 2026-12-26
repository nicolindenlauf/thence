"""The tables that the sources' files describe, each put together from every place that fills it."""

from collections.abc import Iterable, Iterator, Mapping
from dataclasses import dataclass, field

from thence.source import Auto, Column, Filling, Link, Records, Row, Source, Table, Value


@dataclass(frozen=True)
class Held:
    """What a column holds: a value of a format, or what a column of another table has (that table and its column; none: its
    primary key)."""

    format: str | None = None
    of: tuple[str, str | None] | None = None
    # Of a column of records, as JSON: what each of them has.
    records: Mapping[str, Held] = field(default_factory=dict)


@dataclass(frozen=True)
class Shape:
    """A table, as the files describe it."""

    name: str
    # The sources filling it, by their ids.
    filled_by: frozenset[str]
    columns: Mapping[str, Held]
    key: tuple[str, ...]
    # The columns that no row is without.
    required: frozenset[str]
    # The columns saying which row of another table theirs is, by that table: its rows go with that one.
    parents: Mapping[str, Mapping[str, str]]
    indexes: frozenset[tuple[str, ...]]
    existing: bool

    @property
    def auto(self) -> str | None:
        return next((name for name, held in self.columns.items() if held.format == "auto"), None)

    @property
    def primary(self) -> tuple[str, ...]:
        """The columns of the primary key it is made with: none where a row may be without one of its key."""
        if self.auto is not None:
            return (self.auto,)
        return self.key if set(self.key) <= self.required else ()


def linked(column: Link) -> tuple[str, str]:
    """The table a link is to, and the column of it that its rows are found by."""
    table, _, name = column.link.rpartition(".")
    return table, name


def is_required(name: str, column: Column, key: Iterable[str]) -> bool:
    """Whether a row without a value in a column is left out."""
    if isinstance(column, Auto):
        return False
    return name in key if column.required is None else column.required


def _held(column: Column) -> Held:
    match column:
        case Value():
            return Held(column.format)
        case Records():
            return Held("json", records={name: _held(each) for name, each in column.columns.items()})
        case Link():
            return Held(of=(linked(column)[0], None))
        case Row():
            return Held(of=(column.table, None))
        case Auto():
            return Held("auto")


def _shape(source: Source, filling: Filling) -> Shape:
    rows, parent, above = filling.rows, filling.parent, filling.above
    held = {name: _held(column) for name, column in rows.columns.items()}
    return Shape(
        name=filling.table,
        filled_by=frozenset({source.id}),
        columns=held if above is None else {**{name: Held(of=(above.table, column)) for name, column in parent.items()}, **held},
        key=tuple(rows.key),
        required=frozenset({*parent, *(name for name, column in rows.columns.items() if is_required(name, column, rows.key))}),
        parents={} if above is None else {above.table: parent},
        indexes=frozenset(map(tuple, rows.indexes)),
        existing=rows.existing,
    )


def _both(one: Shape, other: Shape) -> Shape:
    return Shape(
        name=one.name,
        filled_by=one.filled_by | other.filled_by,
        columns={**one.columns, **other.columns},
        key=one.key,
        # One that only some fill may be without a value.
        required=one.required & other.required,
        parents={**one.parents, **other.parents},
        indexes=one.indexes | other.indexes,
        existing=one.existing or other.existing,
    )


def shapes(sources: Iterable[Source]) -> dict[str, Shape]:
    """The tables, by name. ValueError where the files don't agree about one."""
    sources = list(sources)
    found: dict[str, Shape] = {}
    mistakes = []
    for source in sources:
        for filling in source.fillings():
            shape = _shape(source, filling)
            if (before := found.get(shape.name)) is not None:
                others = f"{source.id}: {filling.place}: {' and '.join(sorted(before.filled_by))} has"
                if before.key != shape.key:
                    mistakes.append(f"{others} another key for {shape.name}: {', '.join(before.key) or 'none'}")
                mistakes += [
                    f"{others} something else in its column {name}"
                    for name in before.columns.keys() & shape.columns.keys()
                    if before.columns[name] != shape.columns[name]
                ]
                shape = _both(before, shape)
            found[shape.name] = shape
    for source in sources:
        for name, table in source.tables.items():
            mistakes += [f"{source.id}: tables.{name}: {mistake}" for mistake in _not_its_own(source, name, table, sources)]
    if mistakes:
        raise ValueError("\n".join(mistakes))
    return found


def _not_its_own(source: Source, name: str, table: Table, sources: Iterable[Source]) -> Iterator[str]:
    """What is wrong with what a source does to the rows it doesn't have, where others fill the table too: they may have them."""
    if table.vanished == "keep" or table.within:
        return
    filled = {
        other.id: {column for filling in other.fillings() if filling.table == name for column in filling.columns}
        for other in sources
        if other is not source
    }
    others = {id_: columns for id_, columns in filled.items() if columns}
    if table.vanished == "delete" and others:
        yield f"`within` has to say which rows are its own, as {' and '.join(sorted(others))} fills it too"
    for column in table.vanished if isinstance(table.vanished, dict) else ():
        if by := sorted(id_ for id_, columns in others.items() if column in columns):
            yield f"`vanished` can't set {column} without `within`, as {' and '.join(by)} fills it too"
