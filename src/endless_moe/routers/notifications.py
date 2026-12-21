from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import (
    BookmarkServiceDep,
    CurrentViewer,
    NotificationServiceDep,
    current_viewer,
)
from endless_moe.routers import Router
from endless_moe.templating import templates

router = Router(
    tags=["notifications"], include_in_schema=False, dependencies=[Depends(current_viewer)]
)


@router.get("/notifications")
async def notifications(
    request: Request,
    viewer: CurrentViewer,
    notification_service: NotificationServiceDep,
    bookmark_service: BookmarkServiceDep,
    after: str | None = None,
    before: str | None = None,
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    # the site never writes both cursors in one link
    if after is not None and before is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    page = await notification_service.page(viewer, after, before)
    # the header's count was read before `page` marked these read
    request.state.unread_notifications = max(
        request.state.unread_notifications - len(page.unread), 0
    )
    entries = page.unread + page.read
    bookmarks = await bookmark_service.state(
        viewer,
        # a post mention's entry is the post; every other entry is a comment
        posts=[entry.post for entry in entries if entry.comment is None],
        comments=[entry.comment for entry in entries if entry.comment is not None],
    )
    return templates.TemplateResponse(
        request, "notifications/list.html", {"page": page, "bookmarks": bookmarks}
    )
