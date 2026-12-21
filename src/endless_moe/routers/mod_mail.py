from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.deps import CurrentViewer, ModmailServiceDep, PreviewServiceDep, current_viewer
from endless_moe.models.conversation import (
    PUBLIC_TEAM_KINDS,
    SUBJECT_MAX_LENGTH,
    TeamKind,
    TeamState,
)
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.viewer import Viewer
from endless_moe.routers import FormStr, Router, is_htmx, request_origin, see_other
from endless_moe.services.modmail import (
    ModmailService,
    TeamConversationInvalid,
    TeamMessageInvalid,
)
from endless_moe.templating import templates

router = Router(tags=["mod_mail"], include_in_schema=False, dependencies=[Depends(current_viewer)])


def _to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


def _compose_page(
    request: Request,
    username: str,
    *,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    preview_html: str = "",
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    """Render the team's compose page to `username`; htmx requests get the form alone."""
    return templates.TemplateResponse(
        request,
        "mod/_mail_compose_form.html" if is_htmx(request) else "mod/mail_compose.html",
        {
            "username": username,
            "values": values or {},
            "errors": errors or {},
            "preview_html": preview_html,
            "subject_max_length": SUBJECT_MAX_LENGTH,
            "text_max_length": TEXT_MAX_LENGTH,
        },
        status_code=status_code,
    )


async def _conversation_page(
    request: Request,
    modmail: ModmailService,
    viewer: Viewer,
    slug: str,
    *,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    preview_html: str = "",
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    view = await modmail.conversation(viewer, slug)
    # current_viewer counted before this view marked the conversation read
    request.state.unread_modmail = await modmail.unread_count(viewer)
    return templates.TemplateResponse(
        request,
        "mod/mail_conversation.html",
        {
            "view": view,
            "values": values or {},
            "errors": errors or {},
            "preview_html": preview_html,
            "text_max_length": TEXT_MAX_LENGTH,
        },
        status_code=status_code,
    )


@router.get("/mod/mail")
async def inbox(
    request: Request,
    viewer: CurrentViewer,
    modmail: ModmailServiceDep,
    state: str = TeamState.NEW,
    after: str | None = None,
    before: str | None = None,
) -> Response:
    if viewer is None:
        return _to_login()
    try:
        team_state = TeamState(state)
    except ValueError:
        raise HTTPException(status.HTTP_404_NOT_FOUND) from None
    # the site never writes both cursors in one link
    if after is not None and before is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    page = await modmail.inbox(viewer, team_state, after, before)
    return templates.TemplateResponse(
        request,
        "mod/mail.html",
        {
            "state": team_state,
            "rows": page.rows,
            "next_after": page.next_after,
            "prev_before": page.prev_before,
        },
    )


# before the /mod/mail/{slug} routes, so a username such as "reply" reaches these
@router.get("/mod/mail/to/{username}")
async def compose(
    request: Request, viewer: CurrentViewer, modmail: ModmailServiceDep, username: str
) -> Response:
    if viewer is None:
        return _to_login()
    recipient = await modmail.compose_target(viewer, username)
    # compose_target never returns a deleted account, whose username is NULL
    return _compose_page(request, recipient.username or username)


@router.post("/mod/mail/to/{username}")
async def start(
    request: Request,
    viewer: CurrentViewer,
    modmail: ModmailServiceDep,
    preview_service: PreviewServiceDep,
    username: str,
    subject: FormStr = "",
    text: FormStr = "",
    kind: FormStr = TeamKind.TEAM,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # the form offers only the kinds the user sees
    if kind not in PUBLIC_TEAM_KINDS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT)
    team_kind = TeamKind(kind)
    try:
        conversation = await modmail.start(
            actor=viewer,
            username=username,
            subject=subject,
            text=text,
            kind=team_kind,
            origin=request_origin(request),
        )
    except TeamConversationInvalid as error:
        return _compose_page(
            request,
            # as in compose
            error.recipient.username or username,
            values=error.values,
            errors=error.errors,
            preview_html=await preview_service.form_preview(error.values["text"]),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return see_other(request, f"/mod/mail/{conversation.slug}")


@router.get("/mod/mail/{slug}")
async def conversation_page(
    request: Request, viewer: CurrentViewer, modmail: ModmailServiceDep, slug: str
) -> Response:
    if viewer is None:
        return _to_login()
    return await _conversation_page(request, modmail, viewer, slug)


@router.post("/mod/mail/{slug}/reply")
async def reply(
    request: Request,
    viewer: CurrentViewer,
    modmail: ModmailServiceDep,
    preview_service: PreviewServiceDep,
    slug: str,
    text: FormStr = "",
    kind: FormStr = TeamKind.TEAM,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        team_kind = TeamKind(kind)
    except ValueError:
        # the form offers only valid values
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT) from None
    try:
        message = await modmail.reply(
            actor=viewer, slug=slug, text=text, kind=team_kind, origin=request_origin(request)
        )
    except TeamMessageInvalid as error:
        preview_html = await preview_service.form_preview(error.values["text"])
        if is_htmx(request):
            return templates.TemplateResponse(
                request,
                "mod/_mail_reply_form.html",
                {
                    # slugs are lowercase; TeamMessageInvalid is raised after the lookup by slug
                    "slug": slug.lower(),
                    "values": error.values,
                    "errors": error.errors,
                    "preview_html": preview_html,
                    "text_max_length": TEXT_MAX_LENGTH,
                },
                status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            )
        return await _conversation_page(
            request,
            modmail,
            viewer,
            slug,
            values=error.values,
            errors=error.errors,
            preview_html=preview_html,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    url = f"/mod/mail/{slug.lower()}"
    # htmx: a redirect to the current URL plus a fragment only scrolls, without reloading
    if is_htmx(request):
        return see_other(request, url)
    return RedirectResponse(f"{url}#message-{message.slug}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/mod/mail/{slug}/archive")
async def archive(
    request: Request, viewer: CurrentViewer, modmail: ModmailServiceDep, slug: str
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    conversation = await modmail.set_archived(actor=viewer, slug=slug, archived=True)
    return see_other(request, f"/mod/mail/{conversation.slug}")


@router.post("/mod/mail/{slug}/unarchive")
async def unarchive(
    request: Request, viewer: CurrentViewer, modmail: ModmailServiceDep, slug: str
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    conversation = await modmail.set_archived(actor=viewer, slug=slug, archived=False)
    return see_other(request, f"/mod/mail/{conversation.slug}")
