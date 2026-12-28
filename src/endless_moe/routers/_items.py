"""Rendering shared by the post and comment routes, and by other pages listing them."""

from datetime import UTC, datetime

from fastapi import Request, status
from fastapi.responses import HTMLResponse, RedirectResponse

from endless_moe.config import Settings
from endless_moe.models.comment import Comment
from endless_moe.models.post import (
    TEXT_MAX_LENGTH,
    TITLE_MAX_LENGTH,
    Post,
)
from endless_moe.models.report import ReportReason
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.bookmarks import BookmarkService, BookmarkState
from endless_moe.services.comment_tree import CommentNode, TreeToken
from endless_moe.services.comments import CommentService
from endless_moe.services.ignores import IgnoreService
from endless_moe.services.mod_log import ModLogService
from endless_moe.services.mod_notes import ModNoteService, ModNoteSummary
from endless_moe.services.reports import ReportService
from endless_moe.templating import templates


def moved(path: str) -> RedirectResponse:
    # Starlette percent-encodes non-ASCII in the Location header
    return RedirectResponse(path, status_code=status.HTTP_301_MOVED_PERMANENTLY)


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


def post_article_context(post: Post, settings: Settings) -> dict[str, object]:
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


async def render_post(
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
        **post_article_context(post, settings),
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


def source_response(request: Request, text: str, back_url: str) -> HTMLResponse:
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


async def article_swap(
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
            **post_article_context(post, settings),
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


async def listing_item_response(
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
