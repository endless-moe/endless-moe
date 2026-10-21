from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import CurrentUser, Posting, load_user
from endless_moe.routers import Router
from endless_moe.services.posts import PostNotFound
from endless_moe.services.users import UserNotFound
from endless_moe.templating import templates

router = Router(tags=["users"], include_in_schema=False, dependencies=[Depends(load_user)])


@router.get("/user/{username}")
async def user_page(
    request: Request, user: CurrentUser, posting: Posting, username: str, after: str | None = None
) -> Response:
    # logged out, every username is a 404, so the page can't confirm a username exists
    if user is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    try:
        profile_user, page = await posting.user_page(username, after)
    except UserNotFound, PostNotFound:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    if profile_user.username != username:
        return RedirectResponse(
            f"/user/{profile_user.username}", status_code=status.HTTP_301_MOVED_PERMANENTLY
        )
    return templates.TemplateResponse(
        request,
        "user.html",
        {"profile_user": profile_user, "posts": page.posts, "next_after": page.next_after},
    )
