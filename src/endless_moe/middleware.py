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

    Local development leaves out the ones that need HTTPS. `upgrade-insecure-requests` would send
    asset requests to an HTTPS server that doesn't exist. HSTS would pin localhost to HTTPS for
    every local project.
    """
    # only first-party resources. inline scripts and styles are blocked
    csp = [
        "default-src 'self'",
        "base-uri 'none'",
        "form-action 'self'",
        "frame-ancestors 'none'",  # prevents clickjacking
        "object-src 'none'",
    ]
    headers = {
        # a page on another site that opens this one can't use the window for cross-site leaks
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

    All major browsers have sent `Sec-Fetch-Site` since 2023. Without it, `Origin` is compared with
    `Host`. A request with neither comes from a non-browser client or an old browser and is allowed.
    The login cookie is SameSite=Lax, so an old browser doesn't send it on a cross-site POST.

    Lax still sends the cookie on requests from a subdomain and on cross-site top-level GETs. GETs
    aren't checked here, so GET routes must never change state.

    WebSocket connections aren't checked and browsers open them cross-origin. A WebSocket endpoint
    must compare `Origin` with `Host` itself before accepting the connection.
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
    if method in SAFE_METHODS:
        return True
    match headers.get("sec-fetch-site"):
        case "same-origin" | "none":  # "none": user-initiated, e.g. typed URL or bookmark
            return True
        case None:
            pass
        case _:  # "cross-site" or "same-site". subdomains are separate origins
            return False
    origin = headers.get("origin")
    if origin is None:
        return True
    # an opaque "null" origin doesn't have a netloc, so it never matches
    return urlsplit(origin).netloc == headers.get("host")


class NulRejection:
    """
    Reject requests with a NUL character in the path or query string, percent-encoded or not.

    Postgres text can't hold NUL, so a parameter containing one fails any query it reaches. Form
    fields aren't checked here because services validate them.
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
    Add `security_headers` to every response. Headers that a response sets itself are kept.

    Paths in `csp_exempt_paths` don't get a Content-Security-Policy. They're meant for pages that
    load third-party scripts like FastAPI's Swagger UI.

    Responses to a logged-in user get `Cache-Control: private, no-store` by default. Caches don't
    keep a copy and the back button after logout doesn't show the old page. `private` is for old
    proxies that ignore `no-store`.

    500s from unhandled exceptions don't get these headers because Starlette's ServerErrorMiddleware
    is outside all added middleware. The default plain-text 500 doesn't need them. A 500 page that
    shows the user would, and then this class has to wrap the whole app instead of being added with
    `add_middleware`.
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
        # called per response because settings can't load before the environment is set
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
                # read here because current_viewer sets it while the app runs
                if scope.get("state", {}).get("viewer") is not None:
                    headers.setdefault("cache-control", "private, no-store")
            await send(message)

        await self.app(scope, receive, send_with_headers)
