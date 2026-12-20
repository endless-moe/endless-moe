from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.data.bookmarks import BookmarkCursor
from endless_moe.deps import (
    AppSettings,
    BookmarkServiceDep,
    CommentServiceDep,
    CurrentViewer,
    ModNoteServiceDep,
    ReportServiceDep,
    current_viewer,
)
from endless_moe.models.post import TITLE_MAX_LENGTH
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT
from endless_moe.routers import Router
from endless_moe.routers.posts import comments_context
from endless_moe.services.comment_tree import CommentNode, TreeToken
from endless_moe.templating import templates

router = Router(tags=["bookmarks"], include_in_schema=False, dependencies=[Depends(current_viewer)])


@router.get("/bookmarks")
async def bookmarks(
    request: Request,
    viewer: CurrentViewer,
    bookmark_service: BookmarkServiceDep,
    comment_service: CommentServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    settings: AppSettings,
    type: str = "post",
    after: str | None = None,
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    cursor = None
    if after is not None:
        cursor = BookmarkCursor.parse(after)
        if cursor is None:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
    # None: no Report control, for a banned viewer
    report_reasons = None if viewer.banned else await report_service.form_reasons()
    if type == "comment":
        comment_page = await bookmark_service.comments_page(viewer, cursor)
        summaries = await mod_note_service.summaries(
            viewer, {comment.user_id for comment in comment_page.comments}
        )
        # rendered one by one: each entry's comment macros read its own post's context
        entries = []
        for comment in comment_page.comments:
            post = comment.post
            token = TreeToken(
                kind="comment_start",
                node=CommentNode(comment, await comment_service.comment_html(comment, viewer)),
            )
            entries.append(
                templates.get_template("bookmarks/_comment_entry.html").render(
                    {
                        **comments_context(post, settings, viewer),
                        "request": request,
                        "post": post,
                        "token": token,
                        "gate_post_tags": post.entry_gate_tags(viewer),
                        "submitted_comment": None,
                        "report_reasons": report_reasons,
                        "item_reports": await report_service.item_reports(viewer, post, [comment]),
                        "bookmarks": comment_page.state,
                        "mod_note_summaries": summaries,
                    }
                )
            )
        return templates.TemplateResponse(
            request,
            "bookmarks/list.html",
            {"tab": type, "comment_entries": entries, "next_after": comment_page.next_after},
        )
    if type != "post":
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    page = await bookmark_service.posts_page(viewer, cursor)
    return templates.TemplateResponse(
        request,
        "bookmarks/list.html",
        {
            "tab": type,
            "posts": page.posts,
            "next_after": page.next_after,
            "new_comments": page.new_comments,
            "bookmarks": page.state,
            "mod_note_summaries": await mod_note_service.summaries(
                viewer, {post.user_id for post in page.posts}
            ),
            "report_reasons": report_reasons,
            "submitted_report": None,
            "listing_reports": await report_service.listing_reports(viewer, page.posts),
            "submitted_tags_edit": None,
            "submitted_grant_edit": None,
            "title_max_length": TITLE_MAX_LENGTH,
            "tag_max_length": TAG_MAX_LENGTH,
            "tags_max_count": TAGS_MAX_COUNT,
        },
    )
