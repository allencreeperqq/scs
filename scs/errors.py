class SCSError(Exception):
    """所有業務錯誤的基底類別；訊息為可直接顯示給職員的中文。"""


class AuthError(SCSError):
    pass


class PermissionDenied(SCSError):
    pass


class ValidationError(SCSError):
    pass


class ReadOnlyError(SCSError):
    pass


class ConflictError(SCSError):
    def __init__(self, reasons):
        self.reasons = list(reasons)
        super().__init__("；".join(self.reasons))
