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
    VoteServiceDep,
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
from endless_moe.services.votes import VoteService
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
    vote_service: VoteService,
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
    Report a post, or a comment if `comment_slug` is set.

    Without htmx, a sent report returns to the page it came from. If that's the post page or
    unknown, the post page is shown with a confirmation.
    """
    # the service accepts any case but stored slugs are lowercase
    target = comment_slug.lower() if comment_slug is not None else "post"
    page = page_origin(request, back)
    # the form's element ids end in this. listings have a form per post, so it includes the slug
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
            vote_service,
            ignore_service,
            settings,
            post,
            # the form carries the origin because a resubmit's Referer would be this route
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
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    post_slug: str,
    reasons: Annotated[list[str] | None, Form()] = None,
    text: FormStr = "",
    # set by the form that's shown again after a refused report
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # the group in the URL isn't checked
    return await _report(
        request,
        viewer,
        post_service,
        comment_service,
        mod_log_service,
        mod_note_service,
        report_service,
        bookmark_service,
        vote_service,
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
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    post_slug: str,
    comment_slug: str,
    reasons: Annotated[list[str] | None, Form()] = None,
    text: FormStr = "",
    # set by the form that's shown again after a refused report
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # the group in the URL isn't checked
    return await _report(
        request,
        viewer,
        post_service,
        comment_service,
        mod_log_service,
        mod_note_service,
        report_service,
        bookmark_service,
        vote_service,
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
    Return the opposite button for htmx or redirect to the page the form was on.

    htmx gets an empty body if `viewer` can't see the post because they can't bookmark it again.
    """
    if is_htmx(request):
        if not post.visible_to(viewer):
            return Response()
        return templates.TemplateResponse(
            request,
            "bookmarks/_bookmark_toggle.html",
            # not url_path, which can end in a title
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
    # the group in the URL isn't checked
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
    # the group in the URL isn't checked
    post = await bookmark_service.unbookmark_post(viewer, post_slug)
    return _bookmark_toggled(request, viewer, post, bookmarked=False)


def _ignore_toggled(request: Request, viewer: Viewer, post: Post, *, ignored: bool) -> Response:
    """
    Return the opposite button for htmx or redirect to the page the form was on.

    htmx gets an empty body if `viewer` can't see the post because they can't ignore it again.
    """
    if is_htmx(request):
        if not post.visible_to(viewer):
            return Response()
        return templates.TemplateResponse(
            request,
            "ignores/_ignore_toggle.html",
            # not url_path, which can end in a title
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
    # the group in the URL isn't checked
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
    # the group in the URL isn't checked
    post = await ignore_service.unignore_post(viewer, post_slug)
    return _ignore_toggled(request, viewer, post, ignored=False)


def _comment_bookmark_toggled(
    request: Request, viewer: Viewer, post: Post, comment: Comment, *, bookmarked: bool
) -> Response:
    """
    Return the opposite button for htmx or redirect to the page the form was on.

    htmx gets an empty body if `viewer` can't see the comment because they can't bookmark it again.
    """
    if is_htmx(request):
        if not comment.visible_to(viewer):
            return Response()
        return templates.TemplateResponse(
            request,
            "bookmarks/_bookmark_toggle.html",
            # not url_path, which can end in a title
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
    # the group in the URL isn't checked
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
    # the group in the URL isn't checked
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    comment = await bookmark_service.unbookmark_comment(viewer, post, comment_slug)
    return _comment_bookmark_toggled(request, viewer, post, comment, bookmarked=False)
