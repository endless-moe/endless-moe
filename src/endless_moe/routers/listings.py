from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, Response

from endless_moe.data.posts import PostPage
from endless_moe.deps import (
    BookmarkServiceDep,
    IgnoreServiceDep,
    ModNoteServiceDep,
    PostServiceDep,
    ReportServiceDep,
    VoteServiceDep,
    current_viewer,
)
from endless_moe.models.group import Group
from endless_moe.models.listing import (
    ListingFilter,
    ListingPeriod,
    ListingView,
    PostSort,
)
from endless_moe.models.post import TITLE_MAX_LENGTH
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT
from endless_moe.routers import Router, parse_filter
from endless_moe.routers._items import (
    moved,
)
from endless_moe.services.bookmarks import BookmarkService
from endless_moe.services.ignores import IgnoreService
from endless_moe.services.mod_notes import ModNoteService
from endless_moe.services.reports import ReportService
from endless_moe.services.votes import VoteService
from endless_moe.templating import templates

router = Router(tags=["posts"], include_in_schema=False, dependencies=[Depends(current_viewer)])


def _parse_listing(
    sort: str | None, period: str | None, after: str | None, before: str | None
) -> ListingView | None:
    """
    Get the view from the URL, or None if it has neither `sort` nor `period`.

    If only one is given, the other is activity or all time instead of the viewer's saved default.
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
    vote_service: VoteService,
    ignore_service: IgnoreService,
    page: PostPage,
    view: ListingView,
    default_view: ListingView,
    group: Group | None = None,
    *,
    has_own_default: bool = False,
    all_subgroups: bool = False,
    has_subgroups: bool = False,
    listing_filter: ListingFilter | None = None,
    all_groups: bool = False,
    unfiltered: bool = False,
) -> HTMLResponse:
    viewer = request.state.viewer
    url = request.url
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
            "listing_filter": listing_filter,
            # None hides the Ignore button
            "filter_ignored": await ignore_service.filter_ignored(viewer, listing_filter),
            "all_groups": all_groups,
            "unfiltered": unfiltered,
            "ignores_apply": page.ignores_apply,
            # the tag and domain links of the posts filter this listing
            "filter_base": f"{url.path}?{url.query}" if url.query else url.path,
            "submit_group": group,
            "mod_note_summaries": summaries,
            # None hides the Report control
            "report_reasons": await report_service.form_reasons()
            if viewer is not None and not viewer.banned
            else None,
            "submitted_report": None,
            "listing_reports": await report_service.listing_reports(viewer, page.posts),
            "bookmarks": await bookmark_service.state(viewer, posts=page.posts),
            "votes": await vote_service.state(viewer, posts=page.posts),
            "ignored": await ignore_service.ignored(viewer, page.posts),
            "submitted_tags_edit": None,
            "submitted_grant_edit": None,
            "title_max_length": TITLE_MAX_LENGTH,
            "tag_max_length": TAG_MAX_LENGTH,
            "tags_max_count": TAGS_MAX_COUNT,
        },
    )


@router.get("/")
async def front_page(
    request: Request,
    post_service: PostServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    after: str | None = None,
    before: str | None = None,
    sort: str | None = None,
    period: str | None = None,
    tag: str | None = None,
    domain: str | None = None,
    all_groups: str | None = None,
    unfiltered: str | None = None,
) -> Response:
    viewer = request.state.viewer
    default_view = ListingView() if viewer is None else viewer.preferences.home_view
    view = _parse_listing(sort, period, after, before) or default_view
    listing_filter = parse_filter(tag, domain)
    # the home page only lists all groups for a filter
    if all_groups is not None and (all_groups != "1" or listing_filter is None):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    if unfiltered not in (None, "1"):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    page = await post_service.front_page(
        after,
        before,
        view.sort,
        view.period,
        viewer,
        listing_filter=listing_filter,
        all_groups=all_groups is not None,
        unfiltered=unfiltered is not None,
    )
    return await _listing_page(
        request,
        mod_note_service,
        report_service,
        bookmark_service,
        vote_service,
        ignore_service,
        page,
        view,
        default_view,
        listing_filter=listing_filter,
        all_groups=all_groups is not None,
        unfiltered=unfiltered is not None,
    )


@router.get("/~{group_path}")
async def group_page(
    request: Request,
    post_service: PostServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    group_path: str,
    after: str | None = None,
    before: str | None = None,
    sort: str | None = None,
    period: str | None = None,
    all_subgroups: str | None = None,
    tag: str | None = None,
    domain: str | None = None,
    unfiltered: str | None = None,
) -> Response:
    view = _parse_listing(sort, period, after, before)
    listing_filter = parse_filter(tag, domain)
    if all_subgroups not in (None, "1") or unfiltered not in (None, "1"):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    listing = await post_service.group_page(
        group_path,
        after,
        before,
        view,
        request.state.viewer,
        all_subgroups=all_subgroups is not None,
        listing_filter=listing_filter,
        unfiltered=unfiltered is not None,
    )
    group = listing.group
    if group.path != group_path:
        query = request.url.query
        return moved(f"/~{group.path}?{query}" if query else f"/~{group.path}")
    return await _listing_page(
        request,
        mod_note_service,
        report_service,
        bookmark_service,
        vote_service,
        ignore_service,
        listing.page,
        listing.view,
        listing.default_view,
        group,
        has_own_default=listing.has_own_default,
        all_subgroups=all_subgroups is not None,
        has_subgroups=listing.has_subgroups,
        listing_filter=listing_filter,
        unfiltered=unfiltered is not None,
    )
