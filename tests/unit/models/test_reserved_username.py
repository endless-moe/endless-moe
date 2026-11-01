from sqlalchemy import Table
from sqlalchemy.dialects import postgresql
from sqlalchemy.schema import CreateTable

from endless_moe.models import Base, ReservedUsername
from endless_moe.models.reserved_username import RESERVED_REASON_DELETED, RESERVED_REASON_RESERVED


def _reserved_usernames() -> Table:
    return Base.metadata.tables["reserved_usernames"]


def _ddl() -> str:
    dialect = postgresql.dialect()  # type: ignore[no-untyped-call]
    return str(CreateTable(_reserved_usernames()).compile(dialect=dialect))


def test_table_name() -> None:
    assert ReservedUsername.__tablename__ == "reserved_usernames"


def test_name_hash_primary_key() -> None:
    ddl = _ddl()
    assert "name_hash BYTEA NOT NULL" in ddl
    assert "CONSTRAINT pk_reserved_usernames PRIMARY KEY (name_hash)" in ddl
    assert "CONSTRAINT ck_reserved_usernames_name_hash_length" in ddl
    assert "octet_length(name_hash) = 32" in ddl


def test_created_at_defaults_now() -> None:
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in _ddl()


def test_reason_values() -> None:
    check = (
        "CONSTRAINT ck_reserved_usernames_reason_known CHECK (reason IN "
        f"('{RESERVED_REASON_DELETED}', '{RESERVED_REASON_RESERVED}'))"
    )
    assert check in _ddl()
    assert (RESERVED_REASON_DELETED, RESERVED_REASON_RESERVED) == ("deleted_account", "reserved")
