import sys

try:
    import icu  # noqa: F401
except ImportError:
    # PyICU's native libraries are not loadable in this environment; fall
    # back to a pure-Python transliteration stub so normality can be used.
    try:
        from tests import icu_stub
    except ImportError:
        import icu_stub  # type: ignore

    sys.modules["icu"] = icu_stub
