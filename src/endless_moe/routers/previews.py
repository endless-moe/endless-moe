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
    """Render a live preview. The 422 and 429 bodies are plain text for its status line."""
    # a redirect to /login would leave the page while the user is typing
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
