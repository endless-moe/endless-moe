from dataclasses import FrozenInstanceError

import pytest

from endless_moe.models.user_grant import Grant
from endless_moe.models.viewer import Viewer
from tests.unit.builders import make_viewer


def test_may_admin() -> None:
    viewer = make_viewer(is_admin=True)

    assert all(viewer.may(grant) for grant in Grant)


def test_may_all() -> None:
    viewer = make_viewer(Grant.ALL)

    assert viewer.may(Grant.EDIT_TAGS)
    assert viewer.may(Grant.EDIT_TITLE)


def test_may_specific() -> None:
    viewer = make_viewer(Grant.EDIT_TAGS)

    assert viewer.may(Grant.EDIT_TAGS)
    assert not viewer.may(Grant.EDIT_TITLE)
    assert not viewer.may(Grant.ALL)


def test_may_none() -> None:
    viewer = make_viewer()

    assert not any(viewer.may(grant) for grant in Grant)


def test_banned() -> None:
    assert make_viewer(banned=True).banned


def test_not_banned() -> None:
    assert not make_viewer().banned


@pytest.mark.parametrize(
    "viewer",
    [
        make_viewer(Grant.ALL, banned=True),
        make_viewer(is_admin=True, banned=True),
    ],
)
def test_may_false_when_banned(viewer: Viewer) -> None:
    assert not any(viewer.may(grant) for grant in Grant)


def test_frozen() -> None:
    viewer = make_viewer()

    with pytest.raises(FrozenInstanceError):
        viewer.is_admin = True  # type: ignore[misc]
