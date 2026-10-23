from sqlalchemy import Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.lib.invite_codes import INVITE_CODE_ALPHABET, INVITE_CODE_LENGTH
from endless_moe.models import Base


def _invite_codes() -> Table:
    return Base.metadata.tables["invite_codes"]


def _ddl() -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(CreateTable(_invite_codes()).compile(dialect=dialect))


def test_unique_columns() -> None:
    columns = _invite_codes().c
    assert columns.code.unique
    assert columns.used_by_id.unique


def test_user_id_indexed() -> None:
    assert any(i.name == "ix_invite_codes_user_id" for i in _invite_codes().indexes)


def test_foreign_keys_restrict() -> None:
    keys = {fk.parent.name: fk for fk in _invite_codes().foreign_keys}
    assert set(keys) == {"user_id", "used_by_id"}
    for key in keys.values():
        assert key.target_fullname == "users.id"
        assert key.ondelete == "RESTRICT"


def test_nullability() -> None:
    columns = _invite_codes().c
    assert not columns.code.nullable
    assert not columns.user_id.nullable
    assert not columns.created_at.nullable
    assert columns.used_by_id.nullable
    assert columns.used_at.nullable


def test_created_at_defaults_now() -> None:
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in _ddl()


def test_code_shape_checked_in_db() -> None:
    shape = rf"\A[{INVITE_CODE_ALPHABET}]{{{INVITE_CODE_LENGTH}}}\Z"
    check = f"CONSTRAINT ck_invite_codes_code_shape CHECK (code ~ '{shape}')"
    assert check in _ddl()


def test_used_together_checked_in_db() -> None:
    check = (
        "CONSTRAINT ck_invite_codes_used_together CHECK ((used_by_id IS NULL) = (used_at IS NULL))"
    )
    assert check in _ddl()
