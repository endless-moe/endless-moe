from typing import Annotated

from fastapi import Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.config import Settings
from endless_moe.deps import (
    AppSettings,
    BanServiceDep,
    BookmarkServiceDep,
    CommentServiceDep,
    CurrentViewer,
    GrantServiceDep,
    IgnoreServiceDep,
    InviteServiceDep,
    ModNoteServiceDep,
    PostServiceDep,
    ReportServiceDep,
    VoteServiceDep,
    current_viewer,
)
from endless_moe.lib.cursors import ItemKind, TimeCursor
from endless_moe.models.post import TITLE_MAX_LENGTH, Post
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT
from endless_moe.models.user import User
from endless_moe.models.user_grant import GRANT_LABELS, Grant
from endless_moe.routers import FormStr, Router, is_htmx, request_origin
from endless_moe.routers._items import comment_entry_html
from endless_moe.services.bans import BanService
from endless_moe.services.bookmarks import BookmarkService
from endless_moe.services.comments import CommentService
from endless_moe.services.grants import GrantService
from endless_moe.services.ignores import IgnoreService
from endless_moe.services.invites import INVITES_AVAILABLE_MAX, InviteService
from endless_moe.services.mod_notes import ModNoteService
from endless_moe.services.posts import PostService, UserPage
from endless_moe.services.reports import ReportService
from endless_moe.services.votes import VoteService
from endless_moe.templating import templates

router = Router(tags=["users"], include_in_schema=False, dependencies=[Depends(current_viewer)])

INVITES_INVALID = f"Enter a whole number from 0 to {INVITES_AVAILABLE_MAX}."


async def _user_page(
    request: Request,
    mod_note_service: ModNoteService,
    ban_service: BanService,
    grant_service: GrantService,
    report_service: ReportService,
    bookmark_service: BookmarkService,
    vote_service: VoteService,
    ignore_service: IgnoreService,
    comment_service: CommentService,
    settings: Settings,
    profile_user: User,
    kind: ItemKind | None,
    page: UserPage,
    *,
    invite_count: int | None,
    invites_value: str | None = None,
    invites_error: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    viewer = request.state.viewer
    posts = [item for item in page.items if isinstance(item, Post)]
    comments = [item for item in page.items if not isinstance(item, Post)]
    # None hides the Report control
    report_reasons = await report_service.form_reasons() if not viewer.banned else None
    bookmarks = await bookmark_service.state(viewer, posts=posts, comments=comments)
    votes = await vote_service.state(viewer, posts=posts, comments=comments)
    # every item on the page is the profile user's
    mod_note_summaries = await mod_note_service.summaries(viewer, {profile_user.id})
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
                        votes=votes,
                        mod_note_summaries=mod_note_summaries,
                    ),
                )
            )
    return templates.TemplateResponse(
        request,
        "users/user.html",
        {
            "profile_user": profile_user,
            "profile_grants": await grant_service.site_grants(profile_user),
            "invite_count": invite_count,
            "tab": "all" if kind is None else kind.value,
            "entries": entries,
            "next_after": page.next_after,
            "prev_before": page.prev_before,
            "new_comments": page.new_comments,
            "invites_value": invites_value,
            "invites_error": invites_error,
            "invites_available_max": INVITES_AVAILABLE_MAX,
            "grant_labels": GRANT_LABELS,
            "mod_note_summaries": mod_note_summaries,
            "banned_user_ids": await ban_service.markers(viewer, {profile_user.id}),
            "report_reasons": report_reasons,
            "submitted_report": None,
            "listing_reports": await report_service.listing_reports(viewer, posts),
            "bookmarks": bookmarks,
            "votes": votes,
            "ignored": await ignore_service.ignored(viewer, posts),
            "submitted_tags_edit": None,
            "submitted_grant_edit": None,
            "title_max_length": TITLE_MAX_LENGTH,
            "tag_max_length": TAG_MAX_LENGTH,
            "tags_max_count": TAGS_MAX_COUNT,
        },
        status_code=status_code,
    )


async def _admin_tools(
    request: Request,
    grant_service: GrantService,
    target: User,
    *,
    invites_value: str | None = None,
    invites_error: str | None = None,
    invites_saved: bool = False,
    grants_saved: bool = False,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "users/_admin_tools.html",
        {
            "profile_user": target,
            "profile_grants": await grant_service.site_grants(target),
            "invites_value": invites_value,
            "invites_error": invites_error,
            "invites_saved": invites_saved,
            "invites_available_max": INVITES_AVAILABLE_MAX,
            "grant_labels": GRANT_LABELS,
            "grants_saved": grants_saved,
        },
        status_code=status_code,
    )


async def _invites_invalid_page(
    request: Request,
    post_service: PostService,
    invite_service: InviteService,
    mod_note_service: ModNoteService,
    ban_service: BanService,
    grant_service: GrantService,
    report_service: ReportService,
    bookmark_service: BookmarkService,
    vote_service: VoteService,
    ignore_service: IgnoreService,
    comment_service: CommentService,
    settings: Settings,
    username: str,
    submitted: str,
) -> HTMLResponse:
    """Show the invites form again with an error and the `submitted` value."""
    if is_htmx(request):
        return await _admin_tools(
            request,
            grant_service,
            await invite_service.invite_target(username),
            invites_value=submitted.strip(),
            invites_error=INVITES_INVALID,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    profile_user, page = await post_service.user_page(
        username, None, None, None, request.state.viewer
    )
    return await _user_page(
        request,
        mod_note_service,
        ban_service,
        grant_service,
        report_service,
        bookmark_service,
        vote_service,
        ignore_service,
        comment_service,
        settings,
        profile_user,
        None,
        page,
        # the caller checked the viewer is an admin
        invite_count=await invite_service.invitee_count(request.state.viewer, profile_user),
        invites_value=submitted.strip(),
        invites_error=INVITES_INVALID,
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


@router.get("/user/{username}")
async def user_page(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    invite_service: InviteServiceDep,
    mod_note_service: ModNoteServiceDep,
    ban_service: BanServiceDep,
    grant_service: GrantServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    comment_service: CommentServiceDep,
    settings: AppSettings,
    username: str,
    type: str | None = None,
    after: str | None = None,
    before: str | None = None,
) -> Response:
    # always a 404 when logged out so it can't confirm that a username exists
    if viewer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    kind = None
    if type is not None:
        if type not in ItemKind:
            raise HTTPException(status.HTTP_404_NOT_FOUND)
        kind = ItemKind(type)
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
    profile_user, page = await post_service.user_page(
        username, kind, after_cursor, before_cursor, viewer
    )
    if profile_user.username != username:
        return RedirectResponse(
            f"/user/{profile_user.username}", status_code=status.HTTP_301_MOVED_PERMANENTLY
        )
    invite_count = (
        await invite_service.invitee_count(viewer, profile_user) if viewer.is_admin else None
    )
    return await _user_page(
        request,
        mod_note_service,
        ban_service,
        grant_service,
        report_service,
        bookmark_service,
        vote_service,
        ignore_service,
        comment_service,
        settings,
        profile_user,
        kind,
        page,
        invite_count=invite_count,
    )


@router.get("/user/{username}/invite-tree")
async def invite_tree(
    request: Request,
    viewer: CurrentViewer,
    invite_service: InviteServiceDep,
    mod_note_service: ModNoteServiceDep,
    username: str,
) -> Response:
    # always a 404 when logged out so it can't confirm that a username exists
    if viewer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    tree = await invite_service.invite_tree(viewer, username)
    if tree.user.username != username:
        return RedirectResponse(
            f"/user/{tree.user.username}/invite-tree",
            status_code=status.HTTP_301_MOVED_PERMANENTLY,
        )
    user_ids = {invitee.id for invitee, _ in tree.invitees}
    if tree.inviter is not None:
        user_ids.add(tree.inviter.id)
    return templates.TemplateResponse(
        request,
        "users/invite_tree.html",
        {"tree": tree, "mod_note_summaries": await mod_note_service.summaries(viewer, user_ids)},
    )


@router.post("/user/{username}/invites")
async def set_invites_available(
    request: Request,
    viewer: CurrentViewer,
    invite_service: InviteServiceDep,
    post_service: PostServiceDep,
    mod_note_service: ModNoteServiceDep,
    ban_service: BanServiceDep,
    grant_service: GrantServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    comment_service: CommentServiceDep,
    settings: AppSettings,
    username: str,
    invites_available: FormStr = "",
) -> Response:
    # always a 404 when logged out so it can't confirm that a username exists
    if viewer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    # before parsing, so a non-admin gets 403 whatever they submit
    if not viewer.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN)
    try:
        # int() strips whitespace. it also raises ValueError past 4300 digits
        value = int(invites_available)
    except ValueError:
        return await _invites_invalid_page(
            request,
            post_service,
            invite_service,
            mod_note_service,
            ban_service,
            grant_service,
            report_service,
            bookmark_service,
            vote_service,
            ignore_service,
            comment_service,
            settings,
            username,
            invites_available,
        )
    if not 0 <= value <= INVITES_AVAILABLE_MAX:
        return await _invites_invalid_page(
            request,
            post_service,
            invite_service,
            mod_note_service,
            ban_service,
            grant_service,
            report_service,
            bookmark_service,
            vote_service,
            ignore_service,
            comment_service,
            settings,
            username,
            invites_available,
        )
    target = await invite_service.set_invites_available(
        actor=viewer, username=username, value=value, origin=request_origin(request)
    )
    if is_htmx(request):
        return await _admin_tools(request, grant_service, target, invites_saved=True)
    return RedirectResponse(f"/user/{target.username}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/user/{username}/grants")
async def set_grants(
    request: Request,
    viewer: CurrentViewer,
    grant_service: GrantServiceDep,
    username: str,
    # None if no box is ticked because browsers don't send unticked ones
    grants: Annotated[list[str] | None, Form()] = None,
) -> Response:
    # always a 404 when logged out so it can't confirm that a username exists
    if viewer is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    # before parsing, so a non-admin gets 403 whatever they submit
    if not viewer.is_admin:
        raise HTTPException(status.HTTP_403_FORBIDDEN)
    try:
        parsed = {Grant(value) for value in grants or []}
    except ValueError:
        # the form offers only valid values
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT) from None
    target = await grant_service.set_grants(
        actor=viewer, username=username, grants=parsed, origin=request_origin(request)
    )
    if is_htmx(request):
        return await _admin_tools(request, grant_service, target, grants_saved=True)
    return RedirectResponse(f"/user/{target.username}", status_code=status.HTTP_303_SEE_OTHER)
