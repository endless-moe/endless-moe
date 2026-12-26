from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import Response

from endless_moe.deps import CurrentViewer, GroupServiceDep, PostServiceDep, current_viewer
from endless_moe.models.group import Group
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.routers import FormStr, Router, is_htmx, page_origin, see_other
from endless_moe.templating import templates

router = Router(tags=["groups"], include_in_schema=False, dependencies=[Depends(current_viewer)])


@router.get("/groups")
async def groups(request: Request, post_service: PostServiceDep) -> Response:
    return templates.TemplateResponse(
        request,
        "groups/groups.html",
        {"groups": {group.path: group for group in await post_service.groups()}},
    )


def _subscription_toggled(request: Request, group: Group, *, subscribed: bool) -> Response:
    """
    Answer a subscription toggle: with htmx the opposite button, swapped in place; without
    htmx, back to the page the form was on (see `page_origin`), else to the group.
    """
    if is_htmx(request):
        return templates.TemplateResponse(
            request,
            "groups/_subscription_toggle.html",
            {"path": group.path, "subscribed": subscribed},
        )
    page = page_origin(request)
    return see_other(request, page.url if page is not None else f"/~{group.path}")


@router.post("/~{group_path}/subscribe")
async def subscribe(
    request: Request, viewer: CurrentViewer, group_service: GroupServiceDep, group_path: str
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    group = await group_service.subscribe(viewer, group_path)
    return _subscription_toggled(request, group, subscribed=True)


@router.post("/~{group_path}/unsubscribe")
async def unsubscribe(
    request: Request, viewer: CurrentViewer, group_service: GroupServiceDep, group_path: str
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    group = await group_service.unsubscribe(viewer, group_path)
    return _subscription_toggled(request, group, subscribed=False)


@router.post("/~{group_path}/listing-default")
async def set_listing_default(
    request: Request,
    viewer: CurrentViewer,
    group_service: GroupServiceDep,
    group_path: str,
    sort: FormStr = "",
    period: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        view = ListingView(PostSort(sort), ListingPeriod(period))
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    group = await group_service.set_listing_default(viewer, group_path, view)
    page = page_origin(request)
    return see_other(request, page.url if page is not None else f"/~{group.path}")


@router.post("/~{group_path}/listing-default/clear")
async def clear_listing_default(
    request: Request, viewer: CurrentViewer, group_service: GroupServiceDep, group_path: str
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    group = await group_service.clear_listing_default(viewer, group_path)
    # not back to the page the form was on: a URL with only a page cursor would open the home
    # default's view from the middle
    return see_other(request, f"/~{group.path}")
