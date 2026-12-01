"""Data structures describing the outcome of a pipeline preview."""
from __future__ import annotations

from dataclasses import dataclass, field


@dataclass(frozen=True)
class ReadRecord:
    """A single ``pypyr.steps.fileRead`` location the preview reached.

    Attributes:
        path: file path resolved relative to the pipeline directory. Any
              substitution token that could not be resolved is left in place
              in ``{token}`` form.
        group: step-group containing the read.
        step_index: zero-based index of the step inside its group.
        line: one-based yaml line number when available, else None.
        condition: readable conjunction of the clauses guarding this read.
                   Empty string means the read is unconditional.
        witness: concrete input assignment that reaches the read, or None if
                 no satisfying assignment could be derived.
        unresolved_tokens: substitution tokens in the path with no known
                           value on any reaching path.
        free_variables: condition names the intake did not pin down. When
                        empty, the read is forced by the known inputs and is
                        classified as unconditional even if its switch path
                        carried clauses.
    """

    path: str
    group: str
    step_index: int
    line: int | None
    condition: str
    witness: dict | None
    unresolved_tokens: tuple = field(default_factory=tuple)
    free_variables: tuple = field(default_factory=tuple)


@dataclass(frozen=True)
class UnknownRegion:
    """A point beyond which reads can no longer be determined.

    Attributes:
        group: step-group containing the opaque step.
        step_index: zero-based index of the step inside its group.
        line: one-based yaml line number when available, else None.
        step_name: the step that broke static analysis.
        reason: why analysis stops here.
        affected_keys: context names the step might overwrite, when that can
                       be inferred from the step's ``in`` block.
        reads_before: paths already proven reachable before this point.
    """

    group: str
    step_index: int
    line: int | None
    step_name: str
    reason: str
    affected_keys: tuple
    reads_before: tuple


@dataclass
class PreviewResult:
    """The classified set of files a pipeline may open.

    Attributes:
        unconditional: reads that happen on every runnable path.
        conditional: reads that only happen under stated input conditions,
                     each paired with a witness configuration.
        unknown_regions: opaque steps after which downstream reads cannot be
                         judged.
    """

    unconditional: list = field(default_factory=list)
    conditional: list = field(default_factory=list)
    unknown_regions: list = field(default_factory=list)

    def all_paths(self):
        """Return every resolved path the preview found, in encounter order."""
        seen = []
        for record in self.unconditional + self.conditional:
            if record.path not in seen:
                seen.append(record.path)
        return seen
