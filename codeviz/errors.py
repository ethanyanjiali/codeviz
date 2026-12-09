"""User-facing errors (D-024).

Raise `UserError` when a failure has a cause the user can act on. Jobs carry its fields as
`error_info` next to the plain `error` string, and the UI renders them as an error card: a short
title, what to do about it (`hint`, markdown, may contain commands), and the raw tool output
(`detail`) behind a "Details" toggle. Any other exception still shows as plain text.
"""

from __future__ import annotations


class UserError(Exception):
    def __init__(self, title: str, hint: str = "", detail: str = "", kind: str = "error"):
        super().__init__(title)
        self.title, self.hint, self.detail, self.kind = title, hint, detail, kind

    def to_info(self) -> dict:
        return {"kind": self.kind, "title": self.title, "hint": self.hint, "detail": self.detail}
