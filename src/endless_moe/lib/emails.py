"""Normalization and a light format check for recovery email addresses."""

# RFC 5321 path limit, less the angle brackets
EMAIL_MAX_LENGTH = 254


def normalize_email(value: str) -> str:
    """
    Strip and lowercase an address for hashing and verifying.

    The part before the @ is lowercased too. Few providers treat it as case-sensitive and users
    can't look up which case they entered. Changing this makes every stored hash unverifiable.
    """
    return value.strip().lower()


def is_valid_email(value: str) -> bool:
    """
    Check if a normalized address looks valid.

    This only catches obvious typos. The confirm link checks the rest.
    """
    if len(value) > EMAIL_MAX_LENGTH or value.count("@") != 1:
        return False
    if any(char.isspace() or not char.isprintable() for char in value):
        return False
    local, domain = value.split("@")
    return bool(local) and "." in domain and not domain.startswith(".") and not domain.endswith(".")
