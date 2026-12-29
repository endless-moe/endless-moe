"""The curated tag list and the page that edits it."""

import unicodedata
from datetime import UTC, datetime
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from endless_moe.data.audit_events import record_audit_event
from endless_moe.data.mod_actions import record_mod_action
from endless_moe.data.tag_list import create_listed_tag, get_listed_tag, list_listed_tags
from endless_moe.errors import NotAllowed, NotFound
from endless_moe.models.audit_event import AuditAction, Origin
from endless_moe.models.listed_tag import (
    TAG_DESCRIPTION_MAX_LENGTH,
    TAG_HUES,
    ListedTag,
    TagList,
    validate_listed_path,
)
from endless_moe.models.mod_action import ModAction
from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from endless_moe.services.tags import normalize_tags

PATH_UNIQUE_INDEX = "ix_listed_tags_path"

PATH_BLANK = "Enter a tag."
PATH_MULTIPLE = "Enter one tag."
DESCRIPTION_TOO_LONG = f"Descriptions may be at most {TAG_DESCRIPTION_MAX_LENGTH} characters."
DESCRIPTION_CONTROL = "Descriptions can't contain line breaks or control characters."
HUE_UNKNOWN = "Choose one of the colors."


class ListedTagNotFound(NotFound):
    def __init__(self, slug: str) -> None:
        super().__init__(f"no listed tag {slug}")
        self.slug = slug


class ListedTagInvalid(Exception):
    """`errors` maps form fields to messages. `values` refills the form."""

    def __init__(self, values: dict[str, Any], errors: dict[str, str]) -> None:
        super().__init__(f"listed tag invalid: {', '.join(errors)}")
        self.values = values
        self.errors = errors


def _already_listed(path: str) -> str:
    return f'"{path}" is already on the list.'


def _path_error(paths: list[str], tag_list: TagList) -> str | None:
    """Explain why the normalized tags from the add form can't be added. None if they can."""
    if not paths:
        return PATH_BLANK
    if len(paths) > 1:
        return PATH_MULTIPLE
    path = paths[0]
    try:
        validate_listed_path(path)
    except ValueError as error:
        return str(error)
    parent = path.rpartition(".")[0]
    if parent and tag_list.get(parent) is None:
        return f'Add "{parent}" first.'
    if tag_list.get(path) is not None:
        return _already_listed(path)
    return None


def _field_errors(description: str, hue: int | None) -> dict[str, str]:
    errors = {}
    if len(description) > TAG_DESCRIPTION_MAX_LENGTH:
        errors["description"] = DESCRIPTION_TOO_LONG
    elif any(unicodedata.category(char) == "Cc" for char in description):
        errors["description"] = DESCRIPTION_CONTROL
    if hue is not None and hue not in TAG_HUES:
        errors["hue"] = HUE_UNKNOWN
    return errors


class TagListService:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def tag_list(self) -> TagList:
        return TagList(await list_listed_tags(self.session))

    async def manage(self, actor: Viewer) -> TagList:
        """Get the tag list for the page that edits it."""
        if not actor.may(Grant.TAGS_MANAGE):
            raise NotAllowed("tag list refused")
        return await self.tag_list()

    async def _log(
        self, actor: Viewer, action: ModAction, origin: Origin, details: dict[str, object]
    ) -> None:
        entry = await record_mod_action(
            self.session, action=action, actor_id=actor.id, details=details
        )
        record_audit_event(
            self.session,
            # these actions have the same value in both enums
            action=AuditAction(action.value),
            origin=origin,
            actor_id=actor.id,
            details={"mod_action_id": entry.id},
        )
        await self.session.commit()

    async def add(
        self,
        *,
        actor: Viewer,
        path: str,
        description: str,
        hue: int | None,
        any_subtag: bool,
        mod_only: bool,
        origin: Origin,
    ) -> ListedTag:
        """
        Add a tag to the list. A sub-tag needs its parent on the list first.

        The parent can be retired. The new tag is then blocked until the parent is restored.
        """
        if not actor.may(Grant.TAGS_MANAGE):
            raise NotAllowed("listed tag add refused")
        description = description.strip()
        values = {
            "path": path,
            "description": description,
            "hue": hue,
            "any_subtag": any_subtag,
            "mod_only": mod_only,
        }
        paths = normalize_tags(path)
        errors = _field_errors(description, hue)
        path_error = _path_error(paths, await self.tag_list())
        if path_error is not None:
            errors["path"] = path_error
        if errors:
            raise ListedTagInvalid(values, errors)
        normalized_path = paths[0]
        try:
            # savepoint because a full rollback would expire the user the page renders
            async with self.session.begin_nested():
                tag = await create_listed_tag(
                    self.session,
                    path=normalized_path,
                    description=description or None,
                    hue=hue,
                    any_subtag=any_subtag,
                    mod_only=mod_only,
                )
        except IntegrityError as error:
            # the tag was added twice at once. asyncpg's exception is at .orig.__cause__
            cause = getattr(error.orig, "__cause__", None)
            if getattr(cause, "constraint_name", None) != PATH_UNIQUE_INDEX:
                raise
            raise ListedTagInvalid(values, {"path": _already_listed(normalized_path)}) from error
        await self._log(actor, ModAction.TAG_ADDED, origin, {"path": normalized_path})
        return tag

    async def edit(
        self,
        *,
        actor: Viewer,
        slug: str,
        description: str,
        hue: int | None,
        any_subtag: bool,
        mod_only: bool,
        origin: Origin,
    ) -> ListedTag:
        if not actor.may(Grant.TAGS_MANAGE):
            raise NotAllowed(f"listed tag edit refused on {slug}")
        tag = await get_listed_tag(self.session, slug, lock=True)
        if tag is None:
            raise ListedTagNotFound(slug)
        description = description.strip()
        values: dict[str, Any] = {
            "description": description,
            "hue": hue,
            "any_subtag": any_subtag,
            "mod_only": mod_only,
        }
        errors = _field_errors(description, hue)
        if errors:
            raise ListedTagInvalid(values, errors)
        changes = {}
        for field, new in (values | {"description": description or None}).items():
            old = getattr(tag, field)
            if old != new:
                changes[field] = {"old": old, "new": new}
                setattr(tag, field, new)
        if changes:
            await self._log(
                actor, ModAction.TAG_EDITED, origin, {"path": tag.path, "changes": changes}
            )
        return tag

    async def set_retired(
        self, *, actor: Viewer, slug: str, retired: bool, origin: Origin
    ) -> ListedTag:
        """Stop a tag and its sub-tags from being added to posts, or allow it again."""
        if not actor.may(Grant.TAGS_MANAGE):
            raise NotAllowed(f"listed tag retire refused on {slug}")
        tag = await get_listed_tag(self.session, slug, lock=True)
        if tag is None:
            raise ListedTagNotFound(slug)
        if (tag.retired_at is not None) == retired:
            return tag
        tag.retired_at = datetime.now(UTC) if retired else None
        action = ModAction.TAG_RETIRED if retired else ModAction.TAG_RESTORED
        await self._log(actor, action, origin, {"path": tag.path})
        return tag
