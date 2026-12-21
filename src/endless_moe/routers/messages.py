from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.data.rate_limits import RateLimited
from endless_moe.deps import (
    ConversationServiceDep,
    CurrentViewer,
    PreviewServiceDep,
    current_viewer,
)
from endless_moe.models.conversation import SUBJECT_MAX_LENGTH
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.viewer import Viewer
from endless_moe.routers import (
    FormStr,
    Router,
    is_htmx,
    rate_limited,
    request_origin,
    see_other,
    too_many_attempts,
)
from endless_moe.services.conversations import (
    AppealExists,
    AppealTarget,
    ConversationInvalid,
    ConversationService,
    MessageInvalid,
)
from endless_moe.templating import templates

router = Router(tags=["messages"], include_in_schema=False, dependencies=[Depends(current_viewer)])


def _to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


def _compose_page(
    request: Request,
    username: str | None,
    *,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    form_error: str | None = None,
    preview_html: str = "",
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    """
    Render the compose page to `username`, or to the moderation team for `None`. htmx requests
    get the form alone, to swap in place.
    """
    if username is None:
        action = "/messages/mods"
        template = "messages/compose_team.html"
    else:
        action = f"/messages/to/{username}"
        template = "messages/compose.html"
    return templates.TemplateResponse(
        request,
        "messages/_compose_form.html" if is_htmx(request) else template,
        {
            "action": action,
            "username": username,
            "values": values or {},
            "errors": errors or {},
            "form_error": form_error,
            "preview_html": preview_html,
            "subject_max_length": SUBJECT_MAX_LENGTH,
            "text_max_length": TEXT_MAX_LENGTH,
        },
        status_code=status_code,
    )


def _appeal_page(
    request: Request,
    target: AppealTarget,
    *,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    form_error: str | None = None,
    existing_slug: str | None = None,
    preview_html: str = "",
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    """
    Render the appeal page for `target`. htmx requests get the form alone, as on compose.
    `existing_slug` names the item's appeal conversation the text wasn't sent to.
    """
    action = f"/messages/appeal/{target.post.slug}"
    if target.comment is not None:
        action = f"{action}/{target.comment.slug}"
    return templates.TemplateResponse(
        request,
        "messages/_compose_form.html" if is_htmx(request) else "messages/appeal.html",
        {
            "action": action,
            "target": target,
            "fixed_subject": target.subject,
            "values": values or {},
            "errors": errors or {},
            "form_error": form_error,
            "existing_slug": existing_slug,
            "preview_html": preview_html,
            "text_max_length": TEXT_MAX_LENGTH,
        },
        status_code=status_code,
    )


async def _conversation_page(
    request: Request,
    conversations: ConversationService,
    viewer: Viewer,
    slug: str,
    *,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    preview_html: str = "",
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    view = await conversations.conversation(viewer, slug)
    # current_viewer counted before this view marked the conversation read
    request.state.unread_messages = await conversations.unread_count(viewer)
    return templates.TemplateResponse(
        request,
        "messages/conversation.html",
        {
            "view": view,
            "values": values or {},
            "errors": errors or {},
            "preview_html": preview_html,
            "text_max_length": TEXT_MAX_LENGTH,
        },
        status_code=status_code,
    )


@router.get("/messages")
async def message_list(
    request: Request,
    viewer: CurrentViewer,
    conversations: ConversationServiceDep,
    after: str | None = None,
    before: str | None = None,
) -> Response:
    if viewer is None:
        return _to_login()
    # the site never writes both cursors in one link
    if after is not None and before is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    page = await conversations.inbox(viewer, after, before)
    return templates.TemplateResponse(
        request,
        "messages/list.html",
        {"rows": page.rows, "next_after": page.next_after, "prev_before": page.prev_before},
    )


@router.get("/messages/mods")
async def compose_team(request: Request, viewer: CurrentViewer) -> Response:
    if viewer is None:
        return _to_login()
    return _compose_page(request, None)


@router.post("/messages/mods")
async def start_team(
    request: Request,
    viewer: CurrentViewer,
    conversations: ConversationServiceDep,
    preview_service: PreviewServiceDep,
    subject: FormStr = "",
    text: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        conversation = await conversations.start_with_team(
            actor=viewer, subject=subject, text=text, origin=request_origin(request)
        )
    except ConversationInvalid as error:
        return _compose_page(
            request,
            None,
            values=error.values,
            errors=error.errors,
            preview_html=await preview_service.form_preview(error.values["text"]),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except RateLimited as error:
        page = _compose_page(
            request,
            None,
            values={"subject": subject, "text": text},
            form_error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    return see_other(request, f"/messages/{conversation.slug}")


@router.get("/messages/appeal/{post_slug}")
@router.get("/messages/appeal/{post_slug}/{comment_slug}")
async def compose_appeal(
    request: Request,
    viewer: CurrentViewer,
    conversations: ConversationServiceDep,
    post_slug: str,
    comment_slug: str | None = None,
) -> Response:
    if viewer is None:
        return _to_login()
    target = await conversations.appeal_target(viewer, post_slug, comment_slug)
    if target.existing_slug is not None:
        return RedirectResponse(
            f"/messages/{target.existing_slug}", status_code=status.HTTP_303_SEE_OTHER
        )
    return _appeal_page(request, target)


@router.post("/messages/appeal/{post_slug}")
@router.post("/messages/appeal/{post_slug}/{comment_slug}")
async def start_appeal(
    request: Request,
    viewer: CurrentViewer,
    conversations: ConversationServiceDep,
    preview_service: PreviewServiceDep,
    post_slug: str,
    comment_slug: str | None = None,
    text: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        slug = await conversations.appeal(
            actor=viewer,
            post_slug=post_slug,
            comment_slug=comment_slug,
            text=text,
            origin=request_origin(request),
        )
    except ConversationInvalid as error:
        # the page names the item; appeal raises ConversationInvalid only after finding it
        return _appeal_page(
            request,
            await conversations.appeal_target(viewer, post_slug, comment_slug),
            values=error.values,
            errors=error.errors,
            preview_html=await preview_service.form_preview(error.values["text"]),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except AppealExists as error:
        # a second form (another tab) sent after the first created the conversation
        return _appeal_page(
            request,
            await conversations.appeal_target(viewer, post_slug, comment_slug),
            values={"text": text},
            existing_slug=error.slug,
            preview_html=await preview_service.form_preview(text),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except RateLimited as error:
        page = _appeal_page(
            request,
            await conversations.appeal_target(viewer, post_slug, comment_slug),
            values={"text": text},
            form_error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    return see_other(request, f"/messages/{slug}")


@router.get("/messages/to/{username}")
async def compose(
    request: Request, viewer: CurrentViewer, conversations: ConversationServiceDep, username: str
) -> Response:
    if viewer is None:
        return _to_login()
    recipient = await conversations.compose_target(viewer, username)
    # compose_target never returns a deleted account, whose username is NULL
    return _compose_page(request, recipient.username or username)


@router.post("/messages/to/{username}")
async def start(
    request: Request,
    viewer: CurrentViewer,
    conversations: ConversationServiceDep,
    preview_service: PreviewServiceDep,
    username: str,
    subject: FormStr = "",
    text: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        conversation = await conversations.start(
            actor=viewer,
            username=username,
            subject=subject,
            text=text,
            origin=request_origin(request),
        )
    except ConversationInvalid as error:
        # start always names the recipient
        assert error.recipient is not None
        return _compose_page(
            request,
            # as in compose
            error.recipient.username or username,
            values=error.values,
            errors=error.errors,
            preview_html=await preview_service.form_preview(error.values["text"]),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except RateLimited as error:
        page = _compose_page(
            request,
            username,
            values={"subject": subject, "text": text},
            form_error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    return see_other(request, f"/messages/{conversation.slug}")


@router.get("/messages/{slug}")
async def conversation_page(
    request: Request, viewer: CurrentViewer, conversations: ConversationServiceDep, slug: str
) -> Response:
    if viewer is None:
        return _to_login()
    return await _conversation_page(request, conversations, viewer, slug)


@router.post("/messages/{slug}/reply")
async def reply(
    request: Request,
    viewer: CurrentViewer,
    conversations: ConversationServiceDep,
    preview_service: PreviewServiceDep,
    slug: str,
    text: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        message = await conversations.reply(actor=viewer, slug=slug, text=text)
    except MessageInvalid as error:
        preview_html = await preview_service.form_preview(error.values["text"])
        if is_htmx(request):
            return templates.TemplateResponse(
                request,
                "messages/_reply_form.html",
                {
                    # slugs are lowercase; MessageInvalid is raised after the lookup by slug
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
            conversations,
            viewer,
            slug,
            values=error.values,
            errors=error.errors,
            preview_html=preview_html,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    url = f"/messages/{slug.lower()}"
    # htmx: a redirect to the current URL plus a fragment only scrolls, without reloading
    if is_htmx(request):
        return see_other(request, url)
    return RedirectResponse(f"{url}#message-{message.slug}", status_code=status.HTTP_303_SEE_OTHER)


@router.post("/messages/{slug}/{message_slug}/delete")
async def delete_message(
    request: Request,
    viewer: CurrentViewer,
    conversations: ConversationServiceDep,
    slug: str,
    message_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    await conversations.delete_message(actor=viewer, slug=slug, message_slug=message_slug)
    return see_other(request, f"/messages/{slug.lower()}")
