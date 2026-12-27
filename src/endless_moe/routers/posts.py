import re
from datetime import UTC, datetime
from typing import Annotated
from urllib.parse import unquote, urlsplit

from fastapi import Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.config import Settings
from endless_moe.data.posts import PostPage
from endless_moe.data.rate_limits import RateLimited
from endless_moe.deps import (
    AppSettings,
    BookmarkServiceDep,
    CommentServiceDep,
    CurrentViewer,
    IgnoreServiceDep,
    ModerationServiceDep,
    ModLogServiceDep,
    ModNoteServiceDep,
    PostServiceDep,
    PreviewServiceDep,
    ReportServiceDep,
    current_viewer,
)
from endless_moe.models.comment import Comment
from endless_moe.models.group import Group
from endless_moe.models.listing import ListingPeriod, ListingView, PostSort
from endless_moe.models.post import (
    LINK_MAX_LENGTH,
    TEXT_MAX_LENGTH,
    TITLE_MAX_LENGTH,
    DistinguishedAs,
    Post,
)
from endless_moe.models.report import ReportReason
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.routers import (
    COMMENT_ENTRY_KINDS,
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
from endless_moe.services.bookmarks import BookmarkService, BookmarkState
from endless_moe.services.comment_tree import CommentNode, TreeToken
from endless_moe.services.comments import CommentEditInvalid, CommentInvalid, CommentService
from endless_moe.services.ignores import IgnoreService
from endless_moe.services.mod_log import ModLogService
from endless_moe.services.mod_notes import ModNoteService, ModNoteSummary
from endless_moe.services.posts import (
    PostEditInvalid,
    PostService,
    SubmissionInvalid,
)
from endless_moe.services.reports import ReportInvalid, ReportService
from endless_moe.templating import templates

router = Router(tags=["posts"], include_in_schema=False, dependencies=[Depends(current_viewer)])


def _moved(path: str) -> RedirectResponse:
    # Starlette percent-encodes non-ASCII in the Location header
    return RedirectResponse(path, status_code=status.HTTP_301_MOVED_PERMANENTLY)


def _parse_listing(
    sort: str | None, period: str | None, after: str | None, before: str | None
) -> ListingView | None:
    """
    Return the requested view, `None` when the URL has neither `sort` nor `period`. With one
    given, a missing one is activity or all time, whatever default the viewer saved.
    """
    # the site never writes both cursors in one link
    if after is not None and before is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    if sort is None and period is None:
        return None
    try:
        return ListingView(
            PostSort.ACTIVITY if sort is None else PostSort(sort),
            ListingPeriod.ALL if period is None else ListingPeriod(period),
        )
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None


async def _listing_page(
    request: Request,
    mod_note_service: ModNoteService,
    report_service: ReportService,
    bookmark_service: BookmarkService,
    ignore_service: IgnoreService,
    page: PostPage,
    view: ListingView,
    default_view: ListingView,
    group: Group | None = None,
    *,
    has_own_default: bool = False,
    all_subgroups: bool = False,
    has_subgroups: bool = False,
) -> HTMLResponse:
    viewer = request.state.viewer
    summaries = await mod_note_service.summaries(viewer, {post.user_id for post in page.posts})
    return templates.TemplateResponse(
        request,
        "posts/listing.html",
        {
            "posts": page.posts,
            "next_after": page.next_after,
            "prev_before": page.prev_before,
            "new_comments": page.new_comments,
            "group": group,
            "sort": view.sort,
            "period": view.period,
            "default_view": default_view,
            "has_own_default": has_own_default,
            "all_subgroups": all_subgroups,
            "has_subgroups": has_subgroups,
            "submit_group": group,
            "mod_note_summaries": summaries,
            # None: no Report control, for a logged-out or banned viewer
            "report_reasons": await report_service.form_reasons()
            if viewer is not None and not viewer.banned
            else None,
            "submitted_report": None,
            "listing_reports": await report_service.listing_reports(viewer, page.posts),
            "bookmarks": await bookmark_service.state(viewer, posts=page.posts),
            "ignored": await ignore_service.ignored(viewer, page.posts),
            "submitted_tags_edit": None,
            "submitted_grant_edit": None,
            "title_max_length": TITLE_MAX_LENGTH,
            "tag_max_length": TAG_MAX_LENGTH,
            "tags_max_count": TAGS_MAX_COUNT,
        },
    )


def _to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


def _submit_page(
    request: Request,
    group_path: str,
    *,
    values: dict[str, str],
    errors: dict[str, str] | None = None,
    form_error: str | None = None,
    preview_html: str = "",
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    # htmx requests get the form alone, to swap in place
    return templates.TemplateResponse(
        request,
        "posts/_submit_form.html" if is_htmx(request) else "posts/submit.html",
        {
            "group_path": group_path,
            "values": values,
            "errors": errors or {},
            "form_error": form_error,
            "preview_html": preview_html,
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
    request: Request,
    post_service: PostServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    after: str | None = None,
    before: str | None = None,
    sort: str | None = None,
    period: str | None = None,
) -> Response:
    viewer = request.state.viewer
    default_view = ListingView() if viewer is None else viewer.preferences.home_view
    view = _parse_listing(sort, period, after, before) or default_view
    page = await post_service.front_page(after, before, view.sort, view.period, viewer)
    return await _listing_page(
        request,
        mod_note_service,
        report_service,
        bookmark_service,
        ignore_service,
        page,
        view,
        default_view,
    )


@router.get("/~{group_path}")
async def group_page(
    request: Request,
    post_service: PostServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    group_path: str,
    after: str | None = None,
    before: str | None = None,
    sort: str | None = None,
    period: str | None = None,
    all_subgroups: str | None = None,
) -> Response:
    view = _parse_listing(sort, period, after, before)
    if all_subgroups not in (None, "1"):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    listing = await post_service.group_page(
        group_path,
        after,
        before,
        view,
        request.state.viewer,
        all_subgroups=all_subgroups is not None,
    )
    group = listing.group
    if group.path != group_path:
        query = request.url.query
        return _moved(f"/~{group.path}?{query}" if query else f"/~{group.path}")
    return await _listing_page(
        request,
        mod_note_service,
        report_service,
        bookmark_service,
        ignore_service,
        listing.page,
        listing.view,
        listing.default_view,
        group,
        has_own_default=listing.has_own_default,
        all_subgroups=all_subgroups is not None,
        has_subgroups=listing.has_subgroups,
    )


# a post page's path, with or without its title segment; a segment starting with "_" is one of the
# post's other pages, such as _source
_POST_PAGE_PATH = re.compile(r"/~[^/]+/(?P<slug>[^/]+)(/[^/_][^/]*)?")


async def _post_page(
    request: Request,
    post_service: PostService,
    comment_service: CommentService,
    mod_log_service: ModLogService,
    mod_note_service: ModNoteService,
    report_service: ReportService,
    bookmark_service: BookmarkService,
    ignore_service: IgnoreService,
    settings: Settings,
    slug: str,
    requested_path: str,
) -> Response:
    post = await post_service.post(slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    # lookup is by slug only, so a moved group or edited title still finds the post
    if post.url_path != requested_path:
        # not a 301, which browsers cache: a post moved or retitled back to an earlier URL would
        # then redirect in a loop
        return RedirectResponse(post.url_path, status_code=status.HTTP_302_FOUND)
    viewer = request.state.viewer
    last_visit = None
    if viewer is not None:
        # A GET whose referrer is this post's page continues the visit instead of starting one:
        # it's the redirect back after one of the page's own forms, such as the footer theme
        # and width selects or any form posted without htmx. Recording it would make the visit
        # just loaded the previous one and clear the new marks being read, so the page renders
        # against the previous visit again. The referrer is matched by slug, since the form may
        # have changed the rest of the path: a move changes the group, and an edit, removal or
        # approval the title segment. A reload sends the original navigation's referrer, and so
        # still records a visit; so does a request without one.
        referrer = urlsplit(request.headers.get("referer", ""))
        referring_page = _POST_PAGE_PATH.fullmatch(unquote(referrer.path))
        if (
            referrer.netloc == request.url.netloc
            and referring_page is not None
            and referring_page["slug"] == post.slug
        ):
            last_visit = await post_service.previous_visit(post, viewer)
        else:
            last_visit = await post_service.record_visit(post, viewer)
    return await _render_post(
        request,
        comment_service,
        mod_log_service,
        mod_note_service,
        report_service,
        bookmark_service,
        ignore_service,
        settings,
        post,
        last_visit=last_visit,
    )


def comments_context(post: Post, settings: Settings, viewer: Viewer | None) -> dict[str, object]:
    """
    Return what the macros in comments/_comment_macros.html read, other than the request, as
    `viewer` may use them.
    """
    return {
        # the post's tags each comment's gate adds; the post page gates the post instead
        "gate_post_tags": [],
        "purge_retention": settings.purge_retention,
        # by slug only: url_path can end in a title slug
        "comments_url": f"/~{post.group.path}/{post.slug}/comments",
        # for the add-note forms on comments
        "post_slug": post.slug,
        # canonical, for comment permalinks; a title edit redirects the old path here
        "post_path": post.url_path,
        # a comment's gate leaves out what the post's gate covers
        "post_tags": post.tags,
        # a deleted post can't have new comments or replies added; a locked one only by holders
        # of the post lock grant; a banned user adds none
        "comments_open": post.deleted_at is None
        and not (viewer is not None and viewer.banned)
        and (post.locked_at is None or (viewer is not None and viewer.may(Grant.POST_LOCK))),
        "comments_locked": post.locked_at is not None and post.deleted_at is None,
        "text_max_length": TEXT_MAX_LENGTH,
        "tag_max_length": TAG_MAX_LENGTH,
        "tags_max_count": TAGS_MAX_COUNT,
        # the refused edit form's target ("post" or a comment slug), values and errors; None
        # on a normal view
        "submitted_edit": None,
        # None: no Report control; the htmx fragments go without one until the next page load
        "report_reasons": None,
        "submitted_report": None,
        # the reports holders see on items, by "post" or comment slug; the htmx fragments go
        # without them until the next page load
        "item_reports": {},
    }


async def comment_entry_html(
    request: Request,
    comment: Comment,
    *,
    viewer: Viewer,
    settings: Settings,
    comment_service: CommentService,
    report_service: ReportService,
    report_reasons: list[ReportReason] | None,
    bookmarks: BookmarkState,
    mod_note_summaries: dict[int, ModNoteSummary],
) -> str:
    """
    Return `comment` rendered as a listing entry, headed by its post, for `viewer`. The
    comment's post, author and remover must be loaded. `report_reasons` `None` leaves out the
    Report control.
    """
    post = comment.post
    token = TreeToken(
        kind="comment_start",
        node=CommentNode(comment, await comment_service.comment_html(comment, viewer)),
    )
    # rendered one at a time: the comment macros read the entry's own post's context
    return templates.get_template("comments/_comment_entry.html").render(
        {
            **comments_context(post, settings, viewer),
            "request": request,
            "post": post,
            "token": token,
            "gate_post_tags": post.entry_gate_tags(viewer),
            "submitted_comment": None,
            "report_reasons": report_reasons,
            "item_reports": await report_service.item_reports(viewer, post, [comment]),
            "bookmarks": bookmarks,
            "mod_note_summaries": mod_note_summaries,
        }
    )


def _post_article_context(post: Post, settings: Settings) -> dict[str, object]:
    """Return what posts/_post_article.html reads, other than the request and the post's content."""
    return {
        "post": post,
        "title_editable": post.in_edit_grace(datetime.now(UTC), settings.edit_grace),
        "purge_retention": settings.purge_retention,
        "title_max_length": TITLE_MAX_LENGTH,
        "text_max_length": TEXT_MAX_LENGTH,
        "tag_max_length": TAG_MAX_LENGTH,
        "tags_max_count": TAGS_MAX_COUNT,
        "submitted_edit": None,
        # the refused grant-holder form's values and errors; None on a normal view
        "submitted_grant_edit": None,
        # the refused author's tags form's values and errors; None on a normal view
        "submitted_tags_edit": None,
        # None: no Report control; the htmx article goes without one until the next page load
        "report_reasons": None,
        "submitted_report": None,
        "item_reports": {},
    }


async def _render_post(
    request: Request,
    comment_service: CommentService,
    mod_log_service: ModLogService,
    mod_note_service: ModNoteService,
    report_service: ReportService,
    bookmark_service: BookmarkService,
    ignore_service: IgnoreService,
    settings: Settings,
    post: Post,
    *,
    submitted_comment: dict[str, object] | None = None,
    submitted_edit: dict[str, object] | None = None,
    submitted_grant_edit: dict[str, object] | None = None,
    submitted_tags_edit: dict[str, object] | None = None,
    submitted_report: dict[str, object] | None = None,
    status_code: int = status.HTTP_200_OK,
    last_visit: datetime | None = None,
) -> HTMLResponse:
    viewer = request.state.viewer
    thread = await comment_service.thread(post, viewer, last_visit)
    author_ids = {post.user_id} | {
        token.node.comment.user_id for token in thread.tokens if token.node is not None
    }
    context = {
        **_post_article_context(post, settings),
        "text_html": thread.text_html,
        "post_edits": thread.post_edits,
        "thread": thread,
        "submit_group": post.group,
        **comments_context(post, settings, viewer),
        # the refused comment form's parent, values and errors; None on a normal view
        "submitted_comment": submitted_comment,
        "submitted_edit": submitted_edit,
        "submitted_grant_edit": submitted_grant_edit,
        "submitted_tags_edit": submitted_tags_edit,
        "post_log": await mod_log_service.post_log(post, viewer),
        "mod_note_summaries": await mod_note_service.summaries(viewer, author_ids),
        # None: no Report control, for a logged-out or banned viewer
        "report_reasons": await report_service.form_reasons()
        if viewer is not None and not viewer.banned
        else None,
        # the report form's target ("post" or a comment slug), and its values and errors or
        # "sent"; None on a normal view
        "submitted_report": submitted_report,
        "item_reports": await report_service.item_reports(
            viewer,
            post,
            [token.node.comment for token in thread.tokens if token.node is not None],
        ),
        "bookmarks": await bookmark_service.state(
            viewer,
            posts=[post],
            comments=[token.node.comment for token in thread.tokens if token.node is not None],
        ),
        "ignored": await ignore_service.ignored(viewer, [post]),
    }
    return templates.TemplateResponse(request, "posts/post.html", context, status_code=status_code)


# the submit routes come before /~{group_path}/{slug}, which also matches /~{group_path}/submit
@router.get("/~{group_path}/submit")
async def submit_form(
    request: Request, viewer: CurrentViewer, post_service: PostServiceDep, group_path: str
) -> Response:
    if viewer is None:
        return _to_login()
    group = await post_service.submit_group(viewer, group_path)
    if group.path != group_path:
        return _moved(f"/~{group.path}/submit")
    return _submit_page(request, group.path, values={})


@router.post("/~{group_path}/submit")
async def submit(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    preview_service: PreviewServiceDep,
    group_path: str,
    title: FormStr = "",
    link: FormStr = "",
    text: FormStr = "",
    tags: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        post = await post_service.submit(
            actor=viewer, group_path=group_path, title=title, link=link, text=text, tags=tags
        )
    except SubmissionInvalid as error:
        preview_html = await preview_service.form_preview(error.values["text"])
        return _submit_page(
            request,
            # the group was found, and stored paths are lowercase
            group_path.lower(),
            values=error.values,
            errors=error.errors,
            preview_html=preview_html,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except RateLimited as error:
        page = _submit_page(
            request,
            # as above: the limit is checked after the group is found
            group_path.lower(),
            values={"title": title, "link": link, "text": text, "tags": tags},
            form_error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    return see_other(request, post.url_path)


@router.get("/~{group_path}/{slug}")
async def post_page(
    request: Request,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    group_path: str,
    slug: str,
) -> Response:
    return await _post_page(
        request,
        post_service,
        comment_service,
        mod_log_service,
        mod_note_service,
        report_service,
        bookmark_service,
        ignore_service,
        settings,
        slug,
        f"/~{group_path}/{slug}",
    )


def _source_response(request: Request, text: str, back_url: str) -> HTMLResponse:
    # a GET whose response depends on HX-Request, unlike is_htmx's POSTs: the fragment for
    # htmx, a page otherwise. Vary keeps caches from serving one for the other.
    fragment = request.headers.get("hx-request") == "true"
    response = templates.TemplateResponse(
        request,
        "posts/_source.html" if fragment else "posts/source.html",
        {"text": text, "back_url": back_url},
    )
    response.headers["vary"] = "HX-Request"
    return response


# registered before the titled post page, which would take "_source" as a title slug otherwise;
# title_url_slug never starts with "_", so no title's slug is "_source"
@router.get("/~{group_path}/{post_slug}/_source")
async def post_source(request: Request, post_service: PostServiceDep, post_slug: str) -> Response:
    # found by slug only; the group in the URL is ignored
    post, text = await post_service.post_source(post_slug, request.state.viewer)
    return _source_response(request, text, post.url_path)


# registered before the titled post page, as post_source is. Doesn't record a visit: expanding
# a listing preview would otherwise clear the post's new-comment marks.
@router.get("/~{group_path}/{post_slug}/_body")
async def post_body(request: Request, post_service: PostServiceDep, post_slug: str) -> Response:
    # found by slug only; the group in the URL is ignored
    post, text_html = await post_service.post_body(post_slug, request.state.viewer)
    # a GET whose response depends on HX-Request: the fragment for htmx, the post page otherwise
    response: Response
    if request.headers.get("hx-request") == "true":
        response = templates.TemplateResponse(
            request, "posts/_post_body.html", {"text_html": text_html}
        )
    else:
        response = RedirectResponse(post.url_path, status_code=303)
    response.headers["vary"] = "HX-Request"
    return response


@router.get("/~{group_path}/{post_slug}/comments/{comment_slug}/source")
async def comment_source(
    request: Request,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    post_slug: str,
    comment_slug: str,
) -> Response:
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    text = await comment_service.comment_source(post, comment_slug, request.state.viewer)
    return _source_response(request, text, f"{post.url_path}#comment-{comment_slug.lower()}")


@router.get("/~{group_path}/{slug}/{title_slug}")
async def post_page_titled(
    request: Request,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    group_path: str,
    slug: str,
    title_slug: str,
) -> Response:
    return await _post_page(
        request,
        post_service,
        comment_service,
        mod_log_service,
        mod_note_service,
        report_service,
        bookmark_service,
        ignore_service,
        settings,
        slug,
        f"/~{group_path}/{slug}/{title_slug}",
    )


@router.post("/~{group_path}/{post_slug}/comments")
async def comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    preview_service: PreviewServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    post_slug: str,
    text: FormStr = "",
    tags: FormStr = "",
    parent: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    try:
        comment = await comment_service.submit(
            actor=viewer, post=post, parent_slug=parent or None, text=text, tags=tags
        )
    except CommentInvalid as error:
        preview_html = await preview_service.form_preview(error.values["text"])
        if is_htmx(request):
            # the refused form alone, to swap in place
            return templates.TemplateResponse(
                request,
                "comments/_comment_form.html",
                {
                    **comments_context(post, settings, viewer),
                    "parent_slug": error.parent_slug,
                    "values": error.values,
                    "errors": error.errors,
                    "preview_html": preview_html,
                },
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return await _render_post(
            request,
            comment_service,
            mod_log_service,
            mod_note_service,
            report_service,
            bookmark_service,
            ignore_service,
            settings,
            post,
            submitted_comment={
                "parent": error.parent_slug,
                "values": error.values,
                "errors": error.errors,
                "preview_html": preview_html,
            },
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    page = page_origin(request)
    if page is not None and page.kind in COMMENT_ENTRY_KINDS:
        # entry pages show the replied-to comment alone, so the reply is shown on its post
        return see_other(request, f"{post.url_path}#comment-{comment.slug}")
    if is_htmx(request):
        # depth 0 with no "Reply to" link, whatever the comment's place in the tree: the next
        # page load renders it at its depth. htmx-forms.js nests it under its parent.
        token = TreeToken(kind="comment_start", node=CommentNode(comment, comment.text_html or ""))
        return templates.TemplateResponse(
            request,
            "comments/_comment_created.html",
            {
                **comments_context(post, settings, viewer),
                "submitted_comment": None,
                "token": token,
                # slugs are lowercase; submit found the parent case-insensitively
                "parent_slug": parent.lower() or None,
                "mod_note_summaries": await mod_note_service.summaries(viewer, {comment.user_id}),
                "bookmarks": await bookmark_service.state(viewer, comments=[comment]),
            },
            status_code=status.HTTP_201_CREATED,
        )
    return see_other(request, f"{post.url_path}#comment-{comment.slug}")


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
        response = await _render_post(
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


@router.post("/~{group_path}/{post_slug}/delete")
async def delete_post(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    post_slug: str,
    # see page_origin; else back to the post
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.delete_post(actor=viewer, slug=post_slug)
    page = page_origin(request, back)
    if page is not None and page.kind in LISTING_KINDS and is_htmx(request):
        return await _listing_item_response(
            request,
            post,
            mod_note_service=mod_note_service,
            report_service=report_service,
            bookmark_service=bookmark_service,
            ignore_service=ignore_service,
        )
    if page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    # with htmx too: the page's heading and <title> change; slugless now that it's deleted
    return see_other(request, post.url_path)


@router.post("/~{group_path}/{post_slug}/comments/{comment_slug}/delete")
async def delete_comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    post_slug: str,
    comment_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    comment = await comment_service.delete_comment(actor=viewer, post=post, slug=comment_slug)
    page = page_origin(request)
    if page is not None and page.kind in COMMENT_ENTRY_KINDS:
        return see_other(request, page.url)
    return see_other(request, f"{post.url_path}#comment-{comment.slug}")


async def _article_swap(
    request: Request,
    mod_log_service: ModLogService,
    mod_note_service: ModNoteService,
    bookmark_service: BookmarkService,
    ignore_service: IgnoreService,
    settings: Settings,
    post: Post,
) -> HTMLResponse:
    """
    Return the post article, replacing the one on the page, and the post log, swapped out of
    band: the action may have added an entry, as a tag change after the grace period does.
    """
    viewer = request.state.viewer
    article = templates.get_template("posts/_post_article.html").render(
        {
            **_post_article_context(post, settings),
            "request": request,
            "text_html": post.text_html,
            "post_edits": [],
            "mod_note_summaries": await mod_note_service.summaries(viewer, {post.user_id}),
            "bookmarks": await bookmark_service.state(viewer, posts=[post]),
            "ignored": await ignore_service.ignored(viewer, [post]),
        }
    )
    post_log = templates.get_template("posts/_post_log.html").render(
        {
            "request": request,
            "post_log": await mod_log_service.post_log(post, viewer),
            "oob": True,
        }
    )
    return HTMLResponse(
        article + post_log, headers={"hx-retarget": "#post", "hx-reswap": "outerHTML"}
    )


async def _listing_item_response(
    request: Request,
    post: Post,
    *,
    mod_note_service: ModNoteService,
    report_service: ReportService,
    bookmark_service: BookmarkService,
    ignore_service: IgnoreService,
) -> HTMLResponse:
    """
    Return the post's listing item, replacing the one on the page: the htmx response to an
    action sent from a listing. The item's new comment count isn't loaded, so it shows none
    until the listing reloads.
    """
    viewer = request.state.viewer
    return templates.TemplateResponse(
        request,
        "posts/_post_listing_item.html",
        {
            "post": post,
            "mod_note_summaries": await mod_note_service.summaries(viewer, {post.user_id}),
            # None: no Report control, for a banned viewer
            "report_reasons": await report_service.form_reasons()
            if viewer is not None and not viewer.banned
            else None,
            "submitted_report": None,
            "listing_reports": await report_service.listing_reports(viewer, [post]),
            "bookmarks": await bookmark_service.state(viewer, posts=[post]),
            "ignored": await ignore_service.ignored(viewer, [post]),
            "submitted_tags_edit": None,
            "submitted_grant_edit": None,
            "title_max_length": TITLE_MAX_LENGTH,
            "tag_max_length": TAG_MAX_LENGTH,
            "tags_max_count": TAGS_MAX_COUNT,
        },
        headers={"hx-retarget": f"#post-item-{post.slug}", "hx-reswap": "outerHTML"},
    )


@router.post("/~{group_path}/{post_slug}/edit")
async def edit_post(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    preview_service: PreviewServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    post_slug: str,
    # None: the form had no title field, so the title stays
    title: Annotated[str | None, Form()] = None,
    text: FormStr = "",
    tags: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        # found by slug only; the group in the URL is ignored
        post = await post_service.edit_post(
            actor=viewer, slug=post_slug, title=title, text=text, tags=tags
        )
    except PostEditInvalid as error:
        preview_html = await preview_service.form_preview(error.values["text"])
        refused = error.post
        # the re-rendered form keeps the title field exactly when the submitted one had it
        title_editable = title is not None
        if is_htmx(request):
            # the refused form alone, to swap in place
            return templates.TemplateResponse(
                request,
                "posts/_post_edit_form.html",
                {
                    **_post_article_context(refused, settings),
                    "action": f"/~{refused.group.path}/{refused.slug}/edit",
                    "values": error.values,
                    "errors": error.errors,
                    "preview_html": preview_html,
                    "title_editable": title_editable,
                },
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return await _render_post(
            request,
            comment_service,
            mod_log_service,
            mod_note_service,
            report_service,
            bookmark_service,
            ignore_service,
            settings,
            refused,
            submitted_edit={
                "target": "post",
                "values": error.values,
                "errors": error.errors,
                "preview_html": preview_html,
                "title_editable": title_editable,
            },
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    # a form with a title field may have changed the title, and with it the page's URL, heading
    # and <title>: those reload. Otherwise only the article changed.
    if is_htmx(request) and title is None:
        return await _article_swap(
            request,
            mod_log_service,
            mod_note_service,
            bookmark_service,
            ignore_service,
            settings,
            post,
        )
    # no fragment: htmx sets location.href, and a URL that differs from the page's only in its
    # fragment would scroll without loading
    return see_other(request, post.url_path)


@router.post("/~{group_path}/{post_slug}/tags")
async def edit_post_tags(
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
    tags: FormStr = "",
    # see page_origin; else back to the post
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        # found by slug only; the group in the URL is ignored
        post = await post_service.edit_post_tags(actor=viewer, slug=post_slug, tags=tags)
    except PostEditInvalid as error:
        refused = error.post
        if is_htmx(request):
            page = page_origin(request, back)
            # the refused form alone, to swap in place
            return templates.TemplateResponse(
                request,
                "posts/_post_tags_form.html",
                {
                    **_post_article_context(refused, settings),
                    "action": f"/~{refused.group.path}/{refused.slug}/tags",
                    "values": error.values,
                    "errors": error.errors,
                    # as post_actions' key
                    "key": f"post-{refused.slug}"
                    if page is not None and page.kind in LISTING_KINDS
                    else "post",
                },
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return await _render_post(
            request,
            comment_service,
            mod_log_service,
            mod_note_service,
            report_service,
            bookmark_service,
            ignore_service,
            settings,
            refused,
            submitted_tags_edit={
                "values": error.values,
                "errors": error.errors,
                # a resubmit's Referer is this route's URL, so the form carries the origin
                "back": page.url if (page := page_origin(request, back)) is not None else None,
            },
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    page = page_origin(request, back)
    if page is not None and page.kind in LISTING_KINDS and is_htmx(request):
        return await _listing_item_response(
            request,
            post,
            mod_note_service=mod_note_service,
            report_service=report_service,
            bookmark_service=bookmark_service,
            ignore_service=ignore_service,
        )
    # from the post page, its own branch below: the article swap or a reload
    if page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    if is_htmx(request):
        return await _article_swap(
            request,
            mod_log_service,
            mod_note_service,
            bookmark_service,
            ignore_service,
            settings,
            post,
        )
    return see_other(request, post.url_path)


@router.post("/~{group_path}/{post_slug}/mod-edit")
async def edit_post_by_grant(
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
    # None: the form had no such field, so it stays
    title: Annotated[str | None, Form()] = None,
    tags: Annotated[str | None, Form()] = None,
    reason: FormStr = "",
    # see page_origin; else back to the post
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        # found by slug only; the group in the URL is ignored
        post = await post_service.edit_post_by_grant(
            actor=viewer,
            slug=post_slug,
            title=title,
            tags=tags,
            reason=reason,
            origin=request_origin(request),
        )
    except PostEditInvalid as error:
        refused = error.post
        if is_htmx(request):
            page = page_origin(request, back)
            # the refused form alone, to swap in place
            return templates.TemplateResponse(
                request,
                "posts/_post_grant_form.html",
                {
                    **_post_article_context(refused, settings),
                    "action": f"/~{refused.group.path}/{refused.slug}/mod-edit",
                    "values": error.values,
                    "errors": error.errors,
                    # as post_actions' key
                    "key": f"post-{refused.slug}"
                    if page is not None and page.kind in LISTING_KINDS
                    else "post",
                },
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return await _render_post(
            request,
            comment_service,
            mod_log_service,
            mod_note_service,
            report_service,
            bookmark_service,
            ignore_service,
            settings,
            refused,
            submitted_grant_edit={
                "values": error.values,
                "errors": error.errors,
                # a resubmit's Referer is this route's URL, so the form carries the origin
                "back": page.url if (page := page_origin(request, back)) is not None else None,
            },
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    page = page_origin(request, back)
    if page is not None and page.kind in LISTING_KINDS and is_htmx(request):
        return await _listing_item_response(
            request,
            post,
            mod_note_service=mod_note_service,
            report_service=report_service,
            bookmark_service=bookmark_service,
            ignore_service=ignore_service,
        )
    # from the post page, its own branch below: the article swap or a reload
    if page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    # a form with a title field may have changed the title, and with it the page's URL, heading
    # and <title>: those reload. Otherwise only the article changed.
    if is_htmx(request) and title is None:
        return await _article_swap(
            request,
            mod_log_service,
            mod_note_service,
            bookmark_service,
            ignore_service,
            settings,
            post,
        )
    return see_other(request, post.url_path)


@router.post("/~{group_path}/{post_slug}/comments/{comment_slug}/edit")
async def edit_comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    preview_service: PreviewServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    post_slug: str,
    comment_slug: str,
    text: FormStr = "",
    tags: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    try:
        comment = await comment_service.edit_comment(
            actor=viewer, post=post, slug=comment_slug, text=text, tags=tags
        )
    except CommentEditInvalid as error:
        preview_html = await preview_service.form_preview(error.values["text"])
        if is_htmx(request):
            context = comments_context(post, settings, viewer)
            # the refused form alone, to swap in place
            return templates.TemplateResponse(
                request,
                "comments/_comment_edit_form.html",
                {
                    **context,
                    "action": f"{context['comments_url']}/{error.slug}/edit",
                    "slug": error.slug,
                    "values": error.values,
                    "errors": error.errors,
                    "preview_html": preview_html,
                },
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return await _render_post(
            request,
            comment_service,
            mod_log_service,
            mod_note_service,
            report_service,
            bookmark_service,
            ignore_service,
            settings,
            post,
            submitted_edit={
                "target": error.slug,
                "values": error.values,
                "errors": error.errors,
                "preview_html": preview_html,
            },
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    page = page_origin(request)
    on_entry_page = page is not None and page.kind in COMMENT_ENTRY_KINDS
    if is_htmx(request):
        # the comment without its replies, replacing the one on the page. Rendered as in a tree
        # at depth 0: a comment flattened past the nesting cap loses its "Reply to" link until
        # the next page load.
        token = TreeToken(kind="comment_start", node=CommentNode(comment, comment.text_html or ""))
        return templates.TemplateResponse(
            request,
            "comments/_comment_edited.html",
            {
                **comments_context(post, settings, viewer),
                "gate_post_tags": post.entry_gate_tags(viewer) if on_entry_page else [],
                "submitted_comment": None,
                "token": token,
                "mod_note_summaries": await mod_note_service.summaries(viewer, {comment.user_id}),
                "bookmarks": await bookmark_service.state(viewer, comments=[comment]),
            },
            headers={
                "hx-retarget": f"#comment-{comment.slug} > .comment-itself",
                "hx-reswap": "outerHTML",
            },
        )
    if page is not None and on_entry_page:
        return see_other(request, page.url)
    return see_other(request, f"{post.url_path}#comment-{comment.slug}")


# the moderation actions a route accepts: each one's state ("removed", "locked", "deleted",
# "distinguished" or "moved") and the value it sets; deletion and moving have no opposite action,
# so their value is always True
_MOD_ACTIONS = {
    "remove": ("removed", True),
    "restore": ("removed", False),
    "lock": ("locked", True),
    "unlock": ("locked", False),
    "delete": ("deleted", True),
    "distinguish": ("distinguished", True),
    "undistinguish": ("distinguished", False),
    # posts only
    "move": ("moved", True),
}


def _distinguished_as(value: bool, as_: str) -> DistinguishedAs | None:
    """
    Return the `distinguished_as` a distinguish action sets: the form's `as` for `distinguish`,
    `None` for `undistinguish`. Raises a 422 for an `as` outside `DistinguishedAs`.
    """
    if not value:
        return None
    if as_ not in DistinguishedAs:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, "Unknown capacity.")
    return DistinguishedAs(as_)


@router.post("/~{group_path}/{post_slug}/mod/{action}")
async def moderate_post(
    request: Request,
    viewer: CurrentViewer,
    moderation_service: ModerationServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    group_path: str,
    post_slug: str,
    action: str,
    reason: FormStr = "",
    # the path of the group `move` moves the post to; ignored by other actions
    group: FormStr = "",
    # the capacity `distinguish` marks the post in; ignored by other actions
    as_: Annotated[str, Form(alias="as")] = DistinguishedAs.MODERATOR,
    # see page_origin; else back to the post
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    if action not in _MOD_ACTIONS:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    state, value = _MOD_ACTIONS[action]
    origin = request_origin(request)
    try:
        # found by slug only; the group in the URL is ignored
        if state == "removed":
            post = await moderation_service.set_post_removed(
                actor=viewer, slug=post_slug, removed=value, reason=reason, origin=origin
            )
        elif state == "locked":
            post = await moderation_service.set_post_locked(
                actor=viewer, slug=post_slug, locked=value, reason=reason, origin=origin
            )
        elif state == "distinguished":
            post = await moderation_service.set_post_distinguished(
                actor=viewer,
                slug=post_slug,
                distinguished_as=_distinguished_as(value, as_),
                origin=origin,
            )
        elif state == "moved":
            post = await moderation_service.move_post(
                actor=viewer, slug=post_slug, group_path=group, reason=reason, origin=origin
            )
        else:
            post = await moderation_service.admin_delete_post(
                actor=viewer, slug=post_slug, reason=reason, origin=origin
            )
    except ValueError as error:
        # an invalid reason; only the actions with a reason field raise it
        if is_htmx(request):
            # the refused form alone, to swap in place
            return templates.TemplateResponse(
                request,
                "posts/_post_mod_form.html",
                {
                    # the form posts back to this route
                    "path": request.url.path.removesuffix(f"/mod/{action}"),
                    "slug": post_slug.lower(),
                    "action": action,
                    "current_group": group_path.lower(),
                    "group": group.lower(),
                    "reason": reason,
                    "error": str(error),
                },
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    page = page_origin(request, back)
    if page is not None and page.kind in LISTING_KINDS and is_htmx(request):
        return await _listing_item_response(
            request,
            post,
            mod_note_service=mod_note_service,
            report_service=report_service,
            bookmark_service=bookmark_service,
            ignore_service=ignore_service,
        )
    # from the post page, its own branch below: the article swap or a reload
    if page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    # distinguishing changes only the article and the post log
    if is_htmx(request) and state == "distinguished":
        return await _article_swap(
            request,
            mod_log_service,
            mod_note_service,
            bookmark_service,
            ignore_service,
            settings,
            post,
        )
    # a reload: removal and deletion change the page's URL, heading and <title>, a move its URL,
    # a lock the comment form and Reply controls
    return see_other(request, post.url_path)


@router.post("/~{group_path}/{post_slug}/comments/{comment_slug}/mod/{action}")
async def moderate_comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    moderation_service: ModerationServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    bookmark_service: BookmarkServiceDep,
    settings: AppSettings,
    post_slug: str,
    comment_slug: str,
    action: str,
    reason: FormStr = "",
    # the capacity `distinguish` marks the comment in; ignored by other actions
    as_: Annotated[str, Form(alias="as")] = DistinguishedAs.MODERATOR,
    # see page_origin; else back to the comment
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # a comment stays with its post
    if action not in _MOD_ACTIONS or action == "move":
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    state, value = _MOD_ACTIONS[action]
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    origin = request_origin(request)
    try:
        if state == "removed":
            comment = await moderation_service.set_comment_removed(
                actor=viewer,
                post=post,
                slug=comment_slug,
                removed=value,
                reason=reason,
                origin=origin,
            )
        elif state == "locked":
            comment = await moderation_service.set_comment_locked(
                actor=viewer,
                post=post,
                slug=comment_slug,
                locked=value,
                reason=reason,
                origin=origin,
            )
        elif state == "distinguished":
            comment = await moderation_service.set_comment_distinguished(
                actor=viewer,
                post=post,
                slug=comment_slug,
                distinguished_as=_distinguished_as(value, as_),
                origin=origin,
            )
        else:
            comment = await moderation_service.admin_delete_comment(
                actor=viewer, post=post, slug=comment_slug, reason=reason, origin=origin
            )
    except ValueError as error:
        # an invalid reason; only the actions with a reason field raise it
        if is_htmx(request):
            # the refused form alone, to swap in place; it posts back to this route
            return templates.TemplateResponse(
                request,
                "comments/_comment_mod_form.html",
                {
                    "mod_action": request.url.path,
                    "slug": comment_slug.lower(),
                    "action": action,
                    "reason": reason,
                    "error": str(error),
                },
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT, str(error)) from error
    page = page_origin(request, back)
    on_entry_page = page is not None and page.kind in COMMENT_ENTRY_KINDS
    # before the htmx branch: pages other than the post page and comment entry pages have no
    # comment to swap the fragment into
    if (
        page is not None
        and page.kind != OriginKind.POST
        and not (on_entry_page and is_htmx(request))
    ):
        return see_other(request, page.url)
    if is_htmx(request):
        # the comment without its replies, as after an edit; hidden when the actor can't see it
        token = TreeToken(
            kind="comment_start",
            node=CommentNode(comment, await comment_service.comment_html(comment, viewer)),
        )
        headers = {
            "hx-retarget": f"#comment-{comment.slug} > .comment-itself",
            "hx-reswap": "outerHTML",
        }
        context = {
            **comments_context(post, settings, viewer),
            "gate_post_tags": post.entry_gate_tags(viewer) if on_entry_page else [],
            "request": request,
            "submitted_comment": None,
            "token": token,
            "mod_note_summaries": await mod_note_service.summaries(viewer, {comment.user_id}),
            "bookmarks": await bookmark_service.state(viewer, comments=[comment]),
        }
        # comment entry pages have no post log to update
        if state != "distinguished" or on_entry_page:
            return templates.TemplateResponse(
                request, "comments/_comment_edited.html", context, headers=headers
            )
        # distinguishing added a post log entry: the post log follows, swapped out of band
        fragment = templates.get_template("comments/_comment_edited.html").render(context)
        post_log = templates.get_template("posts/_post_log.html").render(
            {
                "request": request,
                "post_log": await mod_log_service.post_log(post, viewer),
                "oob": True,
            }
        )
        return HTMLResponse(fragment + post_log, headers=headers)
    return see_other(request, f"{post.url_path}#comment-{comment.slug}")
