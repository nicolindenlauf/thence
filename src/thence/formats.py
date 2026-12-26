"""The formats of columns: what each is in a database made here, and how a value of an answer is read as one."""

import math
import re
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, date, datetime
from decimal import Decimal
from typing import TYPE_CHECKING, Self
from zoneinfo import ZoneInfo

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB

if TYPE_CHECKING:
    from thence.source import Value


class WrongFormat(ValueError):
    """A value that isn't of its column's format; its text says why, where that isn't plain to see."""


class Moment(sa.TypeDecorator):
    """A time: where the database's have no zone, it is that of UTC."""

    impl = sa.DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        zoned = isinstance(self.impl_instance, sa.DateTime) and self.impl_instance.timezone
        return value.astimezone(UTC) if zoned else value.astimezone(UTC).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        # In UTC, as `_time` has it: some drivers give it in the zone of the connection.
        return value if value is None else value.replace(tzinfo=UTC) if value.tzinfo is None else value.astimezone(UTC)


def _digits(value: Decimal) -> str:
    """A decimal number as a text: each number always as the same."""
    text = f"{value:f}"
    return text.rstrip("0").rstrip(".") if "." in text else text


class Exact(sa.TypeDecorator):
    """A decimal number, as a text where the database has no such numbers."""

    impl = sa.Numeric
    cache_ok = True

    def load_dialect_impl(self, dialect):
        return dialect.type_descriptor(sa.String() if dialect.name == "sqlite" else sa.Numeric())

    def process_bind_param(self, value, dialect):
        return _digits(value) if value is not None and dialect.name == "sqlite" else value

    def process_result_value(self, value, dialect):
        # A float, where a column made elsewhere has made one of it.
        return value if value is None else Decimal(str(value))


JSON = sa.JSON(none_as_null=True).with_variant(JSONB(none_as_null=True), "postgresql")
# A number the database gives each row. SQLite only numbers rows by themselves in a column of just this type.
AUTO = sa.BigInteger().with_variant(sa.Integer(), "sqlite")


@dataclass(frozen=True)
class Format:
    """What a column can hold."""

    type: sa.types.TypeEngine
    """What it is in a database made here, as SQLAlchemy has it."""
    read: Callable[..., object]
    """Makes of an answer's value what the column holds, or raises a ValueError where it isn't of this format. What a file says
    under `with` comes along by name."""


class Digits(float):
    """A number of an answer that has its digits as they are written there: a float alone loses some of many."""

    __slots__ = ("written",)

    def __new__(cls, written: str) -> Self:
        number = super().__new__(cls, written)
        number.written = written
        return number


_NUMBER = re.compile(r"[+-]?\d+(\.\d+)?([eE][+-]?\d+)?")


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise WrongFormat
    return value


def _number(value: object) -> int | float | Decimal:
    # Often a text: so that no program loses any of its digits, or as its answer has nothing but texts.
    if isinstance(value, str) and _NUMBER.fullmatch(value):
        return Decimal(value)
    # True and False are numbers to Python only.
    if isinstance(value, bool) or not isinstance(value, int | float):
        raise WrongFormat
    return value


def _int(value: object) -> int:
    number = _number(value)
    if not math.isfinite(number) or number != int(number) or not -(2**63) <= number < 2**63:
        raise WrongFormat
    return int(number)


def _float(value: object) -> float:
    number = float(_number(value))
    if math.isnan(number):
        raise WrongFormat
    return number


def _decimal(value: object) -> Decimal:
    number = _number(value)
    if not math.isfinite(number):
        raise WrongFormat
    # The shortest text of a float is the one it was read from.
    return Decimal(number.written if isinstance(number, Digits) else str(number))


def _bool(value: object) -> bool:
    if value in ("true", "false"):
        return value == "true"
    if not isinstance(value, bool):
        raise WrongFormat
    return value


def _date(value: object, pattern: str | None = None) -> date:
    text = _text(value)
    try:
        return datetime.strptime(text, pattern).date() if pattern is not None else date.fromisoformat(text)
    except ValueError:
        raise WrongFormat from None


# What a time can be cut to, with what is left out then.
CUT_TO: dict[str, dict[str, int]] = {
    "hour": {"minute": 0, "second": 0, "microsecond": 0},
    "minute": {"second": 0, "microsecond": 0},
    "second": {"microsecond": 0},
}


def _cut(time: datetime, cut_to: str | None) -> datetime:
    return time if cut_to is None else time.replace(**CUT_TO[cut_to])


def _time(value: object, pattern: str | None = None, zone: str | None = None, cut_to: str | None = None) -> datetime:
    text = _text(value)
    try:
        time = datetime.strptime(text, pattern) if pattern is not None else datetime.fromisoformat(text)
    except ValueError:
        raise WrongFormat from None
    if time.tzinfo is None:
        if zone is None:
            raise WrongFormat("it has no time zone, and the file no `zone` for it")
        time = time.replace(tzinfo=ZoneInfo(zone))
    try:
        # In UTC, whatever zone it is written in: where a clock is set back, Python has times of other zones equal to none.
        return _cut(time.astimezone(UTC), cut_to)
    except OverflowError:
        raise WrongFormat("in UTC, its year is none that Python has") from None


def _since_1970(per_second: int) -> Callable[..., datetime]:
    def read(value: object, cut_to: str | None = None) -> datetime:
        try:
            return _cut(datetime.fromtimestamp(float(_number(value)) / per_second, UTC), cut_to)
        except ValueError, OverflowError, OSError:
            raise WrongFormat from None

    return read


# Those of a single value, which can tell rows apart.
PLAIN: dict[str, Format] = {
    "text": Format(sa.Text(), _text),
    "int": Format(sa.BigInteger(), _int),
    "float": Format(sa.Double(), _float),
    "decimal": Format(Exact(), _decimal),
    "bool": Format(sa.Boolean(), _bool),
    "date": Format(sa.Date(), _date),
    "time": Format(Moment(timezone=True), _time),
    "time in s": Format(Moment(timezone=True), _since_1970(1)),
    "time in ms": Format(Moment(timezone=True), _since_1970(1000)),
}


def in_json(value: object) -> object:
    """A value as JSON holds it: dates and times as their texts, and decimals, whose digits its numbers would lose."""
    if isinstance(value, dict):
        return {str(name): in_json(each) for name, each in value.items()}
    if isinstance(value, list):
        return [in_json(each) for each in value]
    if isinstance(value, float) and not math.isfinite(value):
        raise WrongFormat("JSON has no such number")
    if isinstance(value, Decimal):
        return _digits(value)
    return value.isoformat() if isinstance(value, date) else value


def _list_of(each: Format) -> Format:
    def read(value: object, **given: object) -> list:
        # A value and a list of only that are the same to expressions.
        return [in_json(each.read(item, **given)) for item in (value if isinstance(value, list) else [value])]

    return Format(JSON, read)


def _map_of(each: Format) -> Format:
    def read(value: object, **given: object) -> dict:
        # Without anything in it, it can be a list there: PHP has only one kind of array for both.
        if value == []:
            return {}
        if not isinstance(value, dict):
            raise WrongFormat
        return {str(name): in_json(each.read(item, **given)) for name, item in value.items()}

    return Format(JSON, read)


def with_several(plain: Mapping[str, Format]) -> dict[str, Format]:
    """Formats of a single value, and those of several of each."""
    return {
        **plain,
        **{f"list of {name}": _list_of(each) for name, each in plain.items()},
        **{f"map of {name}": _map_of(each) for name, each in plain.items()},
    }


FORMATS: dict[str, Format] = {**with_several(PLAIN), "json": Format(JSON, in_json)}

# What more a file can say about a column of some formats.
MORE: dict[str, frozenset[str]] = {
    "pattern": frozenset(with_several({name: PLAIN[name] for name in ("date", "time")})),
    "zone": frozenset(with_several({"time": PLAIN["time"]})),
    "cut_to": frozenset(with_several({name: PLAIN[name] for name in ("time", "time in s", "time in ms")})),
}


def read(value: object, column: Value, empty_is_nothing: bool) -> object:
    """A value that an expression found, as its column holds it: None where there is none (also where it is an empty text, if
    that is how its answer says so)."""
    if column.in_one_value:
        if isinstance(value, list) and len(value) < 2:
            value = value[0] if value else None
    elif empty_is_nothing and isinstance(value, list):
        value = [each for each in value if each != ""]
    if value is None or (empty_is_nothing and value == ""):
        return None
    try:
        return column.holds.read(value, **column.options)
    except WrongFormat:
        raise
    # As an app's own format says it, or Python where it is given something else than it expects.
    except (ValueError, TypeError) as error:
        raise WrongFormat(str(error).partition("\n")[0]) from None
