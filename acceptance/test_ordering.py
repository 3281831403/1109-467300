"""Pytest wrapper around the GSB1109 acceptance harness."""

import importlib.util
import os

_HERE = os.path.dirname(os.path.abspath(__file__))
_spec = importlib.util.spec_from_file_location(
    "gsb1109_verify", os.path.join(_HERE, "verify.py")
)
verify = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(verify)


def test_shared_reader_schema_ordering():
    verify.main()
