from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.deps import CurrentViewer, ModNoteServiceDep, current_viewer
from endless_moe.models.mod_note import ModNoteType
from endless_moe.models.user import User
from endless_moe.routers import (
    FormStr,
    OriginKind,
    Router,
    is_htmx,
    page_origin,
    request_origin,
    see_other,
)
from endless_moe.services.mod_notes import ModNoteInvalid, ModNoteView
from endless_moe.templating import templates

router = Router(tags=["mod_notes"], include_in_schema=False, dependencies=[Depends(current_viewer)])


def _mod_notes_page(
    request: Request,
    subject: User,
    views: list[ModNoteView],
    *,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    back: str | None = None,
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "mod/mod_notes.html",
        {
            "subject": subject,
            "views": views,
            "values": values or {},
            "errors": errors or {},
            "back": back,
        },
        status_code=status_code,
    )


@router.get("/mod/notes/{username}")
async def mod_notes(
    request: Request, viewer: CurrentViewer, mod_note_service: ModNoteServiceDep, username: str
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    subject, views = await mod_note_service.history(viewer, username)
    if subject.username != username:
        return RedirectResponse(
            f"/mod/notes/{subject.username}", status_code=status.HTTP_301_MOVED_PERMANENTLY
        )
    return _mod_notes_page(request, subject, views)


@router.post("/mod/notes/{username}")
async def add_mod_note(
    request: Request,
    viewer: CurrentViewer,
    mod_note_service: ModNoteServiceDep,
    username: str,
    type: FormStr = "general",
    text: FormStr = "",
    # the slugs of the post or comment the form was on
    post: FormStr = "",
    comment: FormStr = "",
    # see page_origin; else back to the item, or to the notes page
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        note_type = ModNoteType(type)
    except ValueError:
        # the form offers only valid values
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT) from None
    # slugs are lowercase; the re-rendered form's group name and ids use them
    post_slug = post.lower() or None
    comment_slug = comment.lower() or None
    try:
        note = await mod_note_service.add(
            actor=viewer,
            username=username,
            note_type=note_type,
            text=text,
            post_slug=post_slug,
            comment_slug=comment_slug,
            origin=request_origin(request),
        )
    except ModNoteInvalid as error:
        if is_htmx(request):
            return templates.TemplateResponse(
                request,
                "mod/_mod_note_control.html",
                {
                    "username": error.subject.username,
                    "values": error.values,
                    "errors": error.errors,
                    "post_slug": post_slug,
                    "comment_slug": comment_slug,
                },
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        subject, views = await mod_note_service.history(viewer, username)
        return _mod_notes_page(
            request,
            subject,
            views,
            values=error.values,
            errors=error.errors,
            # a resubmit's Referer is this route's URL, so the form carries the origin
            back=page.url if (page := page_origin(request, back)) is not None else None,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    if is_htmx(request):
        if note.comment is not None:
            badge_id = f"mod-note-badge-comment-{note.comment.slug}"
        elif note.post is not None:
            badge_id = f"mod-note-badge-post-{note.post.slug}"
        else:
            badge_id = "mod-note-badge-user"
        summary = await mod_note_service.summary(viewer, note.user_id)
        return templates.TemplateResponse(
            request,
            "mod/_mod_note_added.html",
            {
                "username": note.subject.username,
                "user_id": note.user_id,
                "badge_id": badge_id,
                "post_slug": post_slug,
                "comment_slug": comment_slug,
                "mod_note_summaries": {note.user_id: summary} if summary is not None else {},
            },
        )
    page = page_origin(request, back)
    # from the post page, the item's branch below, which adds the comment's fragment
    if page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    if note.post is None:
        return see_other(request, f"/mod/notes/{note.subject.username}")
    if note.comment is not None:
        return see_other(request, f"{note.post.url_path}#comment-{note.comment.slug}")
    return see_other(request, note.post.url_path)


@router.post("/mod/notes/{username}/{note_slug}/delete")
async def delete_mod_note(
    request: Request,
    viewer: CurrentViewer,
    mod_note_service: ModNoteServiceDep,
    username: str,
    note_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    subject = await mod_note_service.delete(
        actor=viewer, username=username, slug=note_slug, origin=request_origin(request)
    )
    return see_other(request, f"/mod/notes/{subject.username}")
