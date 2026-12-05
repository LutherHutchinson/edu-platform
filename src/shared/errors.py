class AppError(Exception):
    code = "error"


class ValidationError(AppError):
    code = "validation"


class Forbidden(AppError):
    code = "forbidden"
