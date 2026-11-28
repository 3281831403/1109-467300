from dataclasses import dataclass
from typing import Optional


@dataclass(frozen=True)
class RunHandoff:
    """An explicit handoff sheet of an accepted upstream run.

    When a (dependency) start condition turns true it accepts specific
    upstream run(s). A ``RunHandoff`` pins such an accepted run so that
    arguments of the dependent task (ie. ``Return``) are resolved from
    exactly this run once the task actually starts, instead of silently
    re-picking whatever run of the same task happens to be the latest
    at parameter materialization time.

    Attributes
    ----------
    task_name : str
        Name of the upstream task the accepted run belongs to.
    action : str
        The log action the condition accepted (ie. ``'success'``).
    created : float
        Timestamp of the accepted log record.
    run_id : str, optional
        Run identifier of the accepted run. May be None if the
        task logs do not track run ids.
    """

    task_name: str
    action: str
    created: float
    run_id: Optional[str] = None
