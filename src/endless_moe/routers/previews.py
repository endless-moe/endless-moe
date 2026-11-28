from fastapi import Depends, Response, status
from fastapi.responses import HTMLResponse, PlainTextResponse

from endless_moe.data.rate_limits import RateLimited
from endless_moe.deps import CurrentViewer, PreviewServiceDep, current_viewer
from endless_moe.routers import FormStr, Router
from endless_moe.services.previews import PreviewInvalid

router = Router(tags=["previews"], include_in_schema=False, dependencies=[Depends(current_viewer)])


@router.post("/preview/markdown")
async def preview_markdown(
    viewer: CurrentViewer, preview_service: PreviewServiceDep, text: FormStr = ""
) -> Response:
    """
    Return Markdown `text` rendered as a preview, for a Markdown field's live preview.

    The form's other fields come along with htmx's request and are ignored. Error bodies are
    plain text for the form's preview status line.
    """
    # not a redirect to /login: htmx would follow it and leave the page mid-typing
    if viewer is None:
        return Response(status_code=status.HTTP_401_UNAUTHORIZED)
    try:
        html = await preview_service.preview_markdown(viewer=viewer, text=text)
    except RateLimited:
        return PlainTextResponse(
            "Preview paused, too many requests.", status_code=status.HTTP_429_TOO_MANY_REQUESTS
        )
    except PreviewInvalid as error:
        return PlainTextResponse(error.message, status_code=status.HTTP_422_UNPROCESSABLE_CONTENT)
    return HTMLResponse(html)
