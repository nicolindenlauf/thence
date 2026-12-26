# Roadmap

Open work only, in this order. What of it users run into is also in docs/limits.md.

## 1. Runs

1. **A longest time for a run.** One that hangs (an adapter, a server that sends a byte at a time) is never over, so its
   source doesn't run any more.
2. **A server that tells one run to wait** is still asked by the others that run beside it, until it tells them too.
3. **The pause between two requests** holds within one process: two that ask the same server know nothing of each other.
4. **A server that says in a header of its own when to come back,** as GitHub does for its hourly limit (`x-ratelimit-reset`): only
   `Retry-After` is read. That can also be later than the 15 minutes that a run waits at most.

## 2. Being let in

1. **`oauth2`** as a kind of its own, which gets its token and renews it before it expires. Now it is a `login` written
   out, made again once a request is refused.
   - The client's name and password in a header or in the form, as servers want either.
   - Refresh tokens that change with each use: they have to be kept between two runs, so there would be a secret in the
     database.
2. **One login for several sources** of the same site. Now each says it on its own, and each run logs in anew.
3. **A login that needs something out of a page,** e.g. a form with a token of its own in it: `${login.…}` only reads
   JSON. Now it takes an adapter.

## 3. Later

- **A history:** only the last run of each source is kept.
- **MySQL and others:** each needs its own locks (locks.py), and another type for texts in a key, which they can't index
  as `TEXT`.
