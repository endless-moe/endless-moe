from typing import Annotated

from fastapi import Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, Response

from endless_moe.config import Settings
from endless_moe.data.rate_limits import RateLimited
from endless_moe.deps import (
    AppSettings,
    BookmarkServiceDep,
    CommentServiceDep,
    CurrentViewer,
    IgnoreServiceDep,
    ModLogServiceDep,
    ModNoteServiceDep,
    PostServiceDep,
    ReportServiceDep,
    current_viewer,
)
from endless_moe.models.comment import Comment
from endless_moe.models.post import (
    Post,
)
from endless_moe.models.viewer import Viewer
from endless_moe.routers import (
    LISTING_KINDS,
    FormStr,
    OriginKind,
    Router,
    is_htmx,
    page_origin,
    rate_limited,
    request_origin,
    see_other,
    too_many_attempts,
)
from endless_moe.routers._items import (
    render_post,
)
from endless_moe.services.bookmarks import BookmarkService
from endless_moe.services.comments import CommentService
from endless_moe.services.ignores import IgnoreService
from endless_moe.services.mod_log import ModLogService
from endless_moe.services.mod_notes import ModNoteService
from endless_moe.services.posts import (
    PostService,
)
from endless_moe.services.reports import ReportInvalid, ReportService
from endless_moe.templating import templates

router = Router(tags=["posts"], include_in_schema=False, dependencies=[Depends(current_viewer)])


async def _report(
    request: Request,
    viewer: Viewer,
    post_service: PostService,
    comment_service: CommentService,
    mod_log_service: ModLogService,
    mod_note_service: ModNoteService,
    report_service: ReportService,
    bookmark_service: BookmarkService,
    ignore_service: IgnoreService,
    settings: Settings,
    *,
    post_slug: str,
    comment_slug: str | None,
    reasons: list[str],
    text: str,
    back: str = "",
) -> Response:
    """
    Report the post or the comment, answering both report routes. A report sent without htmx
    returns to its origin (see `page_origin`) unless that's the post page.
    """
    # slugs are lowercase; the service finds the item case-insensitively
    target = comment_slug.lower() if comment_slug is not None else "post"
    page = page_origin(request, back)
    # the htmx fragments' ids: the post's form on a listing ends in its key, post-<slug>
    suffix = (
        f"post-{post_slug.lower()}"
        if target == "post" and page is not None and page.kind in LISTING_KINDS
        else target
    )
    limited: RateLimited | None = None
    try:
        await report_service.submit(
            actor=viewer,
            post_slug=post_slug,
            comment_slug=comment_slug,
            reason_slugs=reasons,
            text=text,
            origin=request_origin(request),
        )
    except ReportInvalid as error:
        submitted: dict[str, object] = {"values": error.values, "errors": error.errors}
        status_code = status.HTTP_422_UNPROCESSABLE_CONTENT
    except RateLimited as error:
        limited = error
        submitted = {
            "values": {"text": text, "reasons": [reason.lower() for reason in reasons]},
            "errors": {"form": too_many_attempts(error)},
        }
        status_code = status.HTTP_429_TOO_MANY_REQUESTS
    else:
        submitted = {"sent": True}
        status_code = status.HTTP_200_OK

    response: HTMLResponse
    if is_htmx(request):
        if "sent" in submitted:
            response = templates.TemplateResponse(
                request, "reports/_report_sent.html", {"suffix": suffix}
            )
        else:
            # the refused form alone, to swap in place; it posts back to this route
            response = templates.TemplateResponse(
                request,
                "reports/_report_form.html",
                {
                    "action": request.url.path,
                    "suffix": suffix,
                    "reasons": await report_service.form_reasons(),
                    **submitted,
                },
                status_code=status_code,
            )
    elif "sent" in submitted and page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    else:
        post = await post_service.post(post_slug)
        if post is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        response = await render_post(
            request,
            comment_service,
            mod_log_service,
            mod_note_service,
            report_service,
            bookmark_service,
            ignore_service,
            settings,
            post,
            # a resubmit's Referer is this route's URL; the form carries the origin instead
            submitted_report={
                "target": target,
                "back": page.url if page is not None else None,
                **submitted,
            },
            status_code=status_code,
        )
    return rate_limited(response, limited) if limited is not None else response


@router.post("/~{group_path}/{post_slug}/report")
async def report_post(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    post_slug: str,
    reasons: Annotated[list[str] | None, Form()] = None,
    text: FormStr = "",
    # written by a refused report's page without htmx; see page_origin
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    return await _report(
        request,
        viewer,
        post_service,
        comment_service,
        mod_log_service,
        mod_note_service,
        report_service,
        bookmark_service,
        ignore_service,
        settings,
        post_slug=post_slug,
        comment_slug=None,
        reasons=reasons or [],
        text=text,
        back=back,
    )


@router.post("/~{group_path}/{post_slug}/comments/{comment_slug}/report")
async def report_comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    post_slug: str,
    comment_slug: str,
    reasons: Annotated[list[str] | None, Form()] = None,
    text: FormStr = "",
    # written by a refused report's page without htmx; see page_origin
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    return await _report(
        request,
        viewer,
        post_service,
        comment_service,
        mod_log_service,
        mod_note_service,
        report_service,
        bookmark_service,
        ignore_service,
        settings,
        post_slug=post_slug,
        comment_slug=comment_slug,
        reasons=reasons or [],
        text=text,
        back=back,
    )


def _bookmark_toggled(
    request: Request, viewer: Viewer, post: Post, *, bookmarked: bool
) -> Response:
    """
    Answer a post's bookmark toggle: with htmx the opposite button, swapped in place, or an
    empty body after unbookmarking a post `viewer` can't see, which can't be bookmarked again;
    without htmx, back to the page the form was on (see `page_origin`), else to the post.
    """
    if is_htmx(request):
        if not post.visible_to(viewer):
            return Response()
        return templates.TemplateResponse(
            request,
            "bookmarks/_bookmark_toggle.html",
            # by slug only: url_path can end in a title slug
            {"url": f"/~{post.group.path}/{post.slug}", "bookmarked": bookmarked},
        )
    page = page_origin(request)
    return see_other(request, page.url if page is not None else post.url_path)


@router.post("/~{group_path}/{post_slug}/bookmark")
async def bookmark_post(
    request: Request,
    viewer: CurrentViewer,
    bookmark_service: BookmarkServiceDep,
    post_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await bookmark_service.bookmark_post(viewer, post_slug)
    return _bookmark_toggled(request, viewer, post, bookmarked=True)


@router.post("/~{group_path}/{post_slug}/unbookmark")
async def unbookmark_post(
    request: Request,
    viewer: CurrentViewer,
    bookmark_service: BookmarkServiceDep,
    post_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await bookmark_service.unbookmark_post(viewer, post_slug)
    return _bookmark_toggled(request, viewer, post, bookmarked=False)


def _ignore_toggled(request: Request, viewer: Viewer, post: Post, *, ignored: bool) -> Response:
    """
    Answer a post's ignore toggle: with htmx the opposite button, swapped in place, or an empty
    body after unignoring a post `viewer` can't see, which can't be ignored again; without
    htmx, back to the page the form was on (see `page_origin`), else to the post.
    """
    if is_htmx(request):
        if not post.visible_to(viewer):
            return Response()
        return templates.TemplateResponse(
            request,
            "ignores/_ignore_toggle.html",
            # by slug only: url_path can end in a title slug
            {"url": f"/~{post.group.path}/{post.slug}", "ignored": ignored},
        )
    page = page_origin(request)
    return see_other(request, page.url if page is not None else post.url_path)


@router.post("/~{group_path}/{post_slug}/ignore")
async def ignore_post(
    request: Request,
    viewer: CurrentViewer,
    ignore_service: IgnoreServiceDep,
    post_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await ignore_service.ignore_post(viewer, post_slug)
    return _ignore_toggled(request, viewer, post, ignored=True)


@router.post("/~{group_path}/{post_slug}/unignore")
async def unignore_post(
    request: Request,
    viewer: CurrentViewer,
    ignore_service: IgnoreServiceDep,
    post_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await ignore_service.unignore_post(viewer, post_slug)
    return _ignore_toggled(request, viewer, post, ignored=False)


def _comment_bookmark_toggled(
    request: Request, viewer: Viewer, post: Post, comment: Comment, *, bookmarked: bool
) -> Response:
    """
    Answer a comment's bookmark toggle: with htmx the opposite button, swapped in place, or an
    empty body after unbookmarking a comment `viewer` can't see, which can't be bookmarked
    again; without htmx, back to the page the form was on (see `page_origin`), at the comment
    on the post page, else to the comment on its post.
    """
    if is_htmx(request):
        if not comment.visible_to(viewer):
            return Response()
        return templates.TemplateResponse(
            request,
            "bookmarks/_bookmark_toggle.html",
            # by slug only: url_path can end in a title slug
            {
                "url": f"/~{post.group.path}/{post.slug}/comments/{comment.slug}",
                "bookmarked": bookmarked,
            },
        )
    page = page_origin(request)
    if page is None:
        return see_other(request, f"{post.url_path}#comment-{comment.slug}")
    if page.kind == OriginKind.POST:
        return see_other(request, f"{page.url}#comment-{comment.slug}")
    return see_other(request, page.url)


@router.post("/~{group_path}/{post_slug}/comments/{comment_slug}/bookmark")
async def bookmark_comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    bookmark_service: BookmarkServiceDep,
    post_slug: str,
    comment_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    comment = await bookmark_service.bookmark_comment(viewer, post, comment_slug)
    return _comment_bookmark_toggled(request, viewer, post, comment, bookmarked=True)


@router.post("/~{group_path}/{post_slug}/comments/{comment_slug}/unbookmark")
async def unbookmark_comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    bookmark_service: BookmarkServiceDep,
    post_slug: str,
    comment_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    comment = await bookmark_service.unbookmark_comment(viewer, post, comment_slug)
    return _comment_bookmark_toggled(request, viewer, post, comment, bookmarked=False)
