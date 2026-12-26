"""Locks by name, in a database: each is let go of once the process holding it ends, however it does.

So nothing has to be cleaned up after a run that was killed, and nothing has to be guessed about how long one may take."""

import sqlite3
from abc import ABC, abstractmethod
from collections.abc import Generator, Iterable, Mapping
from contextlib import contextmanager
from hashlib import blake2b
from pathlib import Path
from time import sleep
from typing import Self
from urllib.parse import quote

import sqlalchemy as sa


class Locks(ABC):
    """Those that one connection to a database holds: all of them are let go of at the end of a `with`."""

    side_by_side: bool
    """Whether several can write to the database at once."""

    def __init__(self, connection: sa.Connection) -> None:
        self._connection = connection
        # Whether each is only shared.
        self._held: dict[str, bool] = {}
        # The database's side of the connection when it took them: they are lost with that.
        self._holder: object = None

    def __enter__(self) -> Self:
        return self

    def __exit__(self, *_: object) -> None:
        for name in list(self._held):
            self.let_go(name)

    @abstractmethod
    def _taken(self, name: str, shared: bool) -> bool:
        """Takes one, unless it would have to wait for it."""

    @abstractmethod
    def _let_go(self, name: str, shared: bool) -> None: ...

    @abstractmethod
    def held_by_any(self, names: Iterable[str]) -> set[str]:
        """Those of some that anyone holds."""

    def take(self, wanted: Mapping[str, bool]) -> bool:
        """Takes some, all or none: not one that anyone else holds, unless both only share it (as each name says)."""
        for name, shared in sorted(wanted.items()):
            if not self._taken(name, shared):
                for taken in wanted.keys() & self._held.keys():
                    self.let_go(taken)
                return False
            self._held[name] = shared
        self._holder = self._connection.connection.dbapi_connection
        return True

    def still_held(self) -> bool:
        """Whether it holds what it took. Where its connection was lost since, it takes them again: not if anyone else did."""
        if self._connection.connection.dbapi_connection is self._holder:
            return True
        lost, self._held = self._held, {}
        return self.take(lost)

    def let_go(self, name: str) -> None:
        self._let_go(name, self._held.pop(name))

    @contextmanager
    def held(self, name: str) -> Generator[None]:
        """Holds one for a moment, once nobody else does."""
        while not self.take({name: False}):
            sleep(0.05)
        try:
            yield
        finally:
            self.let_go(name)


class _InPostgreSQL(Locks):
    """Its advisory locks. Each is a number."""

    side_by_side = True

    def _number(self, name: str) -> int:
        # Another schema has others.
        its = f"thence {self._connection.dialect.default_schema_name} {name}"
        return int.from_bytes(blake2b(its.encode(), digest_size=8).digest(), signed=True)

    def _call(self, function: str, name: str) -> bool:
        with self._connection.begin():
            return bool(self._connection.scalar(sa.select(getattr(sa.func, function)(sa.literal(self._number(name), sa.BigInteger)))))

    def _taken(self, name: str, shared: bool) -> bool:
        return self._call("pg_try_advisory_lock_shared" if shared else "pg_try_advisory_lock", name)

    def _let_go(self, name: str, shared: bool) -> None:
        # Together with a connection that is lost, the database has.
        if not self._connection.invalidated:
            self._call("pg_advisory_unlock_shared" if shared else "pg_advisory_unlock", name)

    def held_by_any(self, names: Iterable[str]) -> set[str]:
        # A number is in two halves there.
        numbers = sa.text("""
            SELECT CAST(classid AS bigint) << 32 | CAST(objid AS bigint) FROM pg_locks
            WHERE locktype = 'advisory' AND objsubid = 1 AND granted
            AND database = (SELECT oid FROM pg_database WHERE datname = current_database())
        """)
        with self._connection.begin():
            held = set(self._connection.scalars(numbers))
        return {name for name in names if self._number(name) in held}


class _InSQLite(Locks):
    """SQLite has none but those of its files, so each is a file of its own, empty, in a folder beside the database. A database in
    memory has no need of any: no other process can write to it."""

    side_by_side = False

    def __init__(self, connection: sa.Connection) -> None:
        super().__init__(connection)
        with connection.begin():
            [file] = [file for _, name, file in connection.exec_driver_sql("PRAGMA database_list") if name == "main"]
        self._folder = Path(f"{file}-locks") if file else None
        self._files: dict[str, sqlite3.Connection] = {}

    def _locked(self, name: str, patience: float) -> sqlite3.Connection | None:
        assert self._folder is not None
        file = sqlite3.connect(self._folder / quote(name, safe=""), timeout=patience, isolation_level=None)
        try:
            file.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as error:
            file.close()
            if error.sqlite_errorcode != sqlite3.SQLITE_BUSY:
                raise
            return None
        return file

    def _taken(self, name: str, shared: bool) -> bool:
        if self._folder is None:
            return True
        self._folder.mkdir(exist_ok=True)
        # Longer than it is held by one that only looks (see below).
        if (file := self._locked(name, patience=1)) is None:
            return False
        self._files[name] = file
        return True

    def _let_go(self, name: str, shared: bool) -> None:
        # The file stays: another may be about to lock it.
        if self._folder is not None:
            self._files.pop(name).close()

    def held_by_any(self, names: Iterable[str]) -> set[str]:
        held = set()
        for name in names:
            if self._folder is None or not (self._folder / quote(name, safe="")).exists():
                continue
            if (file := self._locked(name, patience=0)) is None:
                held.add(name)
            else:
                file.close()
        return held


_LOCKS: dict[str, type[Locks]] = {"postgresql": _InPostgreSQL, "sqlite": _InSQLite}


def kind_of_locks(database: str) -> type[Locks]:
    """What a kind of database has."""
    if database not in _LOCKS:
        raise ValueError(f"there is no way yet to keep runs apart in {database}, only in {' and '.join(_LOCKS)}")
    return _LOCKS[database]


def locks(connection: sa.Connection) -> Locks:
    """A database's locks."""
    return kind_of_locks(connection.dialect.name)(connection)
