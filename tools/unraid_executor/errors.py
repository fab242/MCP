"""Shared error type: one fixed, non-sensitive reason code per failure."""
from __future__ import annotations


class ExecutorError(Exception):
    """Carries one fixed reason code. Never carries paths, values or secrets."""

    def __init__(self, code: str):
        super().__init__(code)
        self.code = code
