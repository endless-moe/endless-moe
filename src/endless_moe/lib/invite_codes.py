"""
Invite code generation, input normalization, and display formatting.

Codes are stored and compared bare: `INVITE_CODE_LENGTH` characters from
`INVITE_CODE_ALPHABET`, uppercase, without separators.
"""

import secrets

# no 0, O, 1, or I, which are easy to misread; 32 symbols, 5 bits each
INVITE_CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"
# 75 bits
INVITE_CODE_LENGTH = 15
_GROUP_LENGTH = 5
_ALPHABET_SET = frozenset(INVITE_CODE_ALPHABET)


def generate_invite_code() -> str:
    """Return a fresh random code in stored form."""
    return "".join(secrets.choice(INVITE_CODE_ALPHABET) for _ in range(INVITE_CODE_LENGTH))


def normalize_invite_code(raw: str) -> str | None:
    """
    Return `raw` in stored form, or `None` if it can't be a code.

    Uppercases, then drops every character outside the alphabet (separators, whitespace, and
    the excluded `0`, `O`, `1`, `I`); `None` unless exactly `INVITE_CODE_LENGTH` remain.
    """
    code = "".join(c for c in raw.upper() if c in _ALPHABET_SET)
    return code if len(code) == INVITE_CODE_LENGTH else None


def format_invite_code(code: str) -> str:
    """Return a stored-form code for display, grouped by dashes: `XXXXX-XXXXX-XXXXX`."""
    return "-".join(code[i : i + _GROUP_LENGTH] for i in range(0, len(code), _GROUP_LENGTH))
