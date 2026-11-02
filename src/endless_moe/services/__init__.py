"""
Domain logic, mostly organized by entity.

Services take plain arguments and a session; nothing HTTP-related belongs here. Operation
services (`AuthService`) commit their own work; the `endless_moe.data` functions they call
don't.
"""
