from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import (
    AppSettings,
    BookmarkServiceDep,
    CommentServiceDep,
    CurrentViewer,
    IgnoreServiceDep,
    ModNoteServiceDep,
    ReportServiceDep,
    VoteServiceDep,
    current_viewer,
)
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.post import TITLE_MAX_LENGTH, Post
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT
from endless_moe.routers import Router
from endless_moe.routers._items import comment_entry_html
from endless_moe.templating import templates

router = Router(tags=["bookmarks"], include_in_schema=False, dependencies=[Depends(current_viewer)])


@router.get("/bookmarks")
async def bookmarks(
    request: Request,
    viewer: CurrentViewer,
    bookmark_service: BookmarkServiceDep,
    vote_service: VoteServiceDep,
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
    # None hides the Report control
    report_reasons = None if viewer.banned else await report_service.form_reasons()
    if type is None:
        page = await bookmark_service.items_page(viewer, after_cursor, before_cursor)
        summaries = await mod_note_service.summaries(viewer, {item.user_id for item in page.items})
        posts = [item for item in page.items if isinstance(item, Post)]
        comments = [item for item in page.items if not isinstance(item, Post)]
        votes = await vote_service.state(viewer, posts=posts, comments=comments)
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
                            bookmarks=page.state,
                            votes=votes,
                            mod_note_summaries=summaries,
                        ),
                    )
                )
        return templates.TemplateResponse(
            request,
            "bookmarks/list.html",
            {
                "submitted_report": None,
                "submitted_tags_edit": None,
                "submitted_grant_edit": None,
                "title_max_length": TITLE_MAX_LENGTH,
                "tag_max_length": TAG_MAX_LENGTH,
                "tags_max_count": TAGS_MAX_COUNT,
                "tab": "all",
                "entries": entries,
                "next_after": page.next_after,
                "prev_before": page.prev_before,
                "new_comments": page.new_comments,
                "bookmarks": page.state,
                "votes": votes,
                "ignored": await ignore_service.ignored(viewer, posts),
                "mod_note_summaries": summaries,
                "report_reasons": report_reasons,
                "listing_reports": await report_service.listing_reports(viewer, posts),
            },
        )
    if type == "comment":
        comment_page = await bookmark_service.comments_page(viewer, after_cursor, before_cursor)
        summaries = await mod_note_service.summaries(
            viewer, {comment.user_id for comment in comment_page.comments}
        )
        votes = await vote_service.state(viewer, comments=comment_page.comments)
        comment_entries = [
            await comment_entry_html(
                request,
                comment,
                viewer=viewer,
                settings=settings,
                comment_service=comment_service,
                report_service=report_service,
                report_reasons=report_reasons,
                bookmarks=comment_page.state,
                votes=votes,
                mod_note_summaries=summaries,
            )
            for comment in comment_page.comments
        ]
        return templates.TemplateResponse(
            request,
            "bookmarks/list.html",
            {
                "tab": type,
                "comment_entries": comment_entries,
                "next_after": comment_page.next_after,
                "prev_before": comment_page.prev_before,
            },
        )
    if type != "post":
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    post_page = await bookmark_service.posts_page(viewer, after_cursor, before_cursor)
    return templates.TemplateResponse(
        request,
        "bookmarks/list.html",
        {
            "submitted_report": None,
            "submitted_tags_edit": None,
            "submitted_grant_edit": None,
            "title_max_length": TITLE_MAX_LENGTH,
            "tag_max_length": TAG_MAX_LENGTH,
            "tags_max_count": TAGS_MAX_COUNT,
            "tab": type,
            "posts": post_page.posts,
            "next_after": post_page.next_after,
            "prev_before": post_page.prev_before,
            "new_comments": post_page.new_comments,
            "bookmarks": post_page.state,
            "votes": await vote_service.state(viewer, posts=post_page.posts),
            "ignored": await ignore_service.ignored(viewer, post_page.posts),
            "mod_note_summaries": await mod_note_service.summaries(
                viewer, {post.user_id for post in post_page.posts}
            ),
            "report_reasons": report_reasons,
            "listing_reports": await report_service.listing_reports(viewer, post_page.posts),
        },
    )
