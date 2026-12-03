# Kaitai Struct: runtime library for Python

[![PyPI](https://img.shields.io/pypi/v/kaitaistruct)](https://pypi.org/project/kaitaistruct/)
[![PyPI - Python Version](https://img.shields.io/pypi/pyversions/kaitaistruct)](https://pypi.org/project/kaitaistruct/#:~:text=Programming%20Language)

This library implements Kaitai Struct API for Python.

[Kaitai Struct](https://kaitai.io/) is a declarative language used for
describe various binary data structures, laid out in files or in memory:
i.e. binary file formats, network stream packet formats, etc.

It is similar to [Python's Construct 2.10](https://construct.readthedocs.io/en/latest/)
but it is language-agnostic. The format description is done in YAML-based .ksy
format, which then can be compiled into a wide range of target languages.

Further reading:

* [About Kaitai Struct](https://kaitai.io/)
* [About API implemented in this library](https://doc.kaitai.io/stream_api.html)
* [Python-specific notes](https://doc.kaitai.io/lang_python.html) in KS
  documentation discuss installation and usage of this runtime

## Bit provenance tracking

The companion module `bitprovenance.py` (not required for normal parsing)
adds an opt-in tracing layer for archival verification: it records, for
every selected field, which physical bits of the original byte string were
actually consumed, in which order, and through which chain of substream
windows and byte transforms (periodic XOR with a published key table,
per-byte rotate-left) they were delivered — without producing a decoded
copy of the original data. Unrecognized transforms are never guessed:
tracing through them raises `UnknownTransformError`. See the module
docstring and `tests/test_bitprovenance.py` for usage.
