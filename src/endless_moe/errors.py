"""Base exceptions that `error_pages` renders as a 404 or 403, so routes don't catch them."""


class NotFound(Exception):
    """The requested thing doesn't exist."""


class NotAllowed(Exception):
    """The actor may not perform the operation."""


class Banned(NotAllowed):
    """The actor is banned and banned users can't do this."""
