#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    text_safety.py
# Description: Text a caller sends, or a script prints, made safe to log and
#              to hand to Indigo: no half characters, and never more than one
#              event log entry out of one message.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
Half characters
---------------
JSON may write an emoji as two escapes, a pair of "surrogates". json.loads
joins a proper pair, but lets one half through on its own. No encoding can
write a half, and real Indigo stops the plugin host the moment one reaches it,
even in indigo.server.log, which leaves its web server hung. So a request that
holds one is refused at the door (half_character_in), and text that comes from
anywhere else has each half replaced (whole_text).

One entry per message
---------------------
Indigo's event log file is read back a line at a time, and a line that starts
with a date and time and a tab is taken for a new entry. A line break in a
caller's text could therefore forge one. one_entry indents every line after
the first, which keeps the text readable and makes it plainly a continuation.
"""

import logging
import re
import traceback
from typing import Any, Iterable, Iterator, Optional, Tuple

_HALF = re.compile("[\ud800-\udfff]")
_PAIR = re.compile("[\ud800-\udbff][\udc00-\udfff]")
REPLACEMENT = "\ufffd"
INDENT = "  "
MAX_WHERE_CHARS = 200
# The most a tool writes to the log in one line; a fault that needs looking into
# gets MAX_FAULT_CHARS. A caller's own text can be as long as the caller likes.
MAX_LINE_CHARS = 250
# The most of a fault's own words in one log line. Indigo may repeat a caller's
# text in them, and that can be as long as the caller likes.
MAX_FAULT_CHARS = 1000


def half_character_in(value: Any) -> Optional[str]:
    """Where in a parsed JSON value an unpaired surrogate sits, for example
    "arguments.message" or "items[2]", or None. Names are looked at as well as
    values. Walked with a list, not by recursion, so depth costs nothing.

    Every request comes this way, whoever sent it, so the path is kept as its
    parts and put into words only when a half is found: writing it out for each
    item copied one long name once for every item under it."""
    if isinstance(value, str):
        return "the text itself" if _HALF.search(value) else None
    path: list = []                 # the name or number of each item we are inside
    open_items = [_items(value)]    # and what is left of each, outermost first
    while open_items:
        for key, item in open_items[-1]:
            if isinstance(key, str) and _HALF.search(key):
                return "the name of an item" + (f" inside {_in_words(path)}" if path else "")
            if isinstance(item, str):
                if _HALF.search(item):
                    return _in_words(path + [key])
            elif isinstance(item, (dict, list, tuple)):
                path.append(key)
                open_items.append(_items(item))
                break
        else:
            open_items.pop()
            if path:
                path.pop()
    return None


def _items(value: Any) -> Iterator[Tuple[Any, Any]]:
    if isinstance(value, dict):
        return iter(value.items())
    return enumerate(value if isinstance(value, (list, tuple)) else ())


def _in_words(path: list) -> str:
    where = "".join(f"[{part}]" if isinstance(part, int) else f".{part}" for part in path)
    where = where.removeprefix(".")
    return where if len(where) <= MAX_WHERE_CHARS else where[:MAX_WHERE_CHARS] + "..."


def whole_text(text: Any) -> Any:
    """The text with each unpaired surrogate replaced by U+FFFD. Two halves
    side by side become the character they make. Anything but text is
    returned as it came."""
    if not isinstance(text, str) or not _HALF.search(text):
        return text
    joined = _PAIR.sub(lambda m: m.group().encode("utf-16", "surrogatepass").decode("utf-16"),
                       text)
    return _HALF.sub(REPLACEMENT, joined)


def one_entry(text: Any) -> str:
    """The text as one event log entry: every line after the first indented.
    Every break str.splitlines knows counts as a line break, because the
    reader's own idea of a line may be any of them. Text whose later lines are
    all indented already is not indented again, so the result can be passed
    through a second time unchanged."""
    text = whole_text(text if isinstance(text, str) else str(text))
    lines = text.splitlines()
    if len(lines) < 2:
        return lines[0] if lines else ""
    rest = lines[1:]
    if any(line and line[0] not in " \t" for line in rest):
        rest = [INDENT + line if line else line for line in rest]
    return "\n".join([lines[0]] + rest)


def exception_text(exc: BaseException) -> str:
    """"ValueError: what it says". An exception's own text can itself raise,
    and then only the name of its kind is given."""
    name = type(exc).__name__
    try:
        return f"{name}: {exc}"
    except BaseException:                       # noqa: BLE001 - it is a caller's code
        return f"{name}: (its text could not be read)"


def short_label(text: Any, limit: int = 80) -> str:
    """A name somebody else chose (a client, a prop, a log source) on one line,
    with no control characters and at most `limit` characters."""
    text = whole_text(text if isinstance(text, str) else str(text))
    text = "".join(c if c.isprintable() else " " for c in " ".join(text.splitlines()))
    text = text.strip()
    return text if len(text) <= limit else text[:limit] + "..."


def fault_text(exc: Any) -> str:
    """What an exception says, on one line and cut to MAX_FAULT_CHARS."""
    return short_label(exc, MAX_FAULT_CHARS)


def server_log(message: Any, **kwargs: Any) -> None:
    """The one door to indigo.server.log. Everything in the bundle that writes
    to the event log itself, not through the plugin's logger, comes this way,
    so no message or source name can carry a half character or a forged entry."""
    import indigo
    if "type" in kwargs:
        kwargs["type"] = short_label(kwargs["type"])
    indigo.server.log(one_entry(message), **kwargs)


class LogTextFilter(logging.Filter):
    """Applies one_entry to everything the plugin logs, the text of an
    attached exception included. It changes the record and lets it through."""

    def filter(self, record: logging.LogRecord) -> bool:
        try:
            message = record.getMessage()
        except Exception:                       # noqa: BLE001 - a bad format string
            message = f"{record.msg} {record.args!r}"
        record.msg, record.args = one_entry(message), None
        if record.exc_info and not record.exc_text:
            # Formatter.format uses exc_text when it is there already.
            record.exc_text = _exception_text(record.exc_info)
        if record.exc_text:
            record.exc_text = _all_indented(record.exc_text)
        if record.stack_info:
            record.stack_info = _all_indented(record.stack_info)
        return True


def _exception_text(exc_info: Any) -> str:
    try:
        return "".join(traceback.format_exception(*exc_info))
    except Exception:                           # noqa: BLE001 - logging must not raise
        return "(the exception could not be shown)"


def _all_indented(text: Any) -> str:
    """Text that logging puts on a line of its own after the message, so its
    first line needs the indent too."""
    return one_entry("\n" + str(text)).lstrip("\n")


def install_log_text_filter(logger: logging.Logger,
                            handlers: Iterable[Optional[logging.Handler]] = ()) -> None:
    """Put a LogTextFilter on the logger and on each handler, once each. The
    handlers matter: a child logger's lines reach them without passing the
    parent logger's filters. Call it after any filter that rewrites messages."""
    for place in [logger, *logger.handlers, *handlers]:
        if place is not None and not any(isinstance(f, LogTextFilter) for f in place.filters):
            place.addFilter(LogTextFilter())
