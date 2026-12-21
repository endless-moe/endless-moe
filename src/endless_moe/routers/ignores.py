from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import (
    BookmarkServiceDep,
    CurrentViewer,
    IgnoreServiceDep,
    ModNoteServiceDep,
    ReportServiceDep,
    current_viewer,
)
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.post import TITLE_MAX_LENGTH
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT
from endless_moe.routers import Router
from endless_moe.templating import templates

router = Router(tags=["ignores"], include_in_schema=False, dependencies=[Depends(current_viewer)])


@router.get("/ignored")
async def ignored(
    request: Request,
    viewer: CurrentViewer,
    ignore_service: IgnoreServiceDep,
    bookmark_service: BookmarkServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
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
    page = await ignore_service.page(viewer, after_cursor, before_cursor)
    return templates.TemplateResponse(
        request,
        "ignores/list.html",
        {
            "submitted_report": None,
            "submitted_tags_edit": None,
            "submitted_grant_edit": None,
            "title_max_length": TITLE_MAX_LENGTH,
            "tag_max_length": TAG_MAX_LENGTH,
            "tags_max_count": TAGS_MAX_COUNT,
            "posts": page.posts,
            "next_after": page.next_after,
            "prev_before": page.prev_before,
            "new_comments": page.new_comments,
            "bookmarks": await bookmark_service.state(viewer, posts=page.posts),
            # every post on this page is one the viewer ignored
            "ignored": frozenset(post.id for post in page.posts),
            "mod_note_summaries": await mod_note_service.summaries(
                viewer, {post.user_id for post in page.posts}
            ),
            # None: no Report control, for a banned viewer
            "report_reasons": None if viewer.banned else await report_service.form_reasons(),
            "listing_reports": await report_service.listing_reports(viewer, page.posts),
        },
    )
