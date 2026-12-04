from .unlzw import unlzw

__version__ = "0.2.3"

_AUDIT_EXPORTS: tuple[str, ...] = (
    "audit_bytes",
    "audit_file",
    "emit_minimal_copy",
    "AuditReport",
    "AuditError",
    "CandidateVerdict",
    "Divergence",
    "Rejection",
    "Position",
    "DEFAULT_APPROVED_WIDTHS",
    "ALL_HEADER_WIDTHS",
)

__all__ = ["unlzw", *_AUDIT_EXPORTS]


def __getattr__(name: str):
    if name in _AUDIT_EXPORTS:
        from . import audit

        return getattr(audit, name)
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def __dir__() -> list[str]:
    return sorted(set(globals()) | set(_AUDIT_EXPORTS))
