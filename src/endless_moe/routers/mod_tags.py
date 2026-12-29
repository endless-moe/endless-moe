from fastapi import Depends, HTTPException, Request, status
from fastapi.responses import RedirectResponse, Response

from endless_moe.deps import CurrentViewer, TagListServiceDep, current_viewer
from endless_moe.models.listed_tag import TAG_DESCRIPTION_MAX_LENGTH, TAG_HUES
from endless_moe.models.tags import TAG_MAX_LENGTH
from endless_moe.models.viewer import Viewer
from endless_moe.routers import FormStr, Router, request_origin, see_other
from endless_moe.services.tag_list import ListedTagInvalid, TagListService
from endless_moe.templating import templates

TAGS_PATH = "/mod/tags"

router = Router(
    prefix=TAGS_PATH,
    tags=["mod_tags"],
    include_in_schema=False,
    dependencies=[Depends(current_viewer)],
)


def _parse_hue(hue: str) -> int | None:
    if not hue:
        return None
    try:
        return int(hue)
    except ValueError:
        # the form only sends numbers
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_CONTENT) from None


async def _tags_page(
    request: Request,
    tag_list_service: TagListService,
    viewer: Viewer,
    *,
    # slug of the tag whose edit was refused, or None for the add form
    refused_slug: str | None = None,
    error: ListedTagInvalid | None = None,
) -> Response:
    return templates.TemplateResponse(
        request,
        "mod/tags.html",
        {
            "tag_list": await tag_list_service.manage(viewer),
            "refused_slug": refused_slug,
            "values": error.values if error is not None else {},
            "errors": error.errors if error is not None else {},
            "hues": TAG_HUES,
            "path_max_length": TAG_MAX_LENGTH,
            "description_max_length": TAG_DESCRIPTION_MAX_LENGTH,
        },
        status_code=status.HTTP_200_OK if error is None else status.HTTP_422_UNPROCESSABLE_CONTENT,
    )


@router.get("")
async def listed_tags(
    request: Request, viewer: CurrentViewer, tag_list_service: TagListServiceDep
) -> Response:
    if viewer is None:
        return RedirectResponse("/login", status_code=status.HTTP_303_SEE_OTHER)
    return await _tags_page(request, tag_list_service, viewer)


@router.post("")
async def add_tag(
    request: Request,
    viewer: CurrentViewer,
    tag_list_service: TagListServiceDep,
    path: FormStr = "",
    description: FormStr = "",
    hue: FormStr = "",
    any_subtag: FormStr = "",
    mod_only: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        await tag_list_service.add(
            actor=viewer,
            path=path,
            description=description,
            hue=_parse_hue(hue),
            any_subtag=bool(any_subtag),
            mod_only=bool(mod_only),
            origin=request_origin(request),
        )
    except ListedTagInvalid as error:
        return await _tags_page(request, tag_list_service, viewer, error=error)
    return see_other(request, TAGS_PATH)


@router.post("/{slug}")
async def edit_tag(
    request: Request,
    viewer: CurrentViewer,
    tag_list_service: TagListServiceDep,
    slug: str,
    description: FormStr = "",
    hue: FormStr = "",
    any_subtag: FormStr = "",
    mod_only: FormStr = "",
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    try:
        await tag_list_service.edit(
            actor=viewer,
            slug=slug,
            description=description,
            hue=_parse_hue(hue),
            any_subtag=bool(any_subtag),
            mod_only=bool(mod_only),
            origin=request_origin(request),
        )
    except ListedTagInvalid as error:
        # the page compares this with the (lowercase) stored slugs
        return await _tags_page(
            request, tag_list_service, viewer, refused_slug=slug.lower(), error=error
        )
    return see_other(request, TAGS_PATH)


@router.post("/{slug}/{change}")
async def change_tag(
    request: Request,
    viewer: CurrentViewer,
    tag_list_service: TagListServiceDep,
    slug: str,
    change: str,
) -> Response:
    if viewer is None:
        return see_other(request, "/login")
    if change not in ("retire", "restore"):
        raise HTTPException(status.HTTP_404_NOT_FOUND)
    await tag_list_service.set_retired(
        actor=viewer, slug=slug, retired=change == "retire", origin=request_origin(request)
    )
    return see_other(request, TAGS_PATH)
