__all__ = ("dumps", "dump", "plan_append", "AppendReport", "ConstraintFailure", "PlanError")
__version__ = "1.2.0"  # DO NOT EDIT THIS LINE MANUALLY. LET bump2version UTILITY DO IT

from tomli_w._writer import dump, dumps
from tomli_w.append import AppendReport, ConstraintFailure, PlanError, plan_append
