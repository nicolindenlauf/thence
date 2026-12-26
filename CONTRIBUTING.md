# Contributing

You need [uv](https://docs.astral.sh/uv/). These have to pass:

```sh
uv run pytest                                              # on SQLite
THENCE_POSTGRESQL=postgresql+psycopg2://… uv run pytest    # and on PostgreSQL
uv run ruff format && uv run ruff check && uv run ty check
```

After a change to the format of the files, regenerate the schema: `uv run thence schema > schema.json`. The examples in the README and
in `docs/` are tested too.

## Where things are

| `src/thence/` | |
|---|---|
| `sources.py` | What an app uses: the folder of files, and running them |
| `source.py` | The format of a file |
| `run.py` | A run: from a response to the rows, and the report |
| `runs.py`, `locks.py` | Whose turn it is, and how each source is doing |
| `asking.py`, `auth.py` | Requests: authentication, pagination, retries |
| `answers.py`, `expressions.py`, `formats.py` | Response formats, expressions, column formats |
| `queries.py` | Which tables a database query reads |
| `adapters.py` | What an app adds of its own |
| `shapes.py`, `database.py` | The tables that all files describe together, and those in the database |

## Releasing

1. Set the version with `uv version 0.3.0`, and in the schema's address in `docs/source-files.md`, which has the version's tag in it.
2. Say in `CHANGELOG.md` what changes for users. The tests check that the version is there, and in the address.
3. Commit and push. Once CI is green, push a tag: `git tag v0.3.0 && git push origin v0.3.0`.

GitHub then runs all checks once more and uploads the package to PyPI. After that, give the tag a release entry on GitHub with the new part of
the changelog.
