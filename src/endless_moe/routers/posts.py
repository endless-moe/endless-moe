from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.data.posts import PostPage
from endless_moe.data.rate_limits import RateLimited
from endless_moe.deps import CommentServiceDep, CurrentUser, PostServiceDep, load_user
from endless_moe.models.group import Group
from endless_moe.models.post import (
    LINK_MAX_LENGTH,
    TEXT_MAX_LENGTH,
    TITLE_MAX_LENGTH,
    Post,
)
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT
from endless_moe.routers import (
    FormStr,
    Router,
    is_htmx,
    rate_limited,
    see_other,
    too_many_attempts,
)
from endless_moe.services.comment_tree import CommentNode, TreeToken
from endless_moe.services.comments import CommentInvalid, CommentService
from endless_moe.services.posts import PostService, SubmissionInvalid
from endless_moe.templating import templates

router = Router(tags=["posts"], include_in_schema=False, dependencies=[Depends(load_user)])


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
    post_service: PostService,
    *,
    values: dict[str, str],
    errors: dict[str, str] | None = None,
    form_error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    # htmx requests get the form alone, to swap in place
    return templates.TemplateResponse(
        request,
        "_submit_form.html" if is_htmx(request) else "submit.html",
        {
            "groups": await post_service.groups(),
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
async def front_page(
    request: Request, post_service: PostServiceDep, after: str | None = None
) -> Response:
    page = await post_service.front_page(after)
    return _listing_page(request, page)


@router.get("/~{group_path}")
async def group_page(
    request: Request, post_service: PostServiceDep, group_path: str, after: str | None = None
) -> Response:
    group, page = await post_service.group_page(group_path, after)
    if group.path != group_path:
        return _moved(f"/~{group.path}")
    return _listing_page(request, page, group)


async def _post_page(
    request: Request,
    post_service: PostService,
    comment_service: CommentService,
    slug: str,
    requested_path: str,
) -> Response:
    post = await post_service.post(slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    # lookup is by slug only, so a moved group or edited title still finds the post
    if post.url_path != requested_path:
        return _moved(post.url_path)
    return await _render_post(request, comment_service, post)


def _comments_context(post: Post) -> dict[str, object]:
    """Return what the comment macros in _comment_macros.html read, other than the request."""
    return {
        # by slug only: url_path can end in a title slug
        "comments_url": f"/~{post.group.path}/{post.slug}/comments",
        # a deleted post can't have new comments or replies added
        "comments_open": post.deleted_at is None,
        "text_max_length": TEXT_MAX_LENGTH,
        "tag_max_length": TAG_MAX_LENGTH,
        "tags_max_count": TAGS_MAX_COUNT,
    }


async def _render_post(
    request: Request,
    comment_service: CommentService,
    post: Post,
    *,
    submitted_comment: dict[str, object] | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    user = request.state.user
    thread = await comment_service.thread(post, viewer_is_admin=bool(user and user.is_admin))
    context = {
        "post": post,
        "text_html": thread.text_html,
        "thread": thread,
        "submit_url": _submit_url(post.group),
        **_comments_context(post),
        # the refused comment form's parent, values and errors; None on a normal view
        "submitted_comment": submitted_comment,
    }
    return templates.TemplateResponse(request, "post.html", context, status_code=status_code)


@router.get("/~{group_path}/{slug}")
async def post_page(
    request: Request,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    group_path: str,
    slug: str,
) -> Response:
    return await _post_page(request, post_service, comment_service, slug, f"/~{group_path}/{slug}")


@router.get("/~{group_path}/{slug}/{title_slug}")
async def post_page_titled(
    request: Request,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    group_path: str,
    slug: str,
    title_slug: str,
) -> Response:
    return await _post_page(
        request, post_service, comment_service, slug, f"/~{group_path}/{slug}/{title_slug}"
    )


@router.post("/~{group_path}/{post_slug}/comments")
async def comment(
    request: Request,
    user: CurrentUser,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    post_slug: str,
    text: FormStr = "",
    tags: FormStr = "",
    parent: FormStr = "",
) -> Response:
    if user is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    try:
        comment = await comment_service.submit(
            user=user, post=post, parent_slug=parent or None, text=text, tags=tags
        )
    except CommentInvalid as error:
        if is_htmx(request):
            # the refused form alone, to swap in place
            return templates.TemplateResponse(
                request,
                "_comment_form.html",
                {
                    **_comments_context(post),
                    "parent_slug": error.parent_slug,
                    "values": error.values,
                    "errors": error.errors,
                },
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return await _render_post(
            request,
            comment_service,
            post,
            submitted_comment={
                "parent": error.parent_slug,
                "values": error.values,
                "errors": error.errors,
            },
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    if is_htmx(request):
        # depth 0 with no "Reply to" link, whatever the comment's place in the tree: the next
        # page load renders it at its depth. htmx-forms.js nests it under its parent.
        token = TreeToken(kind="comment_start", node=CommentNode(comment, comment.text_html or ""))
        return templates.TemplateResponse(
            request,
            "_comment_created.html",
            {
                **_comments_context(post),
                "submitted_comment": None,
                "token": token,
                # slugs are lowercase; submit found the parent case-insensitively
                "parent_slug": parent.lower() or None,
            },
            status_code=status.HTTP_201_CREATED,
        )
    return RedirectResponse(
        f"{post.url_path}#comment-{comment.slug}", status_code=status.HTTP_303_SEE_OTHER
    )


@router.post("/~{group_path}/{post_slug}/delete")
async def delete_post(
    request: Request, user: CurrentUser, post_service: PostServiceDep, post_slug: str
) -> Response:
    if user is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.delete_post(user=user, slug=post_slug)
    # slugless now that it's deleted
    return see_other(request, post.url_path)


@router.post("/~{group_path}/{post_slug}/comments/{comment_slug}/delete")
async def delete_comment(
    request: Request,
    user: CurrentUser,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    post_slug: str,
    comment_slug: str,
) -> Response:
    if user is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    comment = await comment_service.delete_comment(user=user, post=post, slug=comment_slug)
    return see_other(request, f"{post.url_path}#comment-{comment.slug}")


@router.get("/submit")
async def submit_form(
    request: Request, user: CurrentUser, post_service: PostServiceDep, group: str = ""
) -> Response:
    if user is None:
        return _to_login()
    return await _submit_page(request, post_service, values={"group": group.lower()})


@router.post("/submit")
async def submit(
    request: Request,
    user: CurrentUser,
    post_service: PostServiceDep,
    group: FormStr = "",
    title: FormStr = "",
    link: FormStr = "",
    text: FormStr = "",
    tags: FormStr = "",
) -> Response:
    if user is None:
        return see_other(request, "/login")
    try:
        post = await post_service.submit(
            user=user, group_path=group, title=title, link=link, text=text, tags=tags
        )
    except SubmissionInvalid as error:
        return await _submit_page(
            request,
            post_service,
            values=error.values,
            errors=error.errors,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except RateLimited as error:
        page = await _submit_page(
            request,
            post_service,
            values={"group": group, "title": title, "link": link, "text": text, "tags": tags},
            form_error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    return see_other(request, post.url_path)
