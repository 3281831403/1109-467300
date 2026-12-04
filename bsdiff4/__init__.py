import bsdiff4.core as core  # type: ignore
from bsdiff4.format import (diff, patch, file_diff, file_patch,
                            file_patch_inplace)
from bsdiff4.evidence import (History, Patch, SignedByte, Window, Gap,
                              Conflict, Readback, HistoryError,
                              resolve_window, build_window_files,
                              load_history)


__version__: str = core.BSDIFF4_VERSION

__all__ = ["diff", "patch", "file_diff", "file_patch", "file_patch_inplace",
           "History", "Patch", "SignedByte", "Window", "Gap", "Conflict",
           "Readback", "HistoryError", "resolve_window",
           "build_window_files", "load_history"]


def test(verbosity=1):
    """test(verbosity=1) -> TextTestResult

    Run self-test, and return `unittest.runner.TextTestResult` object.
    """
    from bsdiff4.tests import run
    return run(verbosity=verbosity)
