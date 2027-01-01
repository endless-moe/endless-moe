import re
from typing import Annotated
from urllib.parse import unquote, urlsplit

from fastapi import Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, RedirectResponse, Response

from endless_moe.config import Settings
from endless_moe.data.rate_limits import RateLimited
from endless_moe.deps import (
    AppSettings,
    BookmarkServiceDep,
    CommentServiceDep,
    CurrentViewer,
    IgnoreServiceDep,
    ModLogServiceDep,
    ModNoteServiceDep,
    PostServiceDep,
    PreviewServiceDep,
    ReportServiceDep,
    VoteServiceDep,
    current_viewer,
)
from endless_moe.models.post import (
    LINK_MAX_LENGTH,
    TEXT_MAX_LENGTH,
    TITLE_MAX_LENGTH,
)
from endless_moe.models.tags import TAG_MAX_LENGTH, TAGS_MAX_COUNT
from endless_moe.routers import (
    LISTING_KINDS,
    FormStr,
    OriginKind,
    Router,
    is_htmx,
    page_origin,
    rate_limited,
    see_other,
    too_many_attempts,
)
from endless_moe.routers._items import (
    article_swap,
    listing_item_response,
    moved,
    post_article_context,
    render_post,
    source_response,
)
from endless_moe.services.bookmarks import BookmarkService
from endless_moe.services.comments import CommentService
from endless_moe.services.ignores import IgnoreService
from endless_moe.services.mod_log import ModLogService
from endless_moe.services.mod_notes import ModNoteService
from endless_moe.services.posts import (
    PostEditInvalid,
    PostService,
    SubmissionInvalid,
)
from endless_moe.services.reports import ReportService
from endless_moe.services.votes import VoteService
from endless_moe.templating import templates

router = Router(tags=["posts"], include_in_schema=False, dependencies=[Depends(current_viewer)])


def _to_login() -> RedirectResponse:
    return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)


def _submit_page(
    request: Request,
    group_path: str,
    *,
    values: dict[str, str],
    errors: dict[str, str] | None = None,
    form_error: str | None = None,
    preview_html: str = "",
    status_code: int = status.HTTP_200_OK,
) -> HTMLResponse:
    return templates.TemplateResponse(
        request,
        "posts/_submit_form.html" if is_htmx(request) else "posts/submit.html",
        {
            "group_path": group_path,
            "values": values,
            "errors": errors or {},
            "form_error": form_error,
            "preview_html": preview_html,
            "title_max_length": TITLE_MAX_LENGTH,
            "link_max_length": LINK_MAX_LENGTH,
            "text_max_length": TEXT_MAX_LENGTH,
            "tag_max_length": TAG_MAX_LENGTH,
            "tags_max_count": TAGS_MAX_COUNT,
        },
        status_code=status_code,
    )


# a post page with or without its title. a last part starting with "_" is another page such as
# _source
_POST_PAGE_PATH = re.compile(r"/~[^/]+/(?P<slug>[^/]+)(/[^/_][^/]*)?")


async def _post_page(
    request: Request,
    post_service: PostService,
    comment_service: CommentService,
    mod_log_service: ModLogService,
    mod_note_service: ModNoteService,
    report_service: ReportService,
    bookmark_service: BookmarkService,
    vote_service: VoteService,
    ignore_service: IgnoreService,
    settings: Settings,
    slug: str,
    requested_path: str,
) -> Response:
    post = await post_service.post(slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    # the group and title in the URL can be outdated because only the slug is looked up
    if post.url_path != requested_path:
        # not a 301 because browsers cache those, and a post moved or retitled back to an earlier
        # URL would redirect in a loop
        return RedirectResponse(post.url_path, status_code=status.HTTP_302_FOUND)
    viewer = request.state.viewer
    last_visit = None
    if viewer is not None:
        # a referrer on this post's own page usually means one of its forms redirected back.
        # recording a visit then would clear the new-comment marks that the user is still reading.
        # only the slug is compared because the form may have changed the group or title in the
        # URL. a reload sends the original referrer again, so it records a visit
        referrer = urlsplit(request.headers.get("referer", ""))
        referring_page = _POST_PAGE_PATH.fullmatch(unquote(referrer.path))
        if (
            referrer.netloc == request.url.netloc
            and referring_page is not None
            and referring_page["slug"] == post.slug
        ):
            last_visit = await post_service.previous_visit(post, viewer)
        else:
            last_visit = await post_service.record_visit(post, viewer)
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
        post,
        last_visit=last_visit,
    )


# before the post page, which would take "submit" as a slug
@router.get("/~{group_path}/submit")
async def submit_form(
    request: Request, viewer: CurrentViewer, post_service: PostServiceDep, group_path: str
) -> Response:
    if viewer is None:
        return _to_login()
    group = await post_service.submit_group(viewer, group_path)
    if group.path != group_path:
        return moved(f"/~{group.path}/submit")
    return _submit_page(request, group.path, values={})


@router.post("/~{group_path}/submit")
async def submit(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    preview_service: PreviewServiceDep,
    group_path: str,
    title: FormStr = "",
    link: FormStr = "",
    text: FormStr = "",
    tags: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        post = await post_service.submit(
            actor=viewer, group_path=group_path, title=title, link=link, text=text, tags=tags
        )
    except SubmissionInvalid as error:
        preview_html = await preview_service.form_preview(error.values["text"])
        return _submit_page(
            request,
            # the group was found, and stored paths are lowercase
            group_path.lower(),
            values=error.values,
            errors=error.errors,
            preview_html=preview_html,
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    except RateLimited as error:
        page = _submit_page(
            request,
            # the limit is also checked after the group is found
            group_path.lower(),
            values={"title": title, "link": link, "text": text, "tags": tags},
            form_error=too_many_attempts(error),
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
        )
        return rate_limited(page, error)
    return see_other(request, post.url_path)


@router.get("/~{group_path}/{slug}")
async def post_page(
    request: Request,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    group_path: str,
    slug: str,
) -> Response:
    return await _post_page(
        request,
        post_service,
        comment_service,
        mod_log_service,
        mod_note_service,
        report_service,
        bookmark_service,
        vote_service,
        ignore_service,
        settings,
        slug,
        f"/~{group_path}/{slug}",
    )


# before the titled post page, which would take "_source" as a title. real title slugs never start
# with "_"
@router.get("/~{group_path}/{post_slug}/_source")
async def post_source(request: Request, post_service: PostServiceDep, post_slug: str) -> Response:
    # the group in the URL isn't checked
    post, text = await post_service.post_source(post_slug, request.state.viewer)
    return source_response(request, text, post.url_path)


# before the titled post page, which would take "_body" as a title. this doesn't record a visit
# because expanding a listing preview would clear the post's new-comment marks
@router.get("/~{group_path}/{post_slug}/_body")
async def post_body(request: Request, post_service: PostServiceDep, post_slug: str) -> Response:
    # the group in the URL isn't checked
    post, text_html = await post_service.post_body(post_slug, request.state.viewer)
    # is_htmx ignores GET requests. Vary stops caches from mixing up the two responses
    response: Response
    if request.headers.get("hx-request") == "true":
        response = templates.TemplateResponse(
            request, "posts/_post_body.html", {"text_html": text_html}
        )
    else:
        response = RedirectResponse(post.url_path, status_code=303)
    response.headers["vary"] = "HX-Request"
    return response


@router.get("/~{group_path}/{slug}/{title_slug}")
async def post_page_titled(
    request: Request,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    group_path: str,
    slug: str,
    title_slug: str,
) -> Response:
    return await _post_page(
        request,
        post_service,
        comment_service,
        mod_log_service,
        mod_note_service,
        report_service,
        bookmark_service,
        vote_service,
        ignore_service,
        settings,
        slug,
        f"/~{group_path}/{slug}/{title_slug}",
    )


@router.post("/~{group_path}/{post_slug}/delete")
async def delete_post(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    post_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # the group in the URL isn't checked
    post = await post_service.delete_post(actor=viewer, slug=post_slug)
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
    if page is not None and page.kind != OriginKind.POST:
        return see_other(request, page.url)
    # htmx reloads the page too because its heading and <title> change
    return see_other(request, post.url_path)


@router.post("/~{group_path}/{post_slug}/edit")
async def edit_post(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    preview_service: PreviewServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    vote_service: VoteServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    post_slug: str,
    # None if the form had no title field. the title is left unchanged
    title: Annotated[str | None, Form()] = None,
    text: FormStr = "",
    tags: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        # the group in the URL isn't checked
        post = await post_service.edit_post(
            actor=viewer, slug=post_slug, title=title, text=text, tags=tags
        )
    except PostEditInvalid as error:
        preview_html = await preview_service.form_preview(error.values["text"])
        refused = error.post
        # show the title field again only if the submitted form had it
        title_editable = title is not None
        if is_htmx(request):
            return templates.TemplateResponse(
                request,
                "posts/_post_edit_form.html",
                {
                    **post_article_context(refused, settings),
                    "action": f"/~{refused.group.path}/{refused.slug}/edit",
                    "values": error.values,
                    "errors": error.errors,
                    "preview_html": preview_html,
                    "title_editable": title_editable,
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
            submitted_edit={
                "target": "post",
                "values": error.values,
                "errors": error.errors,
                "preview_html": preview_html,
                "title_editable": title_editable,
            },
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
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
    # no fragment because htmx would then only scroll instead of reloading
    return see_other(request, post.url_path)


@router.post("/~{group_path}/{post_slug}/tags")
async def edit_post_tags(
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
    tags: FormStr = "",
    back: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        # the group in the URL isn't checked
        post = await post_service.edit_post_tags(actor=viewer, slug=post_slug, tags=tags)
    except PostEditInvalid as error:
        refused = error.post
        if is_htmx(request):
            page = page_origin(request, back)
            return templates.TemplateResponse(
                request,
                "posts/_post_tags_form.html",
                {
                    **post_article_context(refused, settings),
                    "action": f"/~{refused.group.path}/{refused.slug}/tags",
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
            submitted_tags_edit={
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
    if is_htmx(request):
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
