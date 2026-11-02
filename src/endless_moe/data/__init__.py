"""
Reads and writes against Postgres and Valkey, organized by entity.

Functions take plain arguments and a session or Valkey client. None of them commit; the
operation services in `endless_moe.services` do.
"""
