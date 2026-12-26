"""The format of a source's file (see docs/): what is asked for, how the answer is read, and the tables it is written to.

What is described here is what an editor shows while a file is written: schema.json is made from it (`thence schema`)."""

from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from typing import Annotated, Any, Literal

from pydantic import (
    BaseModel,
    BeforeValidator,
    ConfigDict,
    Discriminator,
    Field,
    GetJsonSchemaHandler,
    JsonValue,
    PrivateAttr,
    Tag,
    ValidationInfo,
    model_validator,
)

from thence.adapters import BUILT_IN, Known, misfit
from thence.answers import READERS, UNPACKED, Reader
from thence.auth import AUTHS, LOGIN
from thence.expressions import Expression, check_template, expression
from thence.formats import CUT_TO, FORMATS, MORE, Format
from thence.queries import tables_read

# What a column holds, or is set to: a text is an expression, anything else is the value itself.
Given = str | bool | int | float | None


class _OrText:
    """What a text can stand for, as an editor is told it: the text, or all of it."""

    def __init__(self, **text: object) -> None:
        self._text = {"type": "string", **text}

    def __get_pydantic_json_schema__(self, schema: Any, handler: GetJsonSchemaHandler) -> dict[str, Any]:
        return {"anyOf": [self._text, handler(schema)]}


# A name, or a list of them.
Names = Annotated[list[str], BeforeValidator(lambda given: [given] if isinstance(given, str) else given), _OrText()]


# What a file gives an adapter, by name.
With = Annotated[dict[str, JsonValue], Field(alias="with")]


class _Declared(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, use_attribute_docstrings=True)


def _known(info: ValidationInfo) -> Known:
    """What files can name: what they are read with, or what is built in."""
    return BUILT_IN if info.context is None else info.context


class Ask(_Declared):
    """An HTTP request. Any text in it can have placeholders: `${…}` is a JSONata expression over `asked` (the current item of
    `each`), `run` (its `date` and `time`), `env` (environment variables, for secrets) and `login` (the response of the login in
    `auth`)."""

    url: str
    """The URL, e.g. "https://api.example.com/items/${asked.id}". Inserted values are escaped, slashes too. A URL that is nothing
    but one `${…}` is used as it is."""
    method: str | None = None
    """The HTTP method. By default: POST if there is a body (`json`, `form` or `text`), otherwise GET."""
    query: dict[str, JsonValue] = {}
    """The query parameters. A list is sent as several parameters of the same name."""
    headers: dict[str, str] = {}
    """The headers, e.g. {"X-Api-Version": "2"}. They aren't sent to another server that the request is redirected to."""
    json_: JsonValue = Field(default=None, alias="json")
    """The body, as JSON."""
    form: dict[str, JsonValue] | None = None
    """The body, as a form."""
    text: str | None = None
    """The body, as plain text."""
    by: str | None = None
    """The adapter of your app that sends the request, by its name, e.g. one that opens the URL in a browser. By default: HTTP, or
    a local file for a URL like "file:///items.json"."""
    with_: With = {}
    """Arguments for that adapter, by name. They can have placeholders too."""
    auth: AuthKind | None = None
    """The authentication: an API key, a bearer token, a name and a password (basic or digest), a login request, or an adapter of
    your app, by its name."""

    @model_validator(mode="after")
    def _one_body(self):
        if sum(sent is not None for sent in (self.json_, self.form, self.text)) > 1:
            raise ValueError("only one of json, form and text can be sent along")
        return self


class Answer(_Declared):
    """How the response is parsed."""

    as_: str = Field(alias="as", json_schema_extra={"enum": list(READERS)})
    """The format: json, ndjson (a JSON value per line), csv, xml, html, lua (a table) or text. Or an adapter of your app, by its
    name."""
    encoding: str | None = None
    """The character encoding, e.g. "iso-8859-1". By default: what the server says, or UTF-8."""
    unpack: str | None = Field(default=None, json_schema_extra={"enum": list(UNPACKED)})
    """How the file is compressed: gzip, or a zip with a single file in it."""
    delimiter: str = ","
    """For csv: the character between the columns."""
    header: list[str] | None = None
    """For csv without a header line: the names of the columns."""
    namespaces: dict[str, str] = {}
    """For xml: the prefixes used in expressions, each with its namespace."""
    with_: With = {}
    """For an adapter: arguments, by name."""
    _reader: Reader = PrivateAttr()

    @model_validator(mode="after")
    def _is_known(self, info: ValidationInfo):
        readers = _known(info).readers
        if self.as_ not in readers:
            raise ValueError(f"{self.as_!r} is none of {', '.join(readers)}")
        if self.unpack is not None and self.unpack not in UNPACKED:
            raise ValueError(f"unpack: {self.unpack!r} is none of {', '.join(UNPACKED)}")
        self._reader = readers[self.as_]
        if wrong := _wrongly_given(self.with_, None if self.as_ in READERS else self._reader.read):
            raise ValueError(f"with: {wrong}")
        return self

    @property
    def reader(self) -> Reader:
        """What reads it."""
        return self._reader

    @property
    def options(self) -> Mapping[str, object]:
        """What its reader is given besides the answer."""
        return {"delimiter": self.delimiter, "header": self.header} if self.as_ == "csv" else self.with_

    def expression(self, given: Given) -> Expression:
        """An expression in the language of its answers (or the value itself)."""
        return expression(given, self._reader.language, tuple(self.namespaces.items()))


# An answer, or only what it is written in.
AnswerOrKind = Annotated[
    Answer, BeforeValidator(lambda given: {"as": given} if isinstance(given, str) else given), _OrText(enum=list(READERS))
]


class Key(_Declared):
    """An API key, sent in a header or as a query parameter."""

    as_: Literal["key"] = Field(alias="as")
    key: str
    """The key, e.g. "${env.SHOP_KEY}"."""
    header: str | None = None
    """The header it is sent in, e.g. "X-Api-Key"."""
    query: str | None = None
    """The query parameter it is sent in instead, e.g. "api_key"."""

    @model_validator(mode="after")
    def _somewhere(self):
        if (self.header is None) == (self.query is None):
            raise ValueError("either `header` or `query` has to say where the key is sent")
        return self


class Bearer(_Declared):
    """A bearer token, sent as "Authorization: Bearer …"."""

    as_: Literal["bearer"] = Field(alias="as")
    token: str
    """The token, e.g. "${env.SHOP_TOKEN}"."""


class Basic(_Declared):
    """HTTP basic authentication: a name and a password, sent with each request."""

    as_: Literal["basic"] = Field(alias="as")
    name: str
    """The name, e.g. "${env.SHOP_NAME}"."""
    password: str
    """The password, e.g. "${env.SHOP_PASSWORD}"."""


class Digest(_Declared):
    """HTTP digest authentication: a name and a password, which isn't sent itself."""

    as_: Literal["digest"] = Field(alias="as")
    name: str
    """The name, e.g. "${env.SHOP_NAME}"."""
    password: str
    """The password, e.g. "${env.SHOP_PASSWORD}"."""


class Login(Ask):
    """A login request, sent before all others. They can use its response as `login`, e.g. "Bearer ${login.access_token}", and
    carry the cookies it set. After an HTTP 401, the login is repeated. It can have an `auth` of its own, even another login."""

    as_: Literal["login"] = Field(alias="as")
    answer: AnswerOrKind
    """The format of its response, e.g. "json"."""


class Own(_Declared):
    """Authentication by an adapter of your app."""

    as_: str = Field(alias="as")
    """The adapter's name."""
    with_: With = {}
    """Arguments for it, by name. They can have placeholders."""


def _kind_of_auth(given: Any) -> str:
    kind = given.get("as") if isinstance(given, Mapping) else getattr(given, "as_", None)
    return kind if kind in {*AUTHS, LOGIN} else "own"


AuthKind = Annotated[
    Annotated[Key, Tag("key")]
    | Annotated[Bearer, Tag("bearer")]
    | Annotated[Basic, Tag("basic")]
    | Annotated[Digest, Tag("digest")]
    | Annotated[Login, Tag("login")]
    | Annotated[Own, Tag("own")],
    Discriminator(_kind_of_auth),
]


class Pages(_Declared):
    """Pagination: how to request the next page. Every text here is an expression over the page just read, which also knows `$page`
    (the number of the next page, so 2 at first), `$links` (the Link header, e.g. `$links.next.url`) and `$headers`. The last page
    is where one of them finds nothing, or `while` isn't true. All pages are read as one response: a path such as `items` finds the
    items of every page, and pages that are lists become one list."""

    while_: str | None = Field(default=None, alias="while")
    """The condition for another page, e.g. "$page <= total_pages"."""
    url: str | None = None
    """The next page's URL, e.g. "links.next"."""
    query: dict[str, str] = {}
    """The query parameters that change, e.g. {"cursor": "next_cursor"}."""
    json_: dict[str, JsonValue] = Field(default={}, alias="json")
    """What changes in the JSON body, e.g. {"variables": {"after": "data.items.pageInfo.endCursor"}}."""

    @model_validator(mode="after")
    def _ends(self):
        changes = [text for _, text in self.changes()]
        if not changes:
            raise ValueError("`url`, `query` or `json` has to say how the next page is asked for")
        if self.while_ is None and all("$page" in text for text in changes):
            raise ValueError("`while` has to say when there is another page, as counting them never ends")
        return self

    def changes(self) -> Iterator[tuple[str, str]]:
        """The expressions of what changes from page to page, each with its place."""

        def texts(place: str, given: JsonValue) -> Iterator[tuple[str, str]]:
            if isinstance(given, str):
                yield place, given
            elif isinstance(given, dict | list):
                for name, each in given.items() if isinstance(given, dict) else enumerate(given):
                    yield from texts(f"{place}.{name}", each)

        yield from texts("url", self.url)
        yield from texts("query", dict(self.query))
        yield from texts("json", self.json_)


class Request(Ask):
    """The request, or requests, that a source's data comes from."""

    each: str | list[str] | dict[str, list[JsonValue]] | None = None
    """Sends a request for each of several items, known as `asked`. Either a database query, e.g. "select id from item": one request
    per row (a list of texts is a query of several lines; `:date` and `:time` are those of the run). Or lists of values, e.g.
    {"year": [2025, 2026]}: one request per combination."""
    pages: Pages | None = None
    """Pagination, if a response comes in several pages."""
    none_on: list[int] = []
    """The HTTP statuses that mean there is no data for this request, e.g. [404], instead of an error."""
    wait_on: list[int] = []
    """The HTTP statuses to retry on later, besides 429, 502, 503 and 504, e.g. [403] for a server that uses it for its rate
    limit."""
    pause: float = Field(default=1, ge=0)
    """The seconds between two requests to the same server, across all sources of a process."""
    timeout: float = Field(default=30, gt=0)
    """The seconds to wait for a response."""

    @model_validator(mode="after")
    def _one_meaning(self):
        if both := sorted({*self.none_on} & {*self.wait_on}):
            raise ValueError(f"{', '.join(map(str, both))} can't be both in `none_on` and in `wait_on`")
        return self

    @property
    def query_of_each(self) -> str | None:
        """The query that says what it is asked for, if one does."""
        return "\n".join(self.each) if isinstance(self.each, list) else self.each if isinstance(self.each, str) else None


class _Column(_Declared):
    from_: Given = Field(alias="from")
    """Where the value is in the record: an expression. Anything but a text is the value itself, e.g. false."""
    required: bool | None = None
    """Whether a record without a value here is skipped and reported. By default: yes for the key's columns, no for all others."""
    once: bool = False
    """Whether the column keeps the value it got when the row was inserted."""


class Value(_Column):
    """A column with a value."""

    format: str = Field(json_schema_extra={"enum": list(FORMATS)})
    """The type of the value. A value of another type is reported, and the column left empty. Or an adapter of your app, by its
    name."""
    pattern: str | None = None
    """For a date or a time that isn't in ISO 8601: its pattern, e.g. "%d.%m.%Y" (Python's strftime codes)."""
    zone: str | None = None
    """For a time without a time zone: the one it is in, e.g. "Europe/Berlin"."""
    cut_to: str | None = Field(default=None, json_schema_extra={"enum": list(CUT_TO)})
    """Truncates a time: "hour" makes 14:37 a 14:00 (in UTC). Equal times take less space in a compressed database."""
    with_: With = {}
    """For an adapter: arguments, by name."""
    _holds: Format | None = PrivateAttr()
    _in_one_value: bool = PrivateAttr()

    @model_validator(mode="after")
    def _look_up(self, info: ValidationInfo):
        # One that isn't known is told with its place (see `Source`).
        self._holds = _known(info).formats.get(self.format)
        self._in_one_value = self.format in _known(info).in_one_value
        return self

    @property
    def holds(self) -> Format:
        """What it can hold."""
        assert self._holds is not None
        return self._holds

    @property
    def in_one_value(self) -> bool:
        """Whether it holds a single value, not several as JSON."""
        return self._in_one_value

    @property
    def options(self) -> dict[str, object]:
        """What its format is given besides a value."""
        return {**{name: given for name in MORE if (given := getattr(self, name)) is not None}, **self.with_}


class Records(_Column):
    """A JSON column with a record, or a list of records, each with columns of its own."""

    format: Literal["record", "list of records"]
    """One record, or several."""
    key: Names = []
    """For a list: the columns that identify a record. Of several with the same key, the first is kept."""
    columns: dict[str, Column]
    """The columns of each record."""


class Link(_Column):
    """A foreign key to an existing row of another table: the column holds that row's primary key."""

    link: str
    """The column to look the row up by, e.g. "item.slug" for the row whose slug is the value found here. If there is no such row,
    or several, that is reported, and the column left empty."""
    can_be_empty: bool = False
    """Whether there may be no such row. Then only several are reported."""

    @model_validator(mode="after")
    def _of_a_table(self):
        if "." not in self.link.strip("."):
            raise ValueError(f"link: {self.link!r} is no column of a table, as item.slug is")
        return self


class Auto(_Declared):
    """A number that the database gives each new row. In a table created by Thence, it is the primary key."""

    format: Literal["auto"]


class Rows(_Declared):
    """A table's key and columns."""

    key: Names = []
    """The columns that identify a row. A record with the same key as a row updates it, any other is inserted; without a key, every
    record is inserted. In a table created by Thence they are the primary key, unless it has an `auto` column."""
    columns: dict[str, Column]
    """The columns to write. The table may have others."""
    tables: dict[str, Nested] = {}
    """Tables for nested records, e.g. an order's lines."""
    indexes: list[list[str]] = []
    """Indexes, each a list of columns. The key has one already."""
    existing: bool = False
    """Whether something else creates the table, e.g. your app's migrations. Then it has to have all of these columns, and only its
    rows are written. Otherwise Thence creates the table, and adds missing columns."""


class Row(_Column, Rows):
    """A foreign key to a row of another table that is written along with this one, e.g. an order's customer: the column holds that
    row's primary key. If all of that table's columns are in its key, it keeps every version of a record, each once."""

    table: str
    """The other table's name."""


Column = Annotated[
    Annotated[Value, Tag("value")]
    | Annotated[Records, Tag("records")]
    | Annotated[Link, Tag("link")]
    | Annotated[Row, Tag("row")]
    | Annotated[Auto, Tag("auto")],
    Discriminator(
        lambda given: next(
            (kind for name, kind in (("table", "row"), ("link", "link"), ("columns", "records")) if name in given),
            "auto" if given.get("format") == "auto" else "value",
        )
    ),
]


class _FromRecords(Rows):
    from_: str = Field(alias="from")
    """Where the records are: an expression. Each record it finds becomes a row."""
    vanished: Literal["keep", "delete"] | dict[str, Given] = "keep"
    """What happens to a row that the source no longer has: "keep" it, "delete" it, or set some of its columns, e.g. {"gone": true}
    (with a column like "gone": {"from": false, "format": "bool"} for the rows it has)."""


class Table(_FromRecords):
    """A table: where its records are, its key and its columns."""

    within: Names = []
    """Applies `vanished` after each response, to the rows with the same values in these columns, e.g. "shop" where there is one
    request per shop. By default: to all rows of the table, once every request has succeeded."""
    can_be_empty: bool = False
    """Whether a response may have no records for this table. By default, that is a failure, and nothing is written."""


class Nested(_FromRecords):
    """A table for nested records. `from` starts at the outer record, which the columns can read as `$parent`."""

    can_be_empty: bool = False
    """Whether it may be that no outer record has any of these. By default, that is reported, and no row is taken as vanished, as
    it could be a mistake in `from`."""
    parent: dict[str, str]
    """The foreign key to the outer row: each column with the outer table's column it holds, e.g. {"order_id": "id"}."""


@dataclass(frozen=True)
class Filling:
    """A place in a source's file that fills a table."""

    place: str
    table: str
    rows: Rows
    # The one its records are inside of, if they are.
    above: Filling | None

    @property
    def parent(self) -> dict[str, str]:
        return self.rows.parent if isinstance(self.rows, Nested) else {}

    @property
    def columns(self) -> set[str]:
        """The columns it fills."""
        return {*self.rows.columns, *self.parent}


class Source(_Declared):
    """A source: what to request, how to parse the response, and the tables to write."""

    schema_: str | None = Field(default=None, alias="$schema")
    """Where an editor finds the description of this format: this package's schema.json, or one that `thence schema` has printed."""
    id: str = Field(min_length=1)
    """What the source is run by."""
    name: str | None = None
    """A name for people to read."""
    request: Request
    answer: AnswerOrKind
    """The format of the response, e.g. "json", or an object with more options."""
    tables: dict[str, Table] = Field(min_length=1)
    """The tables to write, by name, in this order. Expressions in them are XPath for html and xml, and JSONata for anything else.
    They start at the record, and also know `$asked`, `$run`, `$answer` (the whole response), `$parent` (the outer record) and
    `$position` (the record's number, from 1)."""

    def fillings(self) -> Iterator[Filling]:
        """Every place that fills a table."""
        for name, table in self.tables.items():
            yield from _fillings(Filling(f"tables.{name}", name, table, None))

    @model_validator(mode="after")
    def _no_mistakes(self, info: ValidationInfo):
        known = _known(info)
        mistakes = [*self._in_request(known), *(mistake for filling in self.fillings() for mistake in self._in_filling(filling, known))]
        if mistakes:
            raise ValueError("\n".join(mistakes))
        return self

    def _in_request(self, known: Known) -> Iterator[str]:
        yield from self._in_ask("request", self.request, known)
        if (query := self.request.query_of_each) is not None:
            yield from _wrong("request.each", tables_read, query)
        if (pages := self.request.pages) is not None:
            for name, text in [("while", pages.while_), *pages.changes()]:
                yield from _wrong(f"request.pages.{name}", self.answer.expression, text)

    def _in_ask(self, place: str, ask: Ask, known: Known) -> Iterator[str]:
        for name in Ask.model_fields:
            if name != "auth":
                yield from _wrong(f"{place}.{name.rstrip('_')}", check_template, getattr(ask, name))
        if ask.by is not None and ask.by not in known.asks:
            yield f"{place}.by: {ask.by!r} is none of {', '.join(known.asks) or 'the adapters, as there are none'}"
        elif wrong := _wrongly_given(ask.with_, None if ask.by is None else known.asks[ask.by]):
            yield f"{place}.with: {wrong}"
        match ask.auth:
            case None:
                pass
            case Login() as login:
                yield from self._in_ask(f"{place}.auth", login, known)
            case Own(as_=name) if name not in known.auths:
                yield f"{place}.auth: {name!r} is none of {', '.join([*AUTHS, LOGIN, *(own for own in known.auths if own not in AUTHS)])}"
            case Own(as_=name, with_=given):
                yield from _wrong(f"{place}.auth.with", check_template, given)
                if wrong := misfit(known.auths[name].make, given, ()):
                    yield f"{place}.auth.with: {wrong}"
            case auth:
                for name, given in auth_settings(auth).items():
                    yield from _wrong(f"{place}.auth.{name}", check_template, given)

    def _in_filling(self, filling: Filling, known: Known) -> Iterator[str]:
        place, rows = filling.place, filling.rows
        if both := sorted(filling.parent.keys() & rows.columns.keys()):
            yield f"{place}: {', '.join(both)} is filled twice, as a column and as one saying which row theirs is"
        if filling.above is not None:
            yield from _missing(f"{place}.parent", filling.parent.values(), filling.above.columns)
        for name, names in {"key": rows.key, **{f"indexes.{n}": index for n, index in enumerate(rows.indexes)}}.items():
            yield from _missing(f"{place}.{name}", names, filling.columns)
        for name in rows.key:
            column = rows.columns.get(name)
            if isinstance(column, Auto | Records) or (isinstance(column, Value) and not column.in_one_value):
                yield f"{place}.key: {name} can't tell rows apart, as it is {column.format}"
        if sum(isinstance(column, Auto) for column in rows.columns.values()) > 1:
            yield f"{place}.columns: only one can be auto"
        yield from self._in_columns(f"{place}.columns", rows.columns, known)
        if isinstance(rows, Table):
            yield from _missing(f"{place}.within", rows.within, filling.columns)
        if isinstance(rows, _FromRecords):
            yield from _wrong(f"{place}.from", self.answer.expression, rows.from_)
            if rows.vanished != "keep" and not rows.key:
                yield f"{place}.vanished: without a key, no row can be told to be missing"
            if isinstance(rows.vanished, dict):
                yield from _missing(f"{place}.vanished", rows.vanished, set(rows.columns))
                for name, given in rows.vanished.items():
                    yield from _wrong(f"{place}.vanished.{name}", self.answer.expression, given)

    def _in_columns(self, place: str, columns: dict[str, Column], known: Known) -> Iterator[str]:
        for name, column in columns.items():
            if not isinstance(column, Auto):
                yield from _wrong(f"{place}.{name}.from", self.answer.expression, column.from_)
            if isinstance(column, Records):
                yield from _missing(f"{place}.{name}.key", column.key, set(column.columns))
                yield from self._in_columns(f"{place}.{name}.columns", column.columns, known)
                for inner, its in column.columns.items():
                    if isinstance(its, Auto) or its.once:
                        what = "auto" if isinstance(its, Auto) else "once"
                        yield f"{place}.{name}.columns.{inner}: only a table's own column can be {what}"
            elif isinstance(column, Value):
                if column.format not in known.formats:
                    yield f"{place}.{name}.format: {column.format!r} is none of {', '.join(known.formats)}"
                    continue
                for more, of in MORE.items():
                    if getattr(column, more) is not None and column.format not in of:
                        yield f"{place}.{name}.{more}: a column of {column.format} has none"
                if column.cut_to is not None and column.cut_to not in CUT_TO:
                    yield f"{place}.{name}.cut_to: {column.cut_to!r} is none of {', '.join(CUT_TO)}"
                if wrong := _wrongly_given(column.with_, None if column.format in FORMATS else column.holds.read):
                    yield f"{place}.{name}.with: {wrong}"


def _fillings(filling: Filling) -> Iterator[Filling]:
    yield filling
    yield from _in_columns(f"{filling.place}.columns", filling.rows.columns)
    for name, nested in filling.rows.tables.items():
        yield from _fillings(Filling(f"{filling.place}.tables.{name}", name, nested, filling))


def _in_columns(place: str, columns: dict[str, Column]) -> Iterator[Filling]:
    for name, column in columns.items():
        if isinstance(column, Row):
            yield from _fillings(Filling(f"{place}.{name}", column.table, column, None))
        elif isinstance(column, Records):
            yield from _in_columns(f"{place}.{name}.columns", column.columns)


def auth_settings(auth: Key | Bearer | Basic | Digest | Own) -> dict[str, JsonValue]:
    """What a file says of a way to be let in, by name."""
    return auth.with_ if isinstance(auth, Own) else {name: getattr(auth, name) for name in type(auth).model_fields if name != "as_"}


def _wrongly_given(given: Mapping[str, object], adapter: object | None) -> str | None:
    """What is wrong with what is given an adapter by name (None: there is none it could be for)."""
    if adapter is not None:
        return misfit(adapter, given)
    return f"only an adapter is given something: {', '.join(given)}" if given else None


def described(known: Known) -> dict[str, Any]:
    """The JSON schema of a source's file, with an app's own names among those it can use."""
    names = {tuple(READERS): list(known.readers), tuple(FORMATS): list(known.formats)}

    def named(part: Any) -> Any:
        if isinstance(part, list):
            return [named(each) for each in part]
        if not isinstance(part, dict):
            return part
        its = {name: named(each) for name, each in part.items()}
        return {**its, "enum": names.get(tuple(its["enum"]), its["enum"])} if isinstance(its.get("enum"), list) else its

    schema = named(Source.model_json_schema())
    asks = [schema["$defs"][ask]["properties"] for ask in ("Login", "Request")]
    if known.asks:
        for ask in asks:
            ask["by"]["enum"] = list(known.asks)
    if own := [name for name in known.auths if name not in AUTHS]:
        schema["$defs"]["Own"]["properties"]["as"]["enum"] = own
    else:
        del schema["$defs"]["Own"]
        for ask in asks:
            ask["auth"]["anyOf"][0]["oneOf"].remove({"$ref": "#/$defs/Own"})
    return schema


def _wrong(place: str, check: Callable[[Any], object], given: object) -> Iterator[str]:
    try:
        check(given)
    except ValueError as error:
        yield f"{place}: {error}"


def _missing(place: str, names: Iterable[str], there: set[str]) -> Iterator[str]:
    if missing := [name for name in names if name not in there]:
        yield f"{place}: there is no column {', '.join(missing)}"
