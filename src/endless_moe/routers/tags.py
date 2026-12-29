from fastapi import Depends, Response, status
from fastapi.responses import JSONResponse

from endless_moe.data.rate_limits import RateLimited
from endless_moe.deps import CurrentViewer, TagSuggestServiceDep, current_viewer
from endless_moe.routers import Router

router = Router(tags=["tags"], include_in_schema=False, dependencies=[Depends(current_viewer)])


@router.get("/tags/suggest")
async def suggest_tags(
    viewer: CurrentViewer, tag_suggest_service: TagSuggestServiceDep, q: str = ""
) -> Response:
    """Suggest tags as JSON. The 401 and 429 have an empty body because the script ignores it."""
    if viewer is None:
        return Response(status_code=status.HTTP_401_UNAUTHORIZED)
    try:
        tags = await tag_suggest_service.suggest(viewer=viewer, q=q)
    except RateLimited:
        return Response(status_code=status.HTTP_429_TOO_MANY_REQUESTS)
    return JSONResponse({"tags": tags})
