#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    text_filter.py
# Description: What a tool that searches log text must search for the key that
#              is calling: the text as that key will see it.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
A key without admin gets log text with every known secret blanked. The search
used to run on the plain text and the blanking came after, so asking for
"key=a", then "key=b" and so on spelled a hidden key out one letter at a time:
a line came back only when the guess was right.

The dispatcher notes, around each call, how to blank text for the key making
it. A tool that filters on the caller's words asks for that here and tests the
blanked text.
"""

import contextvars
from typing import Callable, Dict, Optional

from ..tools.base_handler import CallerError
from ..security.secret_redactor import SecretRedactor

# A callable giving {secret value: label}; None for a key with admin, and for
# a call made inside the plugin.
_SECRETS: "contextvars.ContextVar[Optional[Callable[[], Dict[str, str]]]]" = \
    contextvars.ContextVar("cb_text_filter_secrets", default=None)


def set_secrets(load: Optional[Callable[[], Dict[str, str]]]) -> "contextvars.Token":
    """Note how to load the values to hide from this caller (None: hide nothing)."""
    return _SECRETS.set(load)


def reset_secrets(token: "contextvars.Token") -> None:
    _SECRETS.reset(token)


def sees_all() -> bool:
    """Whether the caller may see a secret: a key with admin, or a call made
    inside the plugin."""
    return _SECRETS.get() is None


class Hider:
    """Blanks the known secrets in text."""

    def __init__(self, values: Dict[str, str]) -> None:
        self._blank = SecretRedactor.blanker(values)
        self._marks = "\n".join(f"redacted {label}" for label in values.values()).lower()

    def __call__(self, text: str) -> str:
        return self._blank(text)

    def may_hold(self, wanted: str, text: str) -> bool:
        """False when the blanked text cannot hold `wanted` (both in lower
        case), found without the cost of blanking it. Words with no bracket in
        them stand whole in the plain text or whole in a mark."""
        return (wanted in text or "[" in wanted or "]" in wanted or wanted in self._marks)


def holds(text: str, wanted: str, hide: Optional[Hider]) -> bool:
    """Whether text, as the caller may see it, holds `wanted` (lower case)."""
    lower = text.lower()
    if hide is None:
        return wanted in lower
    return hide.may_hold(wanted, lower) and wanted in hide(text).lower()


def hider() -> Optional[Hider]:
    """What blanks the known secrets in text, or None when this
    caller may see them. Raises CallerError when the values cannot be read: a
    search on the plain text would give them away."""
    load = _SECRETS.get()
    if load is None:
        return None
    try:
        values = load()
    except Exception as exc:
        raise CallerError(
            "the text filter is not available to this key just now: Claude Bridge could not "
            "read the list of values it must hide. Ask again without the text to search for, "
            "or use a key with admin scope.") from exc
    return Hider(values)
