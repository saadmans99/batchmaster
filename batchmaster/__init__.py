"""Batchmaster: a job orchestration server.

Queue real commands, run them on a fixed number of worker slots under a chosen scheduling policy,
grant shared resources without deadlock, enforce memory limits, and survive restarts.
"""
__version__ = "1.0.0"
