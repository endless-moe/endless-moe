from fastapi import Depends, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import CurrentViewer, NotificationServiceDep, current_viewer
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
    after: str | None = None,
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    page = await notification_service.page(viewer, after)
    # the header's count was read before `page` marked these read
    request.state.unread_notifications = max(
        request.state.unread_notifications - len(page.unread), 0
    )
    return templates.TemplateResponse(request, "notifications/list.html", {"page": page})
