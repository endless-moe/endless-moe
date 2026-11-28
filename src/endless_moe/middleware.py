"""Cross-origin and NUL-in-URL request rejection, and browser security headers."""

from collections.abc import Callable, Collection
from functools import cache
from urllib.parse import unquote_to_bytes, urlsplit

from starlette.datastructures import Headers, MutableHeaders
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from endless_moe.config import Settings, get_settings

SAFE_METHODS = frozenset({"GET", "HEAD", "OPTIONS"})


@cache
def security_headers(*, is_local: bool) -> dict[str, str]:
    """
    Return the headers `SecurityHeaders` adds.

    `is_local` leaves out the ones that need HTTPS: `upgrade-insecure-requests` would rewrite
    asset URLs to an HTTPS server that doesn't exist, and HSTS would pin localhost to HTTPS
    for every local project.
    """
    # only first-party resources; no inline scripts or styles
    csp = [
        "default-src 'self'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",  # no framing, so no clickjacking
        "object-src 'none'",
    ]
    headers = {
        # opener pages lose their handle on this window, cutting off window-based cross-site leaks
        "cross-origin-opener-policy": "same-origin",
        # other sites can't load these responses as subresources (img, script, no-cors fetch)
        "cross-origin-resource-policy": "same-origin",
        "permissions-policy": "camera=(), geolocation=(), microphone=(), payment=(), usb=()",
        "referrer-policy": "strict-origin-when-cross-origin",
        "x-content-type-options": "nosniff",
        # frame-ancestors' predecessor, for browsers without CSP level 2
        "x-frame-options": "DENY",
    }
    if not is_local:
        csp.append("upgrade-insecure-requests")
        headers["strict-transport-security"] = "max-age=31536000; includeSubDomains"
    headers["content-security-policy"] = "; ".join(csp)
    return headers


class CrossOriginProtection:
    """
    Reject unsafe-method requests that a browser marks as cross-origin.

    `Sec-Fetch-Site` is sent by all major browsers since 2023; without it, `Origin` is compared
    with `Host`. A request with neither header comes from a non-browser client or an old browser
    and is allowed: the login cookie is SameSite=Lax, so a cross-site POST from such a browser
    arrives without it. Lax still sends the cookie on requests from a subdomain, and on
    cross-site top-level GETs, which pass unchecked here; this app's GET routes must never
    change state.

    WebSocket connections aren't checked: they're a separate ASGI scope type, and browsers
    open them cross-origin without the same-origin policy applying. A WebSocket endpoint must
    compare `Origin` with `Host` itself before accepting the connection.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and not is_allowed(scope["method"], Headers(scope=scope)):
            response = PlainTextResponse("Cross-origin request rejected.", status_code=403)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def is_allowed(method: str, headers: Headers) -> bool:
    """Return whether a request may proceed, judged by its method and fetch headers."""
    if method in SAFE_METHODS:
        return True
    match headers.get("sec-fetch-site"):
        case "same-origin" | "none":  # "none": user-initiated, e.g. typed URL or bookmark
            return True
        case None:
            pass
        case _:  # "cross-site" or "same-site"; subdomains are separate origins
            return False
    origin = headers.get("origin")
    if origin is None:
        return True
    # an opaque "null" origin doesn't have a netloc, so it never matches
    return urlsplit(origin).netloc == headers.get("host")


class NulRejection:
    """
    Reject requests with a NUL character in the path or query string, percent-encoded or not.

    Postgres text can't hold NUL, so a path or query parameter containing one fails any query it
    reaches. Form fields aren't checked here; services validate them before querying.
    """

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] == "http" and has_nul(scope["path"], scope["query_string"]):
            response = PlainTextResponse("Invalid character in URL.", status_code=400)
            await response(scope, receive, send)
            return
        await self.app(scope, receive, send)


def has_nul(path: str, query_string: bytes) -> bool:
    """Return whether `path` (already percent-decoded) or `query_string` (raw) contains NUL."""
    return "\x00" in path or b"\x00" in unquote_to_bytes(query_string)


class SecurityHeaders:
    """
    Add `security_headers` to every response, keeping any value a response sets itself.

    Content-Security-Policy is omitted for paths in `csp_exempt_paths`, which is meant for
    pages that load third-party scripts like FastAPI's Swagger UI. Responses to a logged-in
    user (per `request.state.viewer`) default to `Cache-Control: private, no-store`, so no cache
    keeps a copy and back after logout re-fetches the logged-out page; `private` is for old proxies
    that ignore `no-store`.

    Unhandled-exception 500s don't get these headers: Starlette's ServerErrorMiddleware sits
    outside all added middleware and sends them directly. The default plain-text 500 doesn't
    need them, but a 500 page that shows the user does; wrapping the whole app in this class,
    rather than adding it with `add_middleware`, puts it outside ServerErrorMiddleware.
    """

    def __init__(
        self,
        app: ASGIApp,
        *,
        csp_exempt_paths: Collection[str] = (),
        settings: Callable[[], Settings] = get_settings,
    ) -> None:
        self.app = app
        self.csp_exempt_paths = frozenset(csp_exempt_paths)
        # called per response, not here: settings can't load before the environment is set
        self.settings = settings

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                for name, value in security_headers(is_local=self.settings().is_local).items():
                    if name == "content-security-policy" and scope["path"] in self.csp_exempt_paths:
                        continue
                    headers.setdefault(name, value)
                # read at response time: current_viewer sets it while the app runs
                if scope.get("state", {}).get("viewer") is not None:
                    headers.setdefault("cache-control", "private, no-store")
            await send(message)

        await self.app(scope, receive, send_with_headers)
