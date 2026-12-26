"""The database queries that say what a source is asked for one by one (see Request.each): which tables they read."""

from sqlglot import parse_one
from sqlglot.errors import SqlglotError
from sqlglot.expressions import Query, Table, Values
from sqlglot.optimizer.scope import traverse_scope

# What one can be written in, as a file doesn't say which database it is for.
_DIALECTS = ("postgres", "sqlite")
# The schemas that a table is in where its name says none.
_BY_DEFAULT = ("public", "main")


def tables_read(query: str) -> set[str]:
    """The tables that a query reads, by their names as `plain` has them. ValueError where it is no query."""
    every = (each for scope in traverse_scope(_parsed(query)) for each in scope.sources.values())
    return {plain(f"{each.db}.{each.name}") for each in every if isinstance(each, Table)}


def plain(table: str) -> str:
    """A table's name to compare it by: databases take upper and lower case alike, and a name may leave out the schema."""
    schema, _, name = table.lower().rpartition(".")
    return name if schema in ("", *_BY_DEFAULT) else f"{schema}.{name}"


def _parsed(query: str) -> Query | Values:
    mistakes = []
    for dialect in _DIALECTS:
        try:
            tree = parse_one(query, read=dialect)
        except SqlglotError as error:
            mistakes.append(str(error).partition("\n")[0])
            continue
        if isinstance(tree, Query | Values):
            return tree
        raise ValueError("it is no query, as one that starts with select is")
    raise ValueError(f"it is no SQL ({mistakes[0]})")
