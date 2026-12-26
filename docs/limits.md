# Limits

**Speed and size**

- A response, with all its pages, has to fit into memory.
- Requests to the same server are sent one at a time.
- The `pause` between them only holds within one process. Two processes don't know of each other's requests.
- After a rate limit, a run waits as long as the `Retry-After` header says, but no more than 15 minutes. GitHub's hourly limit has its end
  in a header of its own, `x-ratelimit-reset`, so a run that exceeds it fails instead of waiting.

**Authentication**

- A login that needs a value from a page, such as a CSRF token in a form, needs an [adapter](adapters.md). So do OAuth 2 refresh tokens
  that change with each use.
- Sources of the same site can't share a login. Each logs in on its own.

**Runs**

- There is no time limit for a run. One that hangs, e.g. on a server that sends a byte at a time, blocks its source until the process ends.
- Only the last run of each source is kept, not a history.
- Only PostgreSQL and SQLite are supported.

**JSONata**

[jsonata-python](https://github.com/rayokota/jsonata-python), which evaluates the expressions, has two known bugs:

- An index after an index that is a variable is ignored: write `(a[$i])[0]` instead of `a[$i][0]`.
- `$formatNumber` rounds halves differently: 0.125 becomes 0.13, not 0.12.
