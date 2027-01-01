from typing import Annotated

from fastapi import Depends, Form, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import (
    BookmarkServiceDep,
    CurrentViewer,
    IgnoreServiceDep,
    ModNoteServiceDep,
    ReportServiceDep,
    VoteServiceDep,
    current_viewer,
)
from endless_moe.lib.cursors import TimeCursor
from endless_moe.models.listing import ListingFilter
from endless_moe.models.post import TITLE_MAX_LENGTH
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT
from endless_moe.models.viewer import Viewer
from endless_moe.routers import (
    OriginKind,
    Router,
    is_htmx,
    page_origin,
    parse_filter,
    see_other,
)
from endless_moe.services.ignores import (
    LISTING_IGNORES_MAX,
    IgnoreService,
    ListingIgnoreLimitReached,
    can_be_ignored,
)
from endless_moe.templating import templates

IGNORED_TAGS_PATH = "/ignored/tags"

# None if the field is missing or empty
OptionalFormStr = Annotated[str | None, Form()]

router = Router(tags=["ignores"], include_in_schema=False, dependencies=[Depends(current_viewer)])


@router.get("/ignored")
async def ignored(
    request: Request,
    viewer: CurrentViewer,
    ignore_service: IgnoreServiceDep,
    bookmark_service: BookmarkServiceDep,
    vote_service: VoteServiceDep,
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
            "votes": await vote_service.state(viewer, posts=page.posts),
            # every post on this page is one the viewer ignored
            "ignored": frozenset(post.id for post in page.posts),
            "mod_note_summaries": await mod_note_service.summaries(
                viewer, {post.user_id for post in page.posts}
            ),
            # None hides the Report control
            "report_reasons": None if viewer.banned else await report_service.form_reasons(),
            "listing_reports": await report_service.listing_reports(viewer, page.posts),
        },
    )


def _submitted_filter(tag: str | None, domain: str | None) -> ListingFilter:
    submitted = parse_filter(tag, domain)
    if submitted is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    return submitted


async def _ignored_tags_page(
    request: Request, ignore_service: IgnoreService, viewer: Viewer, *, error: str | None = None
) -> Response:
    return templates.TemplateResponse(
        request,
        "ignores/tags.html",
        {"entries": await ignore_service.ignored_filters(viewer), "error": error},
        status_code=status.HTTP_200_OK if error is None else status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


def _filter_toggle(
    request: Request, item: ListingFilter, *, ignored: bool, error: str | None = None
) -> Response:
    """Return the Ignore or Unignore button that replaces the submitted one for htmx."""
    return templates.TemplateResponse(
        request,
        "ignores/_filter_ignore_toggle.html",
        {"item": item, "ignored": ignored, "error": error},
        status_code=status.HTTP_200_OK if error is None else status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


@router.get(IGNORED_TAGS_PATH)
async def ignored_tags(
    request: Request, viewer: CurrentViewer, ignore_service: IgnoreServiceDep
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    return await _ignored_tags_page(request, ignore_service, viewer)


@router.post(f"{IGNORED_TAGS_PATH}/add")
async def ignore_filter(
    request: Request,
    viewer: CurrentViewer,
    ignore_service: IgnoreServiceDep,
    tag: OptionalFormStr = None,
    domain: OptionalFormStr = None,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    submitted = _submitted_filter(tag, domain)
    if not can_be_ignored(submitted):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    try:
        await ignore_service.ignore_filter(viewer, submitted)
    except ListingIgnoreLimitReached:
        error = f"You can ignore up to {LISTING_IGNORES_MAX:,} tags and domains."
        if is_htmx(request):
            return _filter_toggle(request, submitted, ignored=False, error=error)
        return await _ignored_tags_page(request, ignore_service, viewer, error=error)
    if is_htmx(request):
        return _filter_toggle(request, submitted, ignored=True)
    page = page_origin(request)
    return see_other(request, page.url if page is not None else IGNORED_TAGS_PATH)


@router.post(f"{IGNORED_TAGS_PATH}/remove")
async def unignore_filter(
    request: Request,
    viewer: CurrentViewer,
    ignore_service: IgnoreServiceDep,
    tag: OptionalFormStr = None,
    domain: OptionalFormStr = None,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    submitted = _submitted_filter(tag, domain)
    await ignore_service.unignore_filter(viewer, submitted)
    page = page_origin(request)
    if is_htmx(request):
        if page is not None and page.kind is OriginKind.IGNORED_TAGS:
            return templates.TemplateResponse(
                request,
                "ignores/_filter_ignores.html",
                {"entries": await ignore_service.ignored_filters(viewer)},
            )
        return _filter_toggle(request, submitted, ignored=False)
    return see_other(request, page.url if page is not None else IGNORED_TAGS_PATH)
