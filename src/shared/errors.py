class AppError(Exception):
    code = "error"


class ValidationError(AppError):
    code = "validation"


class Forbidden(AppError):
    code = "forbidden"


class Unauthenticated(AppError):
    code = "unauthenticated"


class NotFound(AppError):
    code = "not_found"


class Conflict(AppError):
    code = "conflict"


class RateLimited(AppError):
    code = "rate_limited"
