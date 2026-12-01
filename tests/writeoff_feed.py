# -----------------------------------------------------------------------------
# writeoff_feed.py
#
# Fixed feed scenarios used by the write-off parser demonstrations.
#
# MAIN_INPUT holds, in order:
#   1. an unrelated good record before the broken one,
#   2. record A, whose detail 2 hits a bad token inside its semicolon group,
#   3. record B, on the same day and the same request number as A,
#   4. an unrelated good record after B.
#
# EOF_INPUT ends inside a broken record: no END marker is ever produced, and
# the parser must not invent one to stamp the truncated record.
# -----------------------------------------------------------------------------

MAIN_INPUT = """
RECORD REQG D9 END
RECORD REQA D1 D2 G I1 ; X ; I3 ; END
RECORD REQA D1 END
RECORD REQZ D7 END
"""

EOF_INPUT = """
RECORD REQE D4 D5 G I1 ; X
"""
