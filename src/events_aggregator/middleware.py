import time

from fastapi import Request
from starlette.middleware.base import BaseHTTPMiddleware

from events_aggregator.metrics import (
    http_request_duration_seconds,
    http_requests_total,
)


class MetricsMiddleware(BaseHTTPMiddleware):
    async def dispatch(self, request: Request, call_next):
        start_time = time.monotonic()
        status = 500

        try:
            response = await call_next(request)
            status = response.status_code
            return response

        finally:
            duration = time.monotonic() - start_time

            route = request.scope.get("route")
            endpoint = getattr(route, "path", "unknown")

            http_requests_total.labels(
                method=request.method,
                endpoint=endpoint,
                status=str(status),
            ).inc()

            http_request_duration_seconds.labels(
                method=request.method,
                endpoint=endpoint,
            ).observe(duration)