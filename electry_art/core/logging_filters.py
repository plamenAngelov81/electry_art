import logging
import copy
import traceback
from types import TracebackType


class RequestErrorFormatter(logging.Formatter):
    """Format Django request errors without request data or exception messages."""

    def __init__(self):
        super().__init__(
            "{asctime} {levelname} {name} [{module}:{lineno}] {message}",
            style="{",
        )

    def format(self, record):
        if record.name != "django.request":
            return super().format(record)

        request = getattr(record, "request", None)
        try:
            user_id = getattr(getattr(request, "user", None), "pk", None)
        except Exception:
            # Authentication may itself be the failing operation.
            user_id = None
        match = getattr(request, "resolver_match", None)
        exc = record.exc_info
        exception_class = exc[0] if exc else None
        exception_type = (
            exception_class.__name__
            if isinstance(exception_class, type)
            and issubclass(exception_class, BaseException)
            else None
        )
        event = "UNHANDLED_EXCEPTION" if exception_type else "HTTP_ERROR"
        safe = copy.copy(record)
        safe.msg = (
            f"{event} status={getattr(record, 'status_code', None)} "
            f"request_id={getattr(request, 'request_id', None)} "
            f"user_id={user_id} method={getattr(request, 'method', None)} "
            f"view={getattr(match, 'view_name', None)} "
            f"exception_type={exception_type}"
        )
        safe.args = ()
        safe.exc_info = None
        safe.exc_text = None
        safe.stack_info = None
        result = super().format(safe)
        tb = exc[2] if exc else None
        if isinstance(tb, TracebackType):
            # Frame locations only: no source lines, locals or exception values.
            for frame, lineno in traceback.walk_tb(tb):
                result += (
                    f"\n  {frame.f_globals.get('__name__', '?')}"
                    f".{frame.f_code.co_name}:{lineno}"
                )
        return result
