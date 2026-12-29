import hashlib

from endless_moe.lib.tokens import TOKEN_BYTES, new_token, token_digest


def test_new_token_unique() -> None:
    assert new_token() != new_token()


def test_new_token_length() -> None:
    # fails if tokens get shorter, which would make them easier to guess. 43 characters is 32
    # bytes in base64url
    assert TOKEN_BYTES == 32
    assert len(new_token()) == 43


def test_new_token_url_safe() -> None:
    assert all(c.isalnum() or c in "-_" for c in new_token())


def test_token_digest_is_sha256() -> None:
    token = new_token()

    assert token_digest(token) == hashlib.sha256(token.encode("utf-8")).hexdigest()


def test_token_digest_unique() -> None:
    assert token_digest(new_token()) != token_digest(new_token())
