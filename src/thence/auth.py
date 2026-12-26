"""How a request is let in: the built-in kinds, and an app's own.

Each is what httpx2 takes as its `auth`: it adds to a request what lets it in, and may make others for that, before or after."""

from collections.abc import Callable
from dataclasses import dataclass

import httpx2


@dataclass(frozen=True)
class Auth:
    """A way to be let in."""

    make: Callable[..., httpx2.Auth]
    """Makes it, as httpx2 has it (httpx2.Auth), of what a file says: what is under `with` there comes along by name. It is made
    once for a run, so it can keep what a server has told it, e.g. a token."""


def _key(key: str, header: str | None, query: str | None) -> httpx2.Auth:
    def add(request: httpx2.Request) -> httpx2.Request:
        if header is not None:
            request.headers[header] = key
        if query is not None:
            request.url = request.url.copy_merge_params({query: key})
        return request

    return httpx2.FunctionAuth(add)


# By their names; what each is given is what its file has to say of it (see thence.source: Key, Bearer, Basic, Digest).
AUTHS: dict[str, Auth] = {
    "key": Auth(_key),
    "bearer": Auth(lambda token: _key(f"Bearer {token}", "Authorization", None)),
    "basic": Auth(lambda name, password: httpx2.BasicAuth(name, password)),
    "digest": Auth(lambda name, password: httpx2.DigestAuth(name, password)),
}
# The one that is a request of the file's own: others can use its answer, so it is made before they are.
LOGIN = "login"
