# Thence

**Sync APIs, CSV files and web pages into your database, with one JSON file per source.**

The file says what to request and which tables to fill. Thence does the rest: authentication, pagination, rate limits and
retries, creating the tables, and upserting only what is new or has changed. There is no server to run, just a Python
package and your SQLite or PostgreSQL database.

```
$ thence run releases --database sqlite:///app.db
releases: release: 59 rows, 59 new, 0 changed, 0 gone
releases: download: 77 rows, 77 new, 0 changed, 0 gone
```

## Quick start

```sh
pip install thence
```

It needs Python 3.14 or newer. For PostgreSQL, also install a driver such as `psycopg2-binary`.

Save this as `sources/releases.jsonc`. It gets the releases of two projects from GitHub, and each release's downloads into a
second table:

```jsonc
{
  "id": "releases",
  "request": {
    "url": "https://api.github.com/repos/pallets/${asked.project}/releases",
    "each": { "project": ["flask", "jinja"] },  // one request per project
    "pages": { "url": "$links.next.url" }       // follow the Link header to the next page
  },
  "answer": "json",
  "tables": {
    "release": {
      "from": "$",                              // every item of the response is a row
      "key": ["project", "tag"],
      "columns": {
        "project":   { "from": "$asked.project", "format": "text" },
        "tag":       { "from": "tag_name", "format": "text" },
        "published": { "from": "published_at", "format": "time" }
      },
      "tables": {
        "download": {
          "from": "assets",                     // a list inside of each release
          "parent": { "project": "project", "tag": "tag" },
          "key": ["project", "tag", "file"],
          "columns": {
            "file":  { "from": "name", "format": "text" },
            "count": { "from": "download_count", "format": "int" }
          }
        }
      }
    }
  }
}
```

Run it with the command above. Run it again, and only what is new or has changed is written.

In an app, it is a function call. When to make it is up to you: a cron job, a task queue, a button.

```python
from thence import Sources

sources = Sources("sources")
report = sources.run("releases", "sqlite:///app.db")
```

## What it can do

- **Read** JSON, NDJSON, CSV, XML, HTML and plain text, with [JSONata](https://docs.jsonata.org) or XPath expressions.
- **Log in** with API keys, bearer tokens, basic and digest authentication, or a login request such as OAuth 2 client credentials.
- **Request** page after page, one item after another, or one URL per row of a database query.
- **Write** nested records, foreign keys, JSON columns and every version of a record.
- **Notice rows that are gone** from the source, to keep, delete or mark them.
- **Report what is off.** A value of the wrong type, a field that was renamed or an unknown foreign key is reported, never guessed.
- **Run side by side,** in the right order and without overlapping, even across processes.
- **Be extended** with your own Python functions for requests, authentication, parsing and column types.

## Is it for you?

**Yes,** if your app needs data from elsewhere in its own database, and you'd otherwise write and maintain a script for each source.

**Look elsewhere** if you want ready-made connectors or a data warehouse as the target ([Airbyte](https://docs.airbyte.com),
[dlt](https://dlthub.com/docs/intro)), if a response doesn't fit into memory, or if you need thousands of requests a minute:
Thence sends one request at a time to each server. See all [limits](https://github.com/nicolindenlauf/thence/blob/HEAD/docs/limits.md).

## Documentation

| | |
|---|---|
| [Source files](https://github.com/nicolindenlauf/thence/blob/HEAD/docs/source-files.md) | The structure of a file, comments, and completion in your editor |
| [Requests](https://github.com/nicolindenlauf/thence/blob/HEAD/docs/requests.md) | Placeholders, authentication, pagination, rate limits, retries and errors |
| [Parsing](https://github.com/nicolindenlauf/thence/blob/HEAD/docs/parsing.md) | Response formats, expressions, and scraping a web page |
| [Tables](https://github.com/nicolindenlauf/thence/blob/HEAD/docs/tables.md) | Upserts, column types, foreign keys, nested records, and rows that are gone |
| [Running](https://github.com/nicolindenlauf/thence/blob/HEAD/docs/running.md) | The command line, the Python API, reports and monitoring |
| [Adapters](https://github.com/nicolindenlauf/thence/blob/HEAD/docs/adapters.md) | Your own Python code, e.g. to open pages in a browser |
| [Limits](https://github.com/nicolindenlauf/thence/blob/HEAD/docs/limits.md) | What it can't do yet |

What's new is in the [changelog](https://github.com/nicolindenlauf/thence/blob/HEAD/CHANGELOG.md). Bugs and ideas are welcome as [issues](https://github.com/nicolindenlauf/thence/issues). To work on it, see
[CONTRIBUTING.md](https://github.com/nicolindenlauf/thence/blob/HEAD/CONTRIBUTING.md).
