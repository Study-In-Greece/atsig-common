import logging
import time
import uuid

import jwt
import sentry_sdk
from fastapi import Request
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from atsig_common.logger.context import (
    is_valid_request_id,
    request_id_var,
    user_email_var,
    user_id_var,
)

logger = logging.getLogger(__name__)


def resolve_request_id(incoming: str | None) -> str:
    """The id of the request: the one sent by the client/proxy when it is valid."""
    if is_valid_request_id(incoming):
        return incoming
    return uuid.uuid4().hex[:8]


def loggable_path(request: Request) -> str:
    """
    The path to write in the logs. A matched route is logged by its template
    (`/references/{token}`), never by the real path: some paths carry a secret
    token that works as a credential. The route is known once the request has been
    routed, so this is called after the endpoint ran. A request that matched no
    route has nothing to protect, only its (shortened) path is logged.

    `route.path` is relative to the router that holds the route (FastAPI 0.137+), so
    the prefix of the included routers is taken from the real path: it is the part
    in front of the route, and a prefix is fixed text, never a secret.
    """
    route = request.scope.get("route")
    template = getattr(route, "path", None)
    if not template:
        return request.url.path[:200]

    path_format = getattr(route, "path_format", None)
    if path_format:
        tail = path_format
        for name, value in request.scope.get("path_params", {}).items():
            tail = tail.replace("{" + name + "}", str(value))
        real = request.url.path
        if tail and real.endswith(tail):
            return real[: len(real) - len(tail)] + template
    return template


class LoggingContextMiddleware:
    """
    Middleware that populates logging context variables for each HTTP request.

    A pure ASGI middleware (not `BaseHTTPMiddleware`): it does not run the endpoint in a
    separate task, so the context variables, `BackgroundTasks` and the cancellation of a
    request behave as in the app, and it does not buffer a streamed response.

    Responsibilities:
    1. Extracts or generates a unique Request ID.
    2. Extracts User ID and Email from the JWT (if present).
    3. Synchronizes this data with both standard logs and Sentry/GlitchTip.
    4. Records custom, context-aware access logs with execution time.
    5. Catches and logs unhandled exceptions before context cleanup to ensure
       error logs contain the correct Request ID and User Email.
    """

    def __init__(self, app: ASGIApp, include_user_email: bool = True):
        self.app = app
        # When False the email of the user is neither logged nor sent to Sentry
        self.include_user_email = include_user_email

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request = Request(scope)

        # 1. Handle Correlation ID (Request ID)
        # Use the provided header if it is valid (behind a proxy, or a call from
        # another service), otherwise generate a new short UUID
        request_id = resolve_request_id(request.headers.get("X-Request-ID"))
        token_rid = request_id_var.set(request_id)

        # Inject Request ID into Sentry/GlitchTip scope
        sentry_sdk.set_tag("request_id", request_id)

        # 2. Extract User Info from JWT Token
        user_id = None
        user_email = None
        auth_header = request.headers.get("Authorization")

        if auth_header and auth_header.startswith("Bearer "):
            try:
                token = auth_header.split(" ")[1]
                # Decode without verification just to extract metadata for observability.
                # Actual security validation happens downstream in FastAPI dependencies.
                payload = jwt.decode(token, options={"verify_signature": False})

                user_id = payload.get("sub")
                user_email = payload.get("email") if self.include_user_email else None

                # Inject User info into Sentry/GlitchTip scope
                sentry_sdk.set_user({"id": user_id, "email": user_email})

            except Exception as e:
                # Token might be malformed or expired. We ignore it here,
                # letting the Auth dependency reject it later with a 401.
                logger.debug(
                    f"Failed to decode JWT token in observability middleware: {e}"
                )

        # Set context variables for standard python logging
        token_uid = user_id_var.set(user_id)
        token_email = user_email_var.set(user_email)

        start_time = time.time()

        async def send_with_log(message: Message) -> None:
            if message["type"] == "http.response.start":
                # 4. Write our custom, context-aware access log (when the response
                # starts: the route is known by now, and the time is that of the endpoint)
                process_time = time.time() - start_time
                client_ip = request.client.host if request.client else "unknown"
                logger.info(
                    f'{client_ip} - "{request.method} {loggable_path(request)}" '
                    f"{message['status']} ({process_time:.3f}s)"
                )
                # Inject Request ID into response headers for client/frontend debugging
                MutableHeaders(scope=message)["X-Request-ID"] = request_id
            await send(message)

        try:
            # 3. Process the actual endpoint logic
            await self.app(scope, receive, send_with_log)

        except Exception:
            # 5. Catch unhandled exceptions to log them WITH context before the finally block clears it.
            # We use logger.exception to automatically include the full stack trace.
            logger.exception(
                f"Unhandled exception during {request.method} {loggable_path(request)}"
            )

            # Re-raise the exception so FastAPI can return a 500 response
            # and Sentry/GlitchTip can capture the event.
            raise

        finally:
            # 6. Cleanup context to prevent memory leaks and data mixing across async workers
            request_id_var.reset(token_rid)
            user_id_var.reset(token_uid)
            user_email_var.reset(token_email)

            # Clear Sentry user scope for the next request in this worker
            sentry_sdk.set_user(None)
