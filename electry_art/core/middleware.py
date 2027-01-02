from __future__ import annotations

import uuid
from typing import Callable

class RequestIdMiddleware:
    """
    Добавя request_id към request + връща X-Request-ID header в response.
    """
    def __init__(self, get_response: Callable):
        self.get_response = get_response

    def __call__(self, request):
        request.request_id = uuid.uuid4().hex
        response = self.get_response(request)
        response["X-Request-ID"] = request.request_id
        return response

