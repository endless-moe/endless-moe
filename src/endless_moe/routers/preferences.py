"""
Viewer preferences. Logged-out requests can only set device values.

A preference that can be set per device has its own route because the footer's controls submit one
value at a time. The device value is a cookie and overrides the account value. Account-only
preferences share `/preferences/account`.
"""

from fastapi import Depends, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import AppSettings, CurrentViewer, PreferenceServiceDep, current_viewer
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.user_preferences import PageWidth, Theme
from endless_moe.preferences.page_width import clear_page_width_cookie, set_page_width_cookie
from endless_moe.preferences.theme import clear_theme_cookie, set_theme_cookie
from endless_moe.routers import FormStr, Router

# the settings form sends a hidden "off" before each checkbox's "on" and the last value wins
_CHECKBOX_VALUES = {"on": True, "off": False}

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
    Set the theme for this device or the account, depending on `action`.

    "default" clears the device's cookie. Saving to the account clears it too. Invalid values are
    ignored.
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
    Set the page width for this device or the account, depending on `action`.

    "default" clears the device's cookie. Saving to the account clears it too. Invalid values are
    ignored.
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


@router.post("/preferences/account")
async def set_account_preferences(
    viewer: CurrentViewer,
    preference_service: PreferenceServiceDep,
    collapse_old_comments: FormStr = "",
    home_sort: FormStr = "",
    home_period: FormStr = "",
    next: FormStr = "/",
) -> Response:
    """
    Save the account-only preferences.

    Missing and invalid fields keep their saved value, so a page rendered before a preference
    existed doesn't reset it. The home sort and period are only saved together.
    """
    if viewer is not None:
        home_view = None
        if home_sort in PostSort and home_period in ListingPeriod:
            home_view = ListingView(PostSort(home_sort), ListingPeriod(home_period))
        await preference_service.set_account_preferences(
            viewer,
            collapse_old_comments=_CHECKBOX_VALUES.get(collapse_old_comments),
            home_view=home_view,
        )
    return RedirectResponse(_local_path(next), status_code=status.HTTP_303_SEE_OTHER)
