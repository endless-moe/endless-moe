from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import (
    CurrentViewer,
    ModmailServiceDep,
    PreviewServiceDep,
    ReportServiceDep,
    current_viewer,
)
from endless_moe.models.conversation import PUBLIC_TEAM_KINDS, TeamKind
from endless_moe.models.post import TEXT_MAX_LENGTH
from endless_moe.models.report import (
    REASON_DESCRIPTION_MAX_LENGTH,
    REASON_LABEL_MAX_LENGTH,
    Report,
)
from endless_moe.models.viewer import Viewer
from endless_moe.routers import FormStr, OriginKind, Router, page_origin, request_origin, see_other
from endless_moe.services.modmail import TeamMessageInvalid
from endless_moe.services.reports import ReasonInvalid, ReportService
from endless_moe.templating import templates

router = Router(
    tags=["mod_reports"], include_in_schema=False, dependencies=[Depends(current_viewer)]
)


@router.get("/mod/reports")
async def report_queue(
    request: Request,
    viewer: CurrentViewer,
    report_service: ReportServiceDep,
    after: str | None = None,
    before: str | None = None,
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    # the site never writes both cursors in one link
    if after is not None and before is not None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    page = await report_service.queue(viewer, after, before)
    return templates.TemplateResponse(
        request,
        "mod/reports.html",
        {
            "entries": page.entries,
            "next_after": page.next_after,
            "prev_before": page.prev_before,
        },
    )


@router.post("/mod/reports/item/{post_slug}/approve")
async def approve_post_reports(
    request: Request,
    viewer: CurrentViewer,
    report_service: ReportServiceDep,
    post_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    post, _ = await report_service.approve(
        actor=viewer, post_slug=post_slug, comment_slug=None, origin=request_origin(request)
    )
    # see page_origin; else back to the post
    page = page_origin(request)
    if page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    return see_other(request, post.url_path)


@router.post("/mod/reports/item/{post_slug}/{comment_slug}/approve")
async def approve_comment_reports(
    request: Request,
    viewer: CurrentViewer,
    report_service: ReportServiceDep,
    post_slug: str,
    comment_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    post, comment = await report_service.approve(
        actor=viewer, post_slug=post_slug, comment_slug=comment_slug, origin=request_origin(request)
    )
    # see page_origin; else back to the comment
    page = page_origin(request)
    if page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    return see_other(
        request, f"{post.url_path}#comment-{comment.slug}" if comment is not None else post.url_path
    )


def _reply_page(
    request: Request,
    report: Report,
    *,
    values: dict[str, str] | None = None,
    errors: dict[str, str] | None = None,
    preview_html: str = "",
    status_code: int = status.HTTP_200_OK,
) -> Response:
    return templates.TemplateResponse(
        request,
        "mod/report_reply.html",
        {
            "report": report,
            "values": values or {},
            "errors": errors or {},
            "preview_html": preview_html,
            "text_max_length": TEXT_MAX_LENGTH,
        },
        status_code=status_code,
    )


@router.get("/mod/reports/reply/{report_slug}")
async def report_reply(
    request: Request, viewer: CurrentViewer, modmail: ModmailServiceDep, report_slug: str
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    return _reply_page(request, await modmail.report_reply_target(viewer, report_slug))


@router.post("/mod/reports/reply/{report_slug}")
async def send_report_reply(
    request: Request,
    viewer: CurrentViewer,
    modmail: ModmailServiceDep,
    preview_service: PreviewServiceDep,
    report_slug: str,
    text: FormStr = "",
    kind: FormStr = TeamKind.TEAM,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # the form offers only the kinds the user sees
    if kind not in PUBLIC_TEAM_KINDS:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT)
    try:
        conversation = await modmail.reply_to_report(
            actor=viewer,
            report_slug=report_slug,
            text=text,
            kind=TeamKind(kind),
            origin=request_origin(request),
        )
    except TeamMessageInvalid as error:
        return _reply_page(
            request,
            await modmail.report_reply_target(viewer, report_slug),
            values=error.values,
            errors=error.errors,
            preview_html=await preview_service.form_preview(error.values["text"]),
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    return see_other(request, f"/mod/mail/{conversation.slug}")


REASONS_PATH = "/mod/reports/reasons"


async def _reasons_page(
    request: Request,
    report_service: ReportService,
    viewer: Viewer,
    *,
    # the slug of the reason whose edit form was refused; None for the add form
    refused_slug: str | None = None,
    error: ReasonInvalid | None = None,
) -> Response:
    return templates.TemplateResponse(
        request,
        "mod/report_reasons.html",
        {
            "reasons": await report_service.reasons(viewer),
            "refused_slug": refused_slug,
            "values": error.values if error is not None else {},
            "errors": error.errors if error is not None else {},
            "label_max_length": REASON_LABEL_MAX_LENGTH,
            "description_max_length": REASON_DESCRIPTION_MAX_LENGTH,
        },
        status_code=status.HTTP_200_OK if error is None else status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


@router.get(REASONS_PATH)
async def report_reasons(
    request: Request, viewer: CurrentViewer, report_service: ReportServiceDep
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    return await _reasons_page(request, report_service, viewer)


@router.post(REASONS_PATH)
async def add_reason(
    request: Request,
    viewer: CurrentViewer,
    report_service: ReportServiceDep,
    label: FormStr = "",
    description: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        await report_service.add_reason(
            actor=viewer, label=label, description=description, origin=request_origin(request)
        )
    except ReasonInvalid as error:
        return await _reasons_page(request, report_service, viewer, error=error)
    return see_other(request, REASONS_PATH)


@router.post(REASONS_PATH + "/{slug}")
async def edit_reason(
    request: Request,
    viewer: CurrentViewer,
    report_service: ReportServiceDep,
    slug: str,
    label: FormStr = "",
    description: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        await report_service.edit_reason(
            actor=viewer,
            slug=slug,
            label=label,
            description=description,
            origin=request_origin(request),
        )
    except ReasonInvalid as error:
        # slugs are lowercase; ReasonInvalid is raised after the lookup by slug
        return await _reasons_page(
            request, report_service, viewer, refused_slug=slug.lower(), error=error
        )
    return see_other(request, REASONS_PATH)


@router.post(REASONS_PATH + "/{slug}/{change}")
async def change_reason(
    request: Request,
    viewer: CurrentViewer,
    report_service: ReportServiceDep,
    slug: str,
    change: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    if change not in ("retire", "restore", "up", "down"):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    origin = request_origin(request)
    if change in ("retire", "restore"):
        await report_service.set_reason_retired(
            actor=viewer, slug=slug, retired=change == "retire", origin=origin
        )
    else:
        await report_service.move_reason(actor=viewer, slug=slug, up=change == "up", origin=origin)
    return see_other(request, REASONS_PATH)
