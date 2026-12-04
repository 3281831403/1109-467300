"""重建入口的异常类型。"""


class RebuildError(Exception):
    """重建规划阶段的通用错误（缺许可、字节无主等）。"""


class LayoutConflictError(RebuildError):
    """所有批准目标区间都与已占用物理字节冲突，无可行布局。"""

    def __init__(self, message, attempts=None):
        super().__init__(message)
        self.attempts = list(attempts or [])


class PendingFieldError(RebuildError):
    """原字段材料未给足，禁止凭原卷暗取缺字。"""

    def __init__(self, message, pending=None):
        super().__init__(message)
        self.pending = list(pending or [])
