"""Recovery email addresses: normalized before hashing or verifying, and a light format check."""

# RFC 5321 path limit, less the angle brackets
EMAIL_MAX_LENGTH = 254


def normalize_email(value: str) -> str:
    """
    Return `value` stripped and lowercased, as hashed and verified.

    The local part is lowercased too: providers that treat it as case-sensitive are rare, and
    a user can't see the stored form to tell which case they used. Changing the form makes
    every stored hash unverifiable.
    """
    return value.strip().lower()


def is_valid_email(value: str) -> bool:
    """
    Return whether normalized `value` looks like an address.

    Only catches typos that can't be an address; the confirm link checks the rest.
    """
    if len(value) > EMAIL_MAX_LENGTH or value.count("@") != 1:
        return False
    if any(char.isspace() or not char.isprintable() for char in value):
        return False
    local, domain = value.split("@")
    return bool(local) and "." in domain and not domain.startswith(".") and not domain.endswith(".")
