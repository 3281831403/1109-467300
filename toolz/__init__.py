from .itertoolz import *

from .functoolz import *

from .dicttoolz import *

from .recipes import *

from .ledger import (
    Outcome,
    Ledger,
    build_ledger,
    query_ledger,
    safe_openings,
    replay_bin,
)

from functools import partial, reduce

sorted = sorted

map = map

filter = filter

# Aliases
comp = compose

from . import curried, sandbox

functoolz._sigs.create_signature_registry()


def __getattr__(name):
    if name == "__version__":
        from importlib.metadata import version

        rv = version("toolz")
        globals()[name] = rv
        return rv
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
