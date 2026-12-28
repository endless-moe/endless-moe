from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import Response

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
    current_viewer,
)
from endless_moe.routers import (
    COMMENT_ENTRY_KINDS,
    FormStr,
    Router,
    is_htmx,
    page_origin,
    see_other,
)
from endless_moe.routers._items import (
    comments_context,
    render_post,
    source_response,
)
from endless_moe.services.comment_tree import CommentNode, TreeToken
from endless_moe.services.comments import CommentEditInvalid, CommentInvalid
from endless_moe.templating import templates

router = Router(tags=["posts"], include_in_schema=False, dependencies=[Depends(current_viewer)])


@router.get("/~{group_path}/{post_slug}/comments/{comment_slug}/source")
async def comment_source(
    request: Request,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    post_slug: str,
    comment_slug: str,
) -> Response:
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    text = await comment_service.comment_source(post, comment_slug, request.state.viewer)
    return source_response(request, text, f"{post.url_path}#comment-{comment_slug.lower()}")


@router.post("/~{group_path}/{post_slug}/comments")
async def comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    preview_service: PreviewServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    post_slug: str,
    text: FormStr = "",
    tags: FormStr = "",
    parent: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    try:
        comment = await comment_service.submit(
            actor=viewer, post=post, parent_slug=parent or None, text=text, tags=tags
        )
    except CommentInvalid as error:
        preview_html = await preview_service.form_preview(error.values["text"])
        if is_htmx(request):
            # the refused form alone, to swap in place
            return templates.TemplateResponse(
                request,
                "comments/_comment_form.html",
                {
                    **comments_context(post, settings, viewer),
                    "parent_slug": error.parent_slug,
                    "values": error.values,
                    "errors": error.errors,
                    "preview_html": preview_html,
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
            ignore_service,
            settings,
            post,
            submitted_comment={
                "parent": error.parent_slug,
                "values": error.values,
                "errors": error.errors,
                "preview_html": preview_html,
            },
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    page = page_origin(request)
    if page is not None and page.kind in COMMENT_ENTRY_KINDS:
        # entry pages show the replied-to comment alone, so the reply is shown on its post
        return see_other(request, f"{post.url_path}#comment-{comment.slug}")
    if is_htmx(request):
        # depth 0 with no "Reply to" link, whatever the comment's place in the tree: the next
        # page load renders it at its depth. htmx-forms.js nests it under its parent.
        token = TreeToken(kind="comment_start", node=CommentNode(comment, comment.text_html or ""))
        return templates.TemplateResponse(
            request,
            "comments/_comment_created.html",
            {
                **comments_context(post, settings, viewer),
                "submitted_comment": None,
                "token": token,
                # slugs are lowercase; submit found the parent case-insensitively
                "parent_slug": parent.lower() or None,
                "mod_note_summaries": await mod_note_service.summaries(viewer, {comment.user_id}),
                "bookmarks": await bookmark_service.state(viewer, comments=[comment]),
            },
            status_code=status.HTTP_201_CREATED,
        )
    return see_other(request, f"{post.url_path}#comment-{comment.slug}")


@router.post("/~{group_path}/{post_slug}/comments/{comment_slug}/delete")
async def delete_comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    comment_service: CommentServiceDep,
    post_slug: str,
    comment_slug: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    comment = await comment_service.delete_comment(actor=viewer, post=post, slug=comment_slug)
    page = page_origin(request)
    if page is not None and page.kind in COMMENT_ENTRY_KINDS:
        return see_other(request, page.url)
    return see_other(request, f"{post.url_path}#comment-{comment.slug}")


@router.post("/~{group_path}/{post_slug}/comments/{comment_slug}/edit")
async def edit_comment(
    request: Request,
    viewer: CurrentViewer,
    post_service: PostServiceDep,
    preview_service: PreviewServiceDep,
    comment_service: CommentServiceDep,
    mod_log_service: ModLogServiceDep,
    mod_note_service: ModNoteServiceDep,
    report_service: ReportServiceDep,
    bookmark_service: BookmarkServiceDep,
    ignore_service: IgnoreServiceDep,
    settings: AppSettings,
    post_slug: str,
    comment_slug: str,
    text: FormStr = "",
    tags: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    # found by slug only; the group in the URL is ignored
    post = await post_service.post(post_slug)
    if post is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    try:
        comment = await comment_service.edit_comment(
            actor=viewer, post=post, slug=comment_slug, text=text, tags=tags
        )
    except CommentEditInvalid as error:
        preview_html = await preview_service.form_preview(error.values["text"])
        if is_htmx(request):
            context = comments_context(post, settings, viewer)
            # the refused form alone, to swap in place
            return templates.TemplateResponse(
                request,
                "comments/_comment_edit_form.html",
                {
                    **context,
                    "action": f"{context['comments_url']}/{error.slug}/edit",
                    "slug": error.slug,
                    "values": error.values,
                    "errors": error.errors,
                    "preview_html": preview_html,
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
            ignore_service,
            settings,
            post,
            submitted_edit={
                "target": error.slug,
                "values": error.values,
                "errors": error.errors,
                "preview_html": preview_html,
            },
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
        )
    page = page_origin(request)
    on_entry_page = page is not None and page.kind in COMMENT_ENTRY_KINDS
    if is_htmx(request):
        # the comment without its replies, replacing the one on the page. Rendered as in a tree
        # at depth 0: a comment flattened past the nesting cap loses its "Reply to" link until
        # the next page load.
        token = TreeToken(kind="comment_start", node=CommentNode(comment, comment.text_html or ""))
        return templates.TemplateResponse(
            request,
            "comments/_comment_edited.html",
            {
                **comments_context(post, settings, viewer),
                "gate_post_tags": post.entry_gate_tags(viewer) if on_entry_page else [],
                "submitted_comment": None,
                "token": token,
                "mod_note_summaries": await mod_note_service.summaries(viewer, {comment.user_id}),
                "bookmarks": await bookmark_service.state(viewer, comments=[comment]),
            },
            headers={
                "hx-retarget": f"#comment-{comment.slug} > .comment-itself",
                "hx-reswap": "outerHTML",
            },
        )
    if page is not None and on_entry_page:
        return see_other(request, page.url)
    return see_other(request, f"{post.url_path}#comment-{comment.slug}")
