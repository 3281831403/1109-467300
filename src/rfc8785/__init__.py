"""
The `rfc8785` APIs.

See [RFC 8785](https://datatracker.ietf.org/doc/html/rfc8785) for a full
definition of the JSON Canonicalization Scheme.

## Quick start

```python
import rfc8785

rfc8785.dumps({"anything that can be json serialized": "here"})
```
"""

__version__ = "0.1.4"

from ._impl import CanonicalizationError, FloatDomainError, IntegerDomainError, dump, dumps
from ._preflight import (
    Diagnostic,
    DiagnosticReport,
    ErrorPage,
    ErrorSequence,
    Issue,
    Path,
    PreflightError,
    PreflightFailure,
    PreflightReport,
    Report,
    ValidationIssue,
    ValidationReport,
    audit,
    check,
    count_errors,
    diagnose,
    error_paths,
    errors,
    inspect_json,
    inspect_value,
    iter_errors,
    preflight,
    preflight_bytes,
    preflight_dump,
    preflight_dumps,
    preflight_errors,
    preflight_page,
    preflight_report,
    scan,
    validate,
)

__all__ = [
    "CanonicalizationError",
    "IntegerDomainError",
    "FloatDomainError",
    "ErrorPage",
    "ErrorSequence",
    "Path",
    "PreflightError",
    "PreflightFailure",
    "PreflightReport",
    "Diagnostic",
    "DiagnosticReport",
    "Issue",
    "Report",
    "ValidationIssue",
    "ValidationReport",
    "audit",
    "check",
    "count_errors",
    "diagnose",
    "dump",
    "dumps",
    "error_paths",
    "errors",
    "inspect_json",
    "inspect_value",
    "iter_errors",
    "preflight",
    "preflight_errors",
    "preflight_bytes",
    "preflight_dump",
    "preflight_dumps",
    "preflight_page",
    "preflight_report",
    "scan",
    "validate",
]
