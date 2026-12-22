#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    output_clip.py
# Description: Shorten captured output for a tool reply and SAY that it was
#              shortened, so a cut-off result is never read as the whole one.
# Author:      CliveS & Claude Opus 5.5
# Date:        23-09-2026
# Version:     1.1 (07-12-2026: a failed run's output is redacted before it is cut)

from typing import Any, Callable, Dict, Optional

from .text_safety import whole_text

# Set by the MCP handler: replaces every known secret value in a text, or
# raises when it cannot tell what they are. A
# failed run's output is redacted whole BEFORE it is cut, because a secret
# that straddles the cut would lose its end and no longer match the value the
# dispatcher's redaction looks for.
_failure_redactor: Optional[Callable[[str], str]] = None


def set_failure_redactor(redactor: Optional[Callable[[str], str]]) -> None:
    global _failure_redactor
    _failure_redactor = redactor


def without_secrets(text: str) -> Optional[str]:
    """The whole text with every known secret value replaced, for a text that
    is about to be cut. None when it could not be checked: leave it out."""
    text = whole_text(text)
    if _failure_redactor is None or not text:
        return text
    try:
        return _failure_redactor(text)
    except Exception:                           # noqa: BLE001
        return None


def clip_into(result: Dict[str, Any], key: str, text: str, limit: int,
              keep: str = "head", failed: bool = False,
              total: Optional[int] = None) -> None:
    """Put `text` into result[key], cut to `limit` characters. When cut, add
    result[key + "_truncated"] with the full length. keep="tail" keeps the
    end instead (a traceback's last line is the exception itself). failed=True
    (a failed run, whose output the dispatcher redacts) redacts the whole text
    first; if that fails, the text is withheld rather than cut unredacted.
    `total` is how much was printed, when a runaway print meant `text` holds
    only the start of it."""
    text = text or ""
    # Compared before anything changes the length.
    more = total is not None and total > len(text)
    text = without_secrets(text) if failed else whole_text(text)
    if text is None:
        text = "[withheld: could not check it for credentials; see the event log]"
    if len(text) <= limit and not more:
        result[key] = text
        return
    if keep == "tail":
        result[key] = "...[truncated]\n" + text[-limit:]
    else:
        result[key] = text[:limit] + "\n...[truncated]"
    result[key + "_truncated"] = {"shown": min(limit, len(text)),
                                  "total": total if more else len(text)}
