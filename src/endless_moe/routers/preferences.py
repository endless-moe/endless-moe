"""The viewer's own view preferences, one route each; open to logged-out requests."""

from fastapi import Depends, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import AppSettings, CurrentViewer, PreferenceServiceDep, current_viewer
from endless_moe.models.user_preferences import PageWidth, Theme
from endless_moe.preferences.page_width import clear_page_width_cookie, set_page_width_cookie
from endless_moe.preferences.theme import clear_theme_cookie, set_theme_cookie
from endless_moe.routers import FormStr, Router

router = Router(
    tags=["preferences"], include_in_schema=False, dependencies=[Depends(current_viewer)]
)


def _local_path(next_url: str) -> str:
    """Return `next_url` if it's a path on this site, else `/`."""
    # "//host" and "/\host" are protocol-relative URLs in browsers
    if next_url.startswith("/") and next_url[1:2] not in ("/", "\\"):
        return next_url
    return "/"


@router.post("/preferences/theme")
async def set_theme(
    viewer: CurrentViewer,
    preference_service: PreferenceServiceDep,
    settings: AppSettings,
    theme: FormStr = "",
    action: FormStr = "device",
    next: FormStr = "/",
) -> Response:
    """
    Set this device's theme (`action` "device"; "default" clears it), or save the account
    theme and clear this device's (`action` "account").
    """
    response = RedirectResponse(_local_path(next), status_code=status.HTTP_303_SEE_OTHER)
    if theme == "default":
        chosen = None
    else:
        try:
            chosen = Theme(theme)
        except ValueError:
            return response
    if action == "device":
        if chosen is None:
            clear_theme_cookie(response, settings)
        else:
            set_theme_cookie(response, chosen, settings)
    elif action == "account" and viewer is not None and chosen is not None:
        await preference_service.set_theme(viewer, chosen)
        clear_theme_cookie(response, settings)
    return response


@router.post("/preferences/page-width")
async def set_page_width(
    viewer: CurrentViewer,
    preference_service: PreferenceServiceDep,
    settings: AppSettings,
    page_width: FormStr = "",
    action: FormStr = "device",
    next: FormStr = "/",
) -> Response:
    """
    Set this device's page width (`action` "device"; "default" clears it), or save the account
    page width and clear this device's (`action` "account").
    """
    response = RedirectResponse(_local_path(next), status_code=status.HTTP_303_SEE_OTHER)
    if page_width == "default":
        chosen = None
    else:
        try:
            chosen = PageWidth(page_width)
        except ValueError:
            return response
    if action == "device":
        if chosen is None:
            clear_page_width_cookie(response, settings)
        else:
            set_page_width_cookie(response, chosen, settings)
    elif action == "account" and viewer is not None and chosen is not None:
        await preference_service.set_page_width(viewer, chosen)
        clear_page_width_cookie(response, settings)
    return response
