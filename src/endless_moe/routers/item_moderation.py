from typing import Annotated

from fastapi import Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, Response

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
    ReportServiceDep,
    VoteServiceDep,
    current_viewer,
)
from endless_moe.models.post import (
    DistinguishedAs,
)
from endless_moe.routers import (
    COMMENT_ENTRY_KINDS,
    LISTING_KINDS,
    FormStr,
    OriginKind,
    Router,
    is_htmx,
    page_origin,
    request_origin,
    see_other,
)
from endless_moe.routers._items import (
    article_swap,
    comments_context,
    listing_item_response,
    post_article_context,
    render_post,
)
from endless_moe.services.comment_tree import CommentNode, TreeToken
from endless_moe.services.posts import (
    PostEditInvalid,
)
from endless_moe.templating import templates

router = Router(tags=["posts"], include_in_schema=False, dependencies=[Depends(current_viewer)])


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
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    post_slug: str,
    # None if the form had no such field. the value is left unchanged
    title: Annotated[str | None, Form()] = None,
    tags: Annotated[str | None, Form()] = None,
    reason: FormStr = "",
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        # the group in the URL isn't checked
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
            return templates.TemplateResponse(
                request,
                "posts/_post_grant_form.html",
                {
                    **post_article_context(refused, settings),
                    "action": f"/~{refused.group.path}/{refused.slug}/mod-edit",
                    "values": error.values,
                    "errors": error.errors,
                    # the form's element ids end in this. listings have a form per post, so it
                    # includes the slug
                    "key": f"post-{refused.slug}"
                    if page is not None and page.kind in LISTING_KINDS
                    else "post",
                },
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return await render_post(
            request,
            comment_service,
            mod_log_service,
            mod_note_service,
            report_service,
            bookmark_service,
            vote_service,
            ignore_service,
            settings,
            refused,
            submitted_grant_edit={
                "values": error.values,
                "errors": error.errors,
                # the form carries the origin because a resubmit's Referer would be this route
                "back": page.url if (page := page_origin(request, back)) is not None else None,
            },
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    page = page_origin(request, back)
    if page is not None and page.kind in LISTING_KINDS and is_htmx(request):
        return await listing_item_response(
            request,
            post,
            mod_note_service=mod_note_service,
            report_service=report_service,
            bookmark_service=bookmark_service,
            vote_service=vote_service,
            ignore_service=ignore_service,
        )
    # the post page is handled below
    if page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    # a changed title also changes the page's URL, heading and <title>, so a form with a title
    # field reloads the page
    if is_htmx(request) and title is None:
        return await article_swap(
            request,
            mod_log_service,
            mod_note_service,
            bookmark_service,
            vote_service,
            ignore_service,
            settings,
            post,
        )
    return see_other(request, post.url_path)


# the state each action changes and its new value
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
    """Get the new `distinguished_as`. `as_` isn't checked when undoing it."""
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
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    group_path: str,
    post_slug: str,
    action: str,
    reason: FormStr = "",
    # path of the new group, only used by `move`
    group: FormStr = "",
    # only used by `distinguish`
    as_: Annotated[str, Form(alias="as")] = DistinguishedAs.MODERATOR,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    if action not in _MOD_ACTIONS:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    state, value = _MOD_ACTIONS[action]
    origin = request_origin(request)
    try:
        # the group in the URL isn't checked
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
        # the reason is invalid
        if is_htmx(request):
            return templates.TemplateResponse(
                request,
                "posts/_post_mod_form.html",
                {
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
    page = page_origin(request)
    if page is not None and page.kind in LISTING_KINDS and is_htmx(request):
        return await listing_item_response(
            request,
            post,
            mod_note_service=mod_note_service,
            report_service=report_service,
            bookmark_service=bookmark_service,
            vote_service=vote_service,
            ignore_service=ignore_service,
        )
    # the post page is handled below
    if page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    # distinguishing changes only the article and the post log
    if is_htmx(request) and state == "distinguished":
        return await article_swap(
            request,
            mod_log_service,
            mod_note_service,
            bookmark_service,
            vote_service,
            ignore_service,
            settings,
            post,
        )
    # htmx reloads the page because the other actions change more than the article, such as the
    # URL, the <title> or the Reply controls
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
    vote_service: VoteServiceDep,
    settings: AppSettings,
    post_slug: str,
    comment_slug: str,
    action: str,
    reason: FormStr = "",
    # only used by `distinguish`
    as_: Annotated[str, Form(alias="as")] = DistinguishedAs.MODERATOR,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    if action not in _MOD_ACTIONS or action == "move":
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    state, value = _MOD_ACTIONS[action]
    # the group in the URL isn't checked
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
        # the reason is invalid
        if is_htmx(request):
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
    page = page_origin(request)
    on_entry_page = page is not None and page.kind in COMMENT_ENTRY_KINDS
    # other pages, such as the report queue, have no comment for htmx to swap
    if (
        page is not None
        and page.kind != OriginKind.POST
        and not (on_entry_page and is_htmx(request))
    ):
        return see_other(request, page.url)
    if is_htmx(request):
        # only the comment without its replies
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
            "votes": await vote_service.state(viewer, comments=[comment]),
        }
        # comment entry pages have no post log to update
        if state != "distinguished" or on_entry_page:
            return templates.TemplateResponse(
                request, "comments/_comment_edited.html", context, headers=headers
            )
        # distinguishing added a post log entry, so the post log is swapped too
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
