# Requests

`request` has a `url`, and optionally a `method`, `query`, `headers` and a body: `json`, `form` or `text`. Local files work too,
as `file:///…` (on Windows `file:///C:/…`).

- [Placeholders](#placeholders)
- [Several requests](#several-requests)
- [Authentication](#authentication)
- [Pagination](#pagination)
- [Rate limits and retries](#rate-limits-and-retries)
- [Errors](#errors)
- [Redirects](#redirects)

## Placeholders

Any text in a request can have placeholders:

| | Is |
|---|---|
| `${asked.…}` | A value of the current item, see [several requests](#several-requests) |
| `${run.date}`, `${run.time}` | When the run started |
| `${env.…}` | An environment variable. Keep secrets there, not in the file |
| `${login.…}` | A value from the response of the [login](#authentication) |

Values inserted into the URL are escaped, slashes too. A `url` that is nothing but one placeholder is used as it is.

## Several requests

`each` sends a request for each of several items. Either for every combination of some values:

```json
{
  "request": {
    "url": "https://example.com/sales",
    "query": { "year": "${asked.year}", "shop": "${asked.shop}" },
    "each": { "year": [2025, 2026], "shop": ["north", "south"] }
  }
}
```

or for every row of a database query, e.g. on a table that another source fills:

```json
{
  "request": {
    "url": "https://example.com/products/${asked.id}",
    "each": "select id from product where not gone"
  }
}
```

Thence sees which tables the query reads, and runs the sources that fill them first.

### Incremental sync

A query can also look up where the last run ended, to request only what is new. The table then needs `"can_be_empty": true`, as
there may be nothing new:

```json
{
  "request": {
    "url": "https://example.com/sales",
    "query": { "after": "${asked.last}" },
    "each": "select coalesce(max(id), 0) as last from sale"
  }
}
```

## Authentication

| With | In `request` |
|---|---|
| An API key in a header | `"auth": { "as": "key", "header": "X-Api-Key", "key": "${env.KEY}" }` |
| An API key in the URL | `"auth": { "as": "key", "query": "api_key", "key": "${env.KEY}" }` |
| A bearer token | `"auth": { "as": "bearer", "token": "${env.TOKEN}" }` |
| Basic authentication | `"auth": { "as": "basic", "name": "${env.NAME}", "password": "${env.PASSWORD}" }` |
| Digest authentication | `"auth": { "as": "digest", "name": "${env.NAME}", "password": "${env.PASSWORD}" }` |
| A login request, e.g. OAuth 2 | A `login`, see below |
| Anything else, e.g. AWS | [An adapter](adapters.md) |

Prefer a header over the URL for a key: [httpx2](https://pydantic.dev/docs/httpx2/guides/logging/), which sends the requests,
logs every URL at level INFO.

### Login requests and OAuth 2

A `login` is sent before all other requests, and they can use its response. This is OAuth 2 with client credentials:

```json
{
  "request": {
    "url": "https://example.com/sales",
    "headers": { "Authorization": "Bearer ${login.access_token}" },
    "auth": {
      "as": "login",
      "url": "https://example.com/oauth/token",
      "form": {
        "grant_type": "client_credentials",
        "client_id": "${env.CLIENT_ID}",
        "client_secret": "${env.CLIENT_SECRET}"
      },
      "answer": "json"
    }
  }
}
```

Cookies set by the login are sent along. After an HTTP 401, the login is repeated once. A login can have an `auth` of its own, even
another login.

## Pagination

`pages` says how to request the next page. Its texts are [expressions](parsing.md#expressions) over the page just read:

| The API has | In `request` |
|---|---|
| The next page's URL in the response | `"pages": { "url": "links.next" }` |
| The next page's URL in a `Link` header | `"pages": { "url": "$links.next.url" }` |
| A cursor | `"pages": { "query": { "cursor": "next_cursor" } }` |
| Page numbers and a total | `"pages": { "while": "$page <= total_pages", "query": { "page": "$page" } }` |
| Offsets, with 100 items per page | `"pages": { "while": "$count(items) = 100", "query": { "offset": "($page - 1) * 100" } }` |
| A cursor in the body, as GraphQL has | `"pages": { "json": { "variables": { "after": "data.items.pageInfo.endCursor" } } }` |

`$page` is the number of the next page. The last page is where an expression finds nothing, or `while` isn't true. All pages
together are read as one response. For a web page these are XPath expressions, as in the
[scraping example](parsing.md#scraping-a-web-page).

## Rate limits and retries

- **Requests to the same server are at least `pause` seconds apart,** one second by default. That holds across all sources of a
  process, also when they run side by side: `"pause": 5`.
- **A request is retried** on HTTP 429, 502, 503 and 504, and if there is no response within 30 seconds (`timeout`). It is sent up
  to four times. Before each retry, Thence waits as long as the server's `Retry-After` header says, or a minute.
- **Other statuses to retry on** go into `wait_on`. GitHub, for example, also answers with 403 when a rate limit is exceeded:
  `"wait_on": [403]`.

## Errors

A failed request doesn't undo or stop the others. It is listed in the [report](running.md#the-report), and its rows stay as they were:

| What happened | What Thence does |
|---|---|
| A status in `none_on`, e.g. `"none_on": [404]` | There is no data for this item, which isn't an error |
| Still a rate limit or no response after all retries | The item failed, and the run goes on. After three in a row, the run ends |
| HTTP 401, or a failed login | The run ends, as every other request would be refused too |
| The server asks to wait for more than 15 minutes | The run ends |
| Any other HTTP error | The item failed, and the run goes on |
| A placeholder without a value, or an invalid URL | The item failed without a request, and the run goes on |

If a run ends early, the report also lists the items that weren't requested.

## Redirects

Redirects are followed. If one leads to another server, as many downloads do, that server only gets the URL: no headers from the file,
no authentication and no body. A redirect that would have to take the body to another server fails.
