"""
Base exceptions with one meaning on every page route.

`error_pages` renders them without a route catching them: `NotFound` as 404, `NotAllowed` as
403.
"""


class NotFound(Exception):
    """The requested thing doesn't exist."""


class NotAllowed(Exception):
    """The actor may not perform the operation."""


class Banned(NotAllowed):
    """The actor is banned, and the operation takes part in the site."""
