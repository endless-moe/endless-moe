from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.deps import CurrentUser, Posting, load_user
from endless_moe.models.group import Group
from endless_moe.models.post import (
    LINK_MAX_LENGTH,
    TAG_MAX_LENGTH,
    TAGS_MAX_COUNT,
    TEXT_MAX_LENGTH,
    TITLE_MAX_LENGTH,
)
from endless_moe.routers import FormStr, Router, rate_limited, too_many_attempts
from endless_moe.services.groups import GroupNotFound
from endless_moe.services.posting import PostingService, SubmissionInvalid
from endless_moe.services.posts import PostNotFound, PostPage
from endless_moe.services.rate_limits import RateLimited
from endless_moe.templating import templates

router = Router(tags=["posts"], include_in_schema=False, dependencies=[Depends(load_user)])


def _not_found() -> HTTPException:
    return HTTPException(status.HTTP_404_NOT_FOUND)


def _moved(path: str) -> RedirectResponse:
    # Starlette percent-encodes non-ASCII in the Location header
    return RedirectResponse(path, status_code=status.HTTP_301_MOVED_PERMANENTLY)


def _submit_url(group: Group | None) -> str:
    return f"/submit?group={group.path}" if group is not None else "/submit"


def _listing_page(request: Request, page: PostPage, group: Group | None = None) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "listing.html",
        {
            "posts": page.posts,
            "next_after": page.next_after,
            "group": group,
            "submit_url": _submit_url(group),
        },
    )


def _to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


async def _submit_page(
    request: Request,
    posting: PostingService,
    *,
    values: dict[str, str],
    errors: dict[str, str] | None = None,
    form_error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "submit.html",
        {
            "groups": await posting.groups(),
            "values": values,
            "errors": errors or {},
            "form_error": form_error,
            "title_max_length": TITLE_MAX_LENGTH,
            "link_max_length": LINK_MAX_LENGTH,
            "text_max_length": TEXT_MAX_LENGTH,
            "tag_max_length": TAG_MAX_LENGTH,
            "tags_max_count": TAGS_MAX_COUNT,
        },
        status_code=status_code,
    )


@router.get("/")
async def front_page(request: Request, posting: Posting, after: str | None = None) -> Response:
    try:
        page = await posting.front_page(after)
    except PostNotFound:
        raise _not_found() from None
    return _listing_page(request, page)


@router.get("/~{group_path}")
async def group_page(
    request: Request, posting: Posting, group_path: str, after: str | None = None
) -> Response:
    try:
        group, page = await posting.group_page(group_path, after)
    except GroupNotFound, PostNotFound:
        raise _not_found() from None
    if group.path != group_path:
        return _moved(f"/~{group.path}")
    return _listing_page(request, page, group)


async def _post_page(
    request: Request, posting: PostingService, slug: str, requested_path: str
) -> Response:
    post = await posting.post(slug)
    if post is None:
        raise _not_found()
    # lookup is by slug only, so a moved group or edited title still finds the post
    if post.url_path != requested_path:
        return _moved(post.url_path)
    return templates.TemplateResponse(
        request, "post.html", {"post": post, "submit_url": _submit_url(post.group)}
    )


@router.get("/~{group_path}/{slug}")
async def post_page(request: Request, posting: Posting, group_path: str, slug: str) -> Response:
    return await _post_page(request, posting, slug, f"/~{group_path}/{slug}")


@router.get("/~{group_path}/{slug}/{title_slug}")
async def post_page_titled(
    request: Request, posting: Posting, group_path: str, slug: str, title_slug: str
) -> Response:
    return await _post_page(request, posting, slug, f"/~{group_path}/{slug}/{title_slug}")


@router.get("/submit")
async def submit_form(
    request: Request, user: CurrentUser, posting: Posting, group: str = ""
) -> Response:
    if user is None:
        return _to_login()
    return await _submit_page(request, posting, values={"group": group.lower()})


@router.post("/submit")
async def submit(
    request: Request,
    user: CurrentUser,
    posting: Posting,
    group: FormStr = "",
    title: FormStr = "",
    link: FormStr = "",
    text: FormStr = "",
    tags: FormStr = "",
) -> Response:
    if user is None:
        return _to_login()
    try:
        post = await posting.submit(
            user=user, group_path=group, title=title, link=link, text=text, tags=tags
        )
    except SubmissionInvalid as error:
        return await _submit_page(
            request,
            posting,
            values=error.values,
            errors=error.errors,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except RateLimited as error:
        page = await _submit_page(
            request,
            posting,
            values={"group": group, "title": title, "link": link, "text": text, "tags": tags},
            form_error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    return RedirectResponse(post.url_path, status_code=status.HTTP_303_SEE_OTHER)
