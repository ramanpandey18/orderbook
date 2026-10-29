import logging
import time
import uuid

from starlette.datastructures import MutableHeaders

from app.core import metrics
from app.core.logging import request_id_ctx

_QUIET_PATHS = {"/health/live", "/health/ready", "/metrics"}


class ObservabilityMiddleware:
    def __init__(self, app):
        self.app = app
        self.logger = logging.getLogger("exchange.http")

    @staticmethod
    def _request_id(scope) -> str:
        for name, value in scope.get("headers", []):
            if name == b"x-request-id":
                candidate = value.decode("latin-1").strip()[:128]
                if candidate:
                    return candidate
        return uuid.uuid4().hex

    async def __call__(self, scope, receive, send):
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = self._request_id(scope)
        token = request_id_ctx.set(request_id)
        state = scope.setdefault("state", {})
        state["request_id"] = request_id

        start = time.perf_counter()
        status_code = 500
        metrics.HTTP_IN_FLIGHT.inc()
        client = scope.get("client")
        self.logger.debug(
            "http_request_started",
            extra={
                "http_method": scope.get("method", "GET"),
                "http_path": scope.get("path", ""),
                "client_ip": client[0] if client else "-",
            },
        )

        async def send_wrapper(message):
            nonlocal status_code
            if message["type"] == "http.response.start":
                status_code = message["status"]
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            await self.app(scope, receive, send_wrapper)
        except Exception:
            self.logger.exception(
                "http_request_failed",
                extra={
                    "http_method": scope.get("method", "GET"),
                    "http_path": scope.get("path", ""),
                },
            )
            raise
        finally:
            duration = time.perf_counter() - start
            metrics.HTTP_IN_FLIGHT.dec()
            method = scope.get("method", "GET")
            route = scope.get("route")
            route_path = getattr(route, "path", None) or "unmatched"
            metrics.HTTP_REQUESTS.labels(
                method=method, route=route_path, status=str(status_code)
            ).inc()
            metrics.HTTP_DURATION.labels(method=method, route=route_path).observe(
                duration
            )

            path = scope.get("path", "")
            if path not in _QUIET_PATHS:
                client = scope.get("client")
                self.logger.info(
                    "http_request",
                    extra={
                        "http_method": method,
                        "http_path": path,
                        "http_route": route_path,
                        "http_status": status_code,
                        "duration_ms": round(duration * 1000, 3),
                        "user_id": state.get("user_id"),
                        "client_ip": client[0] if client else "-",
                    },
                )
            request_id_ctx.reset(token)
