"""
The session cookie's name and attributes.

Setting and clearing share them: browsers ignore a clear whose name or path differs.
"""

from typing import Literal

from fastapi import Request, Response

from endless_moe.config import Settings
from endless_moe.services.sessions import SESSION_TTL

# `__Host-` makes browsers reject the cookie unless it's Secure, Path=/, and has no Domain,
# so a subdomain can't set or overwrite it. Unusable over plain HTTP.
SECURE_COOKIE_NAME = "__Host-session"
INSECURE_COOKIE_NAME = "session"

# Lax withholds the cookie from cross-site POSTs, a second layer under CrossOriginProtection
SAME_SITE: Literal["lax"] = "lax"


def cookie_name(settings: Settings) -> str:
    return INSECURE_COOKIE_NAME if settings.is_local else SECURE_COOKIE_NAME


def read_session_token(request: Request, settings: Settings) -> str | None:
    return request.cookies.get(cookie_name(settings)) or None


def set_session_cookie(response: Response, token: str, settings: Settings) -> None:
    response.set_cookie(
        cookie_name(settings),
        token,
        max_age=int(SESSION_TTL.total_seconds()),
        path="/",
        httponly=True,
        secure=not settings.is_local,
        samesite=SAME_SITE,
    )


def clear_session_cookie(response: Response, settings: Settings) -> None:
    response.delete_cookie(
        cookie_name(settings),
        path="/",
        httponly=True,
        secure=not settings.is_local,
        samesite=SAME_SITE,
    )
