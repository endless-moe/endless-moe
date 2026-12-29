"""Invite codes. They're stored and compared in uppercase without separators."""

import secrets

# leaves out 0, O, 1 and I because they're easy to misread
INVITE_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
# 75 bits, 5 per character
INVITE_CODE_LENGTH = 15
_GROUP_LENGTH = 5
_ALPHABET_SET = frozenset(INVITE_CODE_ALPHABET)


def generate_invite_code() -> str:
    return "".join(secrets.choice(INVITE_CODE_ALPHABET) for _ in range(INVITE_CODE_LENGTH))


def normalize_invite_code(raw: str) -> str | None:
    """
    Convert user input to a stored code. None if it can't be one.

    Separators, whitespace and other characters outside the alphabet are dropped.
    """
    code = "".join(c for c in raw.upper() if c in _ALPHABET_SET)
    return code if len(code) == INVITE_CODE_LENGTH else None


def format_invite_code(code: str) -> str:
    """Add dashes for display, like `XXXXX-XXXXX-XXXXX`."""
    return "-".join(code[i : i + _GROUP_LENGTH] for i in range(0, len(code), _GROUP_LENGTH))
