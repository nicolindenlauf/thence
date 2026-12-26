"""What an app can add of its own, under names that its sources' files use: ways to ask, to be let in, to read an answer, and
what a column can hold. The built-in ones are made alike."""

import inspect
from collections.abc import Callable, Mapping
from contextlib import AbstractContextManager

import httpx2

from thence.answers import READERS, Reader
from thence.auth import AUTHS, LOGIN, Auth
from thence.formats import FORMATS, PLAIN, Format, with_several

# Asks for something: it is given the request, and gives back a response, or only what is in it (None: there is nothing). What a
# file says under `with` comes along by name.
Asks = Callable[..., httpx2.Response | str | bytes | None]
# One that has to be opened and closed, e.g. a browser, is one while it is open.
Adapter = Asks | AbstractContextManager[Asks] | Auth | Reader | Format


class Known:
    """What files can name: the built-in ways to be let in and to read an answer and what is built in for a column to hold, with
    an app's own, and the app's own ways to ask."""

    def __init__(self, adapters: Mapping[str, Adapter]) -> None:
        self.asks: dict[str, Asks | AbstractContextManager[Asks]] = {}
        own: dict[str, Format] = {}
        self.auths, self.readers = dict(AUTHS), dict(READERS)
        for name, adapter in adapters.items():
            if name in {*AUTHS, LOGIN, *READERS, *FORMATS}:
                raise ValueError(f"adapters: {name} is built in, so none can have that name")
            if isinstance(adapter, Auth):
                self.auths[name] = adapter
            elif isinstance(adapter, Reader):
                self.readers[name] = adapter
            elif isinstance(adapter, Format):
                own[name] = adapter
            elif callable(adapter) or isinstance(adapter, AbstractContextManager):
                self.asks[name] = adapter
            else:
                raise TypeError(f"adapters: {name} is no Auth, no Reader, no Format, and nothing that can be called")
        self.formats = {**FORMATS, **with_several(own)}
        self.in_one_value = (*PLAIN, *own)


BUILT_IN = Known({})


def misfit(function: object, given: Mapping[str, object], first: tuple = (None,)) -> str | None:
    """What is wrong with what a file gives a function by name, if anything is. `first`: what stands for what it is given besides,
    before that (e.g. an answer to read)."""
    if not callable(function):
        return None
    try:
        signature = inspect.signature(function)
    # Some that aren't written in Python don't say what they take.
    except ValueError:
        return None
    try:
        signature.bind(*first, **given)
    except TypeError as error:
        return str(error)
    return None
