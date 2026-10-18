"""
HTTP handling: parse requests, call services, build responses.

Routes don't take database sessions or Valkey clients and never commit; services do, reached
through dependencies like `Auth`. The healthcheck is the exception: it probes the engine and
Valkey directly.
"""
