# Running

- [Command line](#command-line)
- [Python](#python)
- [The report](#the-report)
- [Monitoring](#monitoring)
- [What happens in a run](#what-happens-in-a-run)
- [Database](#database)

## Command line

```sh
thence run                    # every source in sources/, each after those it needs
thence run releases sales     # some of them
thence run --sources folder --database postgresql+psycopg2://…   # default: sources/ and $DATABASE_URL
thence run --at-once 3        # at most 3 side by side, instead of 10
thence run --adapters shop.adapters:ADAPTERS                     # with a dict of your own adapters
```

The exit code is 1 if anything failed.

## Python

```python
from thence import Sources

sources = Sources("sources", user_agent="my-app/1.0", zone="Europe/Berlin")
report = sources.run("releases", "postgresql+psycopg2://user:password@localhost/app")
```

`user_agent` is sent to servers, and `zone` is the time zone of `run.date` and `run.time`. If a file has a mistake, `Sources(…)` raises
a `ValueError` that lists all of them.

| `sources.` | |
|---|---|
| `run(id, database)` | Runs a source and returns its report, or `None` if the source is already running. `database` is a SQLAlchemy URL or engine |
| `run_all(ids, database)` | Runs several sources side by side, each after those it needs. Yields each `id, report` as soon as it is done, so loop over it |
| `states(database)` | How each source is doing, see [monitoring](#monitoring) |
| `prepare(database)` | Creates the tables of all sources, so that your app can query them before the first run |
| `needs(id)` | The ids of the sources that fill the tables this one reads |
| `ordered(ids)` | These ids, each after those it needs |
| `schema()` | The JSON schema of a source file, with your own adapters |
| `tables` | All tables by name, with their columns and keys, e.g. to generate your framework's models |

`Sources` is also a read-only dict of the files: `sources["releases"].name`.

`run_all` uses a database connection per running source, so it runs at most 10 at once. Change that with `at_once`.

## The report

| `report.` | Has |
|---|---|
| `tables` | For each table: how many `rows` the source has, and how many of them are `new`, `changed` or `gone` |
| `failed` | What couldn't be fetched or written, and why. Its rows are as they were |
| `problems` | Values of the wrong type, foreign keys without a row, columns that no record has a value for, skipped records |
| `unused` | Fields of the records that the file doesn't mention |

Look at `problems` and `unused` after writing a new file. A misspelled or renamed field shows up in both.

No secrets end up in a report: for an unexpected error, it only has the error's type. The log has the details.

## Monitoring

A run with many requests can take hours. Its progress is in the table `thence_run`, so any process can look it up:

```python
state = sources.states("postgresql+psycopg2://user:password@localhost/app")["releases"]
```

| `state.` | |
|---|---|
| `running`, `started` | Whether it is running, and when the last run started |
| `done`, `of` | While it is running: how many of its items are done, and how many there are |
| `waits_for` | The sources it is waiting for, as they use the same tables |
| `waits_until` | Until when it is waiting for a server, after a rate limit or a missing response |
| `ended`, `failed`, `report` | When the last finished run ended, whether it failed, and its report |
| `as_of` | When the last successful run started: the tables are as of then |

## What happens in a run

1. **It takes its turn.** If the source is already running, the new run is dropped. If another source uses the same tables, it waits
   for that one. Into SQLite, only one source writes at a time.
2. **It creates missing tables** and adds missing columns. It changes nothing else about a table.
3. **It sends one request after the other.** Each response is written in one transaction: as a whole, or not at all.
4. **It looks for [rows that are gone](tables.md#rows-that-are-gone).**

A source that reads other sources' tables, in a query or with a foreign key, can only run once those have succeeded at least once.
Until then its run fails and says so.

You can kill a run at any time. Its locks go with the process, so there is nothing to clean up. On PostgreSQL they are advisory locks,
for SQLite they are empty files in a folder such as `app.sqlite3-locks`.

## Database

PostgreSQL 15 or newer, with a driver such as `psycopg2-binary` or `psycopg[binary]`, or SQLite, which needs none.

With PgBouncer in between, use `pool_mode = session`, as the locks belong to a connection.
