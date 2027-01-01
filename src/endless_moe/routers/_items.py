"""Rendering shared by the pages that show posts or comments."""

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
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT, series_titles
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.routers import OriginKind, page_origin
from endless_moe.services.bookmarks import BookmarkService, BookmarkState
from endless_moe.services.comment_tree import CommentNode, TreeToken
from endless_moe.services.comments import CommentService
from endless_moe.services.ignores import IgnoreService
from endless_moe.services.mod_log import ModLogService
from endless_moe.services.mod_notes import ModNoteService, ModNoteSummary
from endless_moe.services.reports import ReportService
from endless_moe.services.votes import VoteService, VoteState
from endless_moe.templating import templates


def moved(path: str) -> RedirectResponse:
    # Starlette percent-encodes non-ASCII in the Location header
    return RedirectResponse(path, status_code=status.HTTP_301_MOVED_PERMANENTLY)


def comments_context(post: Post, settings: Settings, viewer: Viewer | None) -> dict[str, object]:
    """Get the context shared by everything that uses comments/_comment_macros.html."""
    return {
        # post tags to gate each comment with. the post page gates the post itself instead
        "gate_post_tags": [],
        "purge_retention": settings.purge_retention,
        # not url_path, which can end in a title
        "comments_url": f"/~{post.group.path}/{post.slug}/comments",
        "post_slug": post.slug,
        # for comment permalinks
        "post_path": post.url_path,
        # a comment isn't gated for tags that the post's gate covers
        "post_tags": post.tags,
        # offered as spoiler tags in the comment forms
        "series_titles": series_titles(post.tags) if post.visible_to(viewer) else [],
        "comments_open": post.deleted_at is None
        and not (viewer is not None and viewer.banned)
        and (post.locked_at is None or (viewer is not None and viewer.may(Grant.POST_LOCK))),
        "comments_locked": post.locked_at is not None and post.deleted_at is None,
        "text_max_length": TEXT_MAX_LENGTH,
        "tag_max_length": TAG_MAX_LENGTH,
        "tags_max_count": TAGS_MAX_COUNT,
        # `render_post` sets this after a refused edit
        "submitted_edit": None,
        # None hides the Report control. htmx fragments leave out the control and the reports until
        # the next page load
        "report_reasons": None,
        "submitted_report": None,
        # keyed by "post" or comment slug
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
    votes: VoteState,
    mod_note_summaries: dict[int, ModNoteSummary],
) -> str:
    """
    Render a comment as a listing entry with a line above it that links to its post.

    `comment` needs its post, author and remover loaded. If `report_reasons` is None, the Report
    control is hidden.
    """
    post = comment.post
    token = TreeToken(
        kind="comment_start",
        node=CommentNode(comment, await comment_service.comment_html(comment, viewer)),
    )
    # rendered on its own because the macros need the context of this comment's post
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
            "votes": votes,
            "mod_note_summaries": mod_note_summaries,
        }
    )


def post_article_context(post: Post, settings: Settings) -> dict[str, object]:
    """Get the context for posts/_post_article.html except the request and the post's content."""
    return {
        "post": post,
        "title_editable": post.in_edit_grace(datetime.now(UTC), settings.edit_grace),
        "purge_retention": settings.purge_retention,
        "title_max_length": TITLE_MAX_LENGTH,
        "text_max_length": TEXT_MAX_LENGTH,
        "tag_max_length": TAG_MAX_LENGTH,
        "tags_max_count": TAGS_MAX_COUNT,
        # `render_post` sets these after a refused form
        "submitted_edit": None,
        "submitted_grant_edit": None,
        "submitted_tags_edit": None,
        # None hides the Report control. htmx fragments leave out the control and the reports until
        # the next page load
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
    vote_service: VoteService,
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
        # these are set after the form was refused
        "submitted_comment": submitted_comment,
        "submitted_edit": submitted_edit,
        "submitted_grant_edit": submitted_grant_edit,
        "submitted_tags_edit": submitted_tags_edit,
        "post_log": await mod_log_service.post_log(post, viewer),
        "mod_note_summaries": await mod_note_service.summaries(viewer, author_ids),
        # None hides the Report control
        "report_reasons": await report_service.form_reasons()
        if viewer is not None and not viewer.banned
        else None,
        # also set after a report was sent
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
        "votes": await vote_service.state(
            viewer,
            posts=[post],
            comments=[token.node.comment for token in thread.tokens if token.node is not None],
        ),
        "ignored": await ignore_service.ignored(viewer, [post]),
    }
    return templates.TemplateResponse(request, "posts/post.html", context, status_code=status_code)


def source_response(request: Request, text: str, back_url: str) -> HTMLResponse:
    # is_htmx ignores GET requests. Vary stops caches from serving the fragment as the page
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
    vote_service: VoteService,
    ignore_service: IgnoreService,
    settings: Settings,
    post: Post,
) -> HTMLResponse:
    """
    Build the htmx response that replaces the article on the post page.

    It also replaces the post log because the action may have added an entry.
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
            "votes": await vote_service.state(viewer, posts=[post]),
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
    vote_service: VoteService,
    ignore_service: IgnoreService,
) -> HTMLResponse:
    """
    Build the htmx response that replaces a post's item in a listing.

    The new comment count is missing until the listing reloads.
    """
    viewer = request.state.viewer
    origin = page_origin(request)
    return templates.TemplateResponse(
        request,
        "posts/_post_listing_item.html",
        {
            "post": post,
            # the tag and domain links filter the listing the action came from. on other pages they
            # lead to the post's group
            "filter_base": origin.url
            if origin is not None and origin.kind == OriginKind.POST_LISTING
            else None,
            "mod_note_summaries": await mod_note_service.summaries(viewer, {post.user_id}),
            # None hides the Report control
            "report_reasons": await report_service.form_reasons()
            if viewer is not None and not viewer.banned
            else None,
            "submitted_report": None,
            "listing_reports": await report_service.listing_reports(viewer, [post]),
            "bookmarks": await bookmark_service.state(viewer, posts=[post]),
            "votes": await vote_service.state(viewer, posts=[post]),
            "ignored": await ignore_service.ignored(viewer, [post]),
            "submitted_tags_edit": None,
            "submitted_grant_edit": None,
            "title_max_length": TITLE_MAX_LENGTH,
            "tag_max_length": TAG_MAX_LENGTH,
            "tags_max_count": TAGS_MAX_COUNT,
        },
        headers={"hx-retarget": f"#post-item-{post.slug}", "hx-reswap": "outerHTML"},
    )
