from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import (
    AppSettings,
    BookmarkServiceDep,
    CommentServiceDep,
    CurrentViewer,
    IgnoreServiceDep,
    ModNoteServiceDep,
    PostServiceDep,
    ReportServiceDep,
    VoteServiceDep,
    current_viewer,
)
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.comment import Comment
from endless_moe.models.post import TITLE_MAX_LENGTH, Post
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT
from endless_moe.routers import OriginKind, Router, is_htmx, page_origin, see_other
from endless_moe.routers._items import comment_entry_html
from endless_moe.services.votes import VoteState
from endless_moe.templating import templates

router = Router(tags=["votes"], include_in_schema=False, dependencies=[Depends(current_viewer)])


@router.get("/votes")
async def votes(
    request: Request,
    viewer: CurrentViewer,
    vote_service: VoteServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    comment_service: CommentServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    settings: AppSettings,
    type: str | None = None,
    after: str | None = None,
    before: str | None = None,
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    # the site never writes both cursors in one link
    if after is not None and before is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    after_cursor = None
    if after is not None:
        after_cursor = TimeCursor.parse(after)
        if after_cursor is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
    before_cursor = None
    if before is not None:
        before_cursor = TimeCursor.parse(before)
        if before_cursor is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
    voting_days = settings.voting_period.days
    # None hides the Report control
    report_reasons = None if viewer.banned else await report_service.form_reasons()
    if type is None:
        page = await vote_service.items_page(viewer, after_cursor, before_cursor)
        summaries = await mod_note_service.summaries(viewer, {item.user_id for item in page.items})
        posts = [item for item in page.items if isinstance(item, Post)]
        comments = [item for item in page.items if not isinstance(item, Post)]
        bookmarks = await bookmark_service.state(viewer, posts=posts, comments=comments)
        entries: list[tuple[str, Post | str]] = []
        for item in page.items:
            if isinstance(item, Post):
                entries.append(("post", item))
            else:
                entries.append(
                    (
                        "comment",
                        await comment_entry_html(
                            request,
                            item,
                            viewer=viewer,
                            settings=settings,
                            comment_service=comment_service,
                            report_service=report_service,
                            report_reasons=report_reasons,
                            bookmarks=bookmarks,
                            votes=page.state,
                            mod_note_summaries=summaries,
                        ),
                    )
                )
        return templates.TemplateResponse(
            request,
            "votes/list.html",
            {
                "submitted_report": None,
                "submitted_tags_edit": None,
                "submitted_grant_edit": None,
                "title_max_length": TITLE_MAX_LENGTH,
                "tag_max_length": TAG_MAX_LENGTH,
                "tags_max_count": TAGS_MAX_COUNT,
                "tab": "all",
                "voting_days": voting_days,
                "entries": entries,
                "next_after": page.next_after,
                "prev_before": page.prev_before,
                "new_comments": page.new_comments,
                "bookmarks": bookmarks,
                "votes": page.state,
                "ignored": await ignore_service.ignored(viewer, posts),
                "mod_note_summaries": summaries,
                "report_reasons": report_reasons,
                "listing_reports": await report_service.listing_reports(viewer, posts),
            },
        )
    if type == "comment":
        comment_page = await vote_service.comments_page(viewer, after_cursor, before_cursor)
        summaries = await mod_note_service.summaries(
            viewer, {comment.user_id for comment in comment_page.comments}
        )
        bookmarks = await bookmark_service.state(viewer, comments=comment_page.comments)
        comment_entries = [
            await comment_entry_html(
                request,
                comment,
                viewer=viewer,
                settings=settings,
                comment_service=comment_service,
                report_service=report_service,
                report_reasons=report_reasons,
                bookmarks=bookmarks,
                votes=comment_page.state,
                mod_note_summaries=summaries,
            )
            for comment in comment_page.comments
        ]
        return templates.TemplateResponse(
            request,
            "votes/list.html",
            {
                "tab": type,
                "voting_days": voting_days,
                "comment_entries": comment_entries,
                "next_after": comment_page.next_after,
                "prev_before": comment_page.prev_before,
            },
        )
    if type != "post":
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    post_page = await vote_service.posts_page(viewer, after_cursor, before_cursor)
    return templates.TemplateResponse(
        request,
        "votes/list.html",
        {
            "submitted_report": None,
            "submitted_tags_edit": None,
            "submitted_grant_edit": None,
            "title_max_length": TITLE_MAX_LENGTH,
            "tag_max_length": TAG_MAX_LENGTH,
            "tags_max_count": TAGS_MAX_COUNT,
            "tab": type,
            "voting_days": voting_days,
            "posts": post_page.posts,
            "next_after": post_page.next_after,
            "prev_before": post_page.prev_before,
            "new_comments": post_page.new_comments,
            "bookmarks": await bookmark_service.state(viewer, posts=post_page.posts),
            "votes": post_page.state,
            "ignored": await ignore_service.ignored(viewer, post_page.posts),
            "mod_note_summaries": await mod_note_service.summaries(
                viewer, {post.user_id for post in post_page.posts}
            ),
            "report_reasons": report_reasons,
            "listing_reports": await report_service.listing_reports(viewer, post_page.posts),
        },
    )


def _post_vote_changed(request: Request, post: Post, *, voted: bool) -> Response:
    """Return the opposite button for htmx or redirect to the page the form was on."""
    if is_htmx(request):
        # voting is still open for the viewer because the service refuses the vote otherwise
        ids = frozenset({post.id})
        votes = VoteState(open_post_ids=ids, post_ids=ids if voted else frozenset())
        return templates.TemplateResponse(
            request, "votes/_post_vote.html", {"post": post, "votes": votes}
        )
    page = page_origin(request)
    return see_other(request, page.url if page is not None else post.url_path)


@router.post("/~{group_path}/{post_slug}/vote")
async def vote_post(
    request: Request, viewer: CurrentViewer, vote_service: VoteServiceDep, post_slug: str
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # the group in the URL isn't checked
    post = await vote_service.vote_post(viewer, post_slug)
    return _post_vote_changed(request, post, voted=True)


@router.post("/~{group_path}/{post_slug}/unvote")
async def unvote_post(
    request: Request, viewer: CurrentViewer, vote_service: VoteServiceDep, post_slug: str
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # the group in the URL isn't checked
    post = await vote_service.unvote_post(viewer, post_slug)
    return _post_vote_changed(request, post, voted=False)


def _comment_vote_changed(
    request: Request, post: Post, comment: Comment, *, voted: bool
) -> Response:
    """Return the opposite button for htmx or redirect to the page the form was on."""
    if is_htmx(request):
        # voting is still open for the viewer because the service refuses the vote otherwise
        ids = frozenset({comment.id})
        return templates.TemplateResponse(
            request,
            "votes/_comment_vote.html",
            {
                "comment": comment,
                # not url_path, which can end in a title
                "url": f"/~{post.group.path}/{post.slug}/comments/{comment.slug}",
                "votes": VoteState(open_comment_ids=ids, comment_ids=ids if voted else frozenset()),
            },
        )
    page = page_origin(request)
    if page is None:
        return see_other(request, f"{post.url_path}#comment-{comment.slug}")
    if page.kind == OriginKind.POST:
        return see_other(request, f"{page.url}#comment-{comment.slug}")
    return see_other(request, page.url)


@router.post("/~{group_path}/{post_slug}/comments/{comment_slug}/vote")
async def vote_comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    vote_service: VoteServiceDep,
    post_slug: str,
    comment_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # the group in the URL isn't checked
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    comment = await vote_service.vote_comment(viewer, post, comment_slug)
    return _comment_vote_changed(request, post, comment, voted=True)


@router.post("/~{group_path}/{post_slug}/comments/{comment_slug}/unvote")
async def unvote_comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    vote_service: VoteServiceDep,
    post_slug: str,
    comment_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # the group in the URL isn't checked
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    comment = await vote_service.unvote_comment(viewer, post, comment_slug)
    return _comment_vote_changed(request, post, comment, voted=False)
