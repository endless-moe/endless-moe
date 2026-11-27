from dataclasses import FrozenInstanceError

import pytest

from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer, ViewerBan


def _viewer(*grants: str, is_admin: bool = False, ban: ViewerBan | None = None) -> Viewer:
    return Viewer(id=1, username="a", is_admin=is_admin, grants=frozenset(grants), ban=ban)


def test_may_admin() -> None:
    viewer = _viewer(is_admin=True)

    assert all(viewer.may(grant) for grant in Grant)


def test_may_all() -> None:
    viewer = _viewer("all")

    assert viewer.may(Grant.EDIT_TAGS)
    assert viewer.may(Grant.EDIT_TITLE)


def test_may_specific() -> None:
    viewer = _viewer("post.edit_tags")

    assert viewer.may(Grant.EDIT_TAGS)
    assert not viewer.may(Grant.EDIT_TITLE)
    assert not viewer.may(Grant.ALL)


def test_may_none() -> None:
    viewer = _viewer()

    assert not any(viewer.may(grant) for grant in Grant)


def test_banned() -> None:
    assert _viewer(ban=ViewerBan(id=3, expires_at=None)).banned


def test_not_banned() -> None:
    assert not _viewer().banned


@pytest.mark.parametrize(
    "viewer",
    [
        _viewer("all", ban=ViewerBan(id=3, expires_at=None)),
        _viewer(is_admin=True, ban=ViewerBan(id=3, expires_at=None)),
    ],
)
def test_may_false_when_banned(viewer: Viewer) -> None:
    assert not any(viewer.may(grant) for grant in Grant)


def test_frozen() -> None:
    viewer = _viewer()

    with pytest.raises(FrozenInstanceError):
        viewer.is_admin = True  # type: ignore[misc]
