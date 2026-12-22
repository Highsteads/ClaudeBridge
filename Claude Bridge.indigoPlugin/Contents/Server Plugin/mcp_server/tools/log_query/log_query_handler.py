"""
Log query handler for MCP server.
"""

import logging
import os
import re
import time
from datetime import date, datetime, timedelta
from typing import Any, Callable, Dict, Iterator, List, Optional, Tuple

try:
    import indigo
except ImportError:
    pass

from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...common import text_filter
from ...common.log_levels import SOURCE_LEVELS as _LEVEL_WORDS
from ...common.text_safety import short_label
from ..base_handler import BaseToolHandler

# ── Log-file location ────────────────────────────────────────────────────────
# The Logs folder sits under the versioned install folder, which Indigo itself
# reports. It is asked for at call time, not import time, so the answer is the
# running server's. Counting directories up from this file is only the fallback
# (it is right for an installed bundle and wrong for any other copy).
#
# _LOG_ROOT is a test hook: set it and it wins over both.
_HERE     = os.path.dirname(os.path.abspath(__file__))
_LOG_ROOT: Optional[str] = None


def _log_root() -> str:
    if _LOG_ROOT:
        return _LOG_ROOT
    try:
        base = indigo.server.getInstallFolderPath()
        if isinstance(base, str) and base:
            logs = os.path.join(base, "Logs")
            if os.path.isdir(logs):
                return logs
    except Exception:
        pass
    # This file lives at .../Indigo <version>/Plugins/Claude Bridge.indigoPlugin/
    #   Contents/Server Plugin/mcp_server/tools/log_query/log_query_handler.py
    # Going up 7 directories reaches the Indigo install root.
    return os.path.normpath(os.path.join(_HERE, *([".."] * 7), "Logs"))

# Log file line format: "YYYY-MM-DD HH:MM:SS.mmm<TAB>Source<TAB>Message"
_LOG_LINE_RE = re.compile(
    r'^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+)\t([^\t]*)\t(.*)$'
)

# Most days of on-disk log this tool will scan in one call.
#
# Two reasons for the cap. First, "everything before <date>" has no natural
# lower bound, and the old code defaulted the start to TODAY — so asking for
# entries before a past date produced start > end, the day loop never ran, and
# the tool returned an empty list that read as "nothing happened". Second, every
# matching entry is buffered as a dict before line_count truncation, so an open
# range walks hundreds of files and holds the lot in memory. Both are fixed by
# anchoring the window to the END of the range and capping its width.
_MAX_SPAN_DAYS = 14

# Most entries one reply carries. The default path already clamped to this
# (indigo_data_provider); the file-scan path had no cap when line_count was
# null, and a 14-day scan can match tens of thousands of lines.
_MAX_ENTRIES = 2000

# Longest one read may take. Indigo runs every plugin callback and web request
# on one thread, so a long read holds all of them up.
_READ_SECONDS = 5

# Files are read from the end in blocks of this many bytes.
_READ_BLOCK = 256 * 1024

# Most lines of one entry that are kept (the last ones).
_MAX_ENTRY_LINES = 5000

# Extra entries a reply may carry past its limit because they share the exact
# time of its oldest one: 'before' leaves out the time it names, so splitting
# such a group would lose the rest of it on the next page.
_SAME_TIME_EXTRA = 200

# Hooks so a test can hold the clock still.
_now       = datetime.now
_monotonic = time.monotonic

TIME_FORMS = ("'HH:MM' or 'HH:MM:SS' (today), 'YYYY-MM-DD HH:MM:SS' or 'YYYY-MM-DDTHH:MM:SS', "
              "'YYYY-MM-DD' (from midnight), or '-10m', '-2h', '-1d' back from now")

_CLOCK_RE    = re.compile(r"^\d{1,2}:\d{2}(:\d{2}(\.\d{1,6})?)?$")
_RELATIVE_RE = re.compile(r"^-(\d{1,6})([smhd])$", re.I)
_LOOSE_FORMS = ("%Y-%m-%d %H:%M:%S.%f", "%Y-%m-%d %H:%M:%S", "%Y-%m-%d %H:%M", "%Y-%m-%d")
_UNIT_SECONDS = {"s": 1, "m": 60, "h": 3600, "d": 86400}


def _parse_time_param(value: str, today: date) -> Optional[datetime]:
    """Parse a time string into a local datetime, or None. TIME_FORMS lists
    what is taken. A fraction of a second is kept, because the times these
    tools print carry one and are given back to page further."""
    value = value.strip()
    relative = _RELATIVE_RE.match(value)
    if relative:
        seconds = int(relative.group(1)) * _UNIT_SECONDS[relative.group(2).lower()]
        try:
            # Through the epoch, so the count is of real seconds when the
            # clocks change in between.
            return datetime.fromtimestamp(_now().timestamp() - seconds)
        except (ValueError, OverflowError, OSError):
            return None
    if _CLOCK_RE.match(value):
        for fmt in ("%H:%M:%S.%f", "%H:%M:%S", "%H:%M"):
            try:
                return datetime.combine(today, datetime.strptime(value, fmt).time())
            except ValueError:
                continue
        return None
    if not re.match(r"^\d{4}-\d{1,2}-\d{1,2}", value):
        return None
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        # One-figure months, days and hours ("2026-9-5 7:45"), which
        # fromisoformat does not take.
        for fmt in _LOOSE_FORMS:
            try:
                return datetime.strptime(value.replace("T", " "), fmt)
            except ValueError:
                continue
        return None
    try:
        # A time with a zone is turned into this Mac's own time, which is what
        # the log is written in.
        return parsed.astimezone().replace(tzinfo=None) if parsed.tzinfo else parsed
    except (ValueError, OverflowError, OSError):
        return None


def _resolve_times(after: Optional[str], before: Optional[str], now: datetime):
    """Turn after/before into datetimes. Returns (after_dt, before_dt, notes,
    problem); a problem means the call is refused.

    A clock time with no date means today. One more than twelve hours ahead
    ("23:30" asked at ten past midnight) can only sensibly be last night's, and
    is taken as that and said so; one a little ahead is more likely a slip, and
    a start that has not happened yet would answer "nothing found" whatever the
    log holds, so it is refused.
    """
    notes: List[str] = []
    stamp = now.strftime("%Y-%m-%d %H:%M:%S")
    parsed: Dict[str, Optional[datetime]] = {}
    for label, value in (("after", after), ("before", before)):
        parsed[label] = None if value is None else _parse_time_param(value, now.date())
        if value is not None and parsed[label] is None:
            return None, None, notes, (f"Could not parse '{label}' value: '{short_label(value)}'. "
                                       f"Use {TIME_FORMS}.")

    def last_night(label: str, value: str) -> bool:
        ahead = parsed[label] - now
        if not _CLOCK_RE.match(value.strip()) or ahead <= timedelta(hours=12):
            return False
        parsed[label] -= timedelta(days=1)
        notes.append(f"'{label}' {value.strip()} is later than the time now ({stamp}), so it "
                     f"was read as yesterday's: {parsed[label].isoformat(sep=' ')}.")
        return True

    if parsed["after"] is not None and parsed["after"] > now:
        if not last_night("after", after):
            return None, None, notes, (
                f"'after' ({parsed['after'].isoformat(sep=' ')}) is later than the time now "
                f"({stamp}), so no entry could match. For the last ten minutes use "
                f"after='-10m'; for another day give the date as well.")
    if parsed["before"] is not None and parsed["before"] > now:
        from_today = parsed["after"] is not None and parsed["after"].date() >= now.date()
        if from_today or not last_night("before", before):
            notes.append(f"'before' is later than the time now ({stamp}), so the search ran "
                         f"up to now.")
    return parsed["after"], parsed["before"], notes, None


# How far back a filtered query looks when it is given no after/before.
_FILTER_DEFAULT_HOURS = 24

def _entry_filter(source, contains, level, hide=None):
    """Build the whole-entry predicate for the source/contains/level filters.
    hide, when given, blanks what the caller may not see: the filter tests the
    blanked text, so a guess at a hidden value never finds its line.

    Returns (predicate or None, problem or None). None for every filter means
    no predicate at all, so an unfiltered query keeps its old path.
    """
    for label, value in (("source", source), ("contains", contains), ("level", level)):
        if value is not None and (not isinstance(value, str) or not value.strip()):
            return None, f"{label} must be non-empty text"
    if level is not None and level.strip().lower() not in _LEVEL_WORDS:
        return None, f"level must be one of {sorted(_LEVEL_WORDS)}, got {level!r}"
    if source is None and contains is None and level is None:
        return None, None
    want_source = source.strip().lower() if source else None
    want_text   = contains.strip().lower() if contains else None
    level_re    = _LEVEL_WORDS[level.strip().lower()] if level else None

    def _match(entry: Dict[str, Any]) -> bool:
        kind = str(entry.get("TypeStr", ""))
        if level_re and not level_re.search(kind):
            return False
        if want_source and not text_filter.holds(kind, want_source, hide):
            return False
        return not want_text or text_filter.holds(str(entry.get("Message", "")), want_text, hide)

    return _match, None


# ── Reading a day's file from its end ────────────────────────────────────────

class _OutOfTime(Exception):
    """The read used up _READ_SECONDS."""


def _lines_newest_first(path: str) -> Iterator[bytes]:
    """The lines of a file, last one first, read a block at a time."""
    with open(path, "rb") as fh:
        pos = fh.seek(0, os.SEEK_END)
        pieces: List[bytes] = []          # the line being gathered, last piece first
        at_end = True
        while pos > 0:
            size = min(_READ_BLOCK, pos)
            pos -= size
            fh.seek(pos)
            parts = fh.read(size).split(b"\n")
            if len(parts) > 1:
                pieces.append(parts[-1])
                line = b"".join(reversed(pieces))
                if line or not at_end:    # nothing follows the file's last newline
                    yield line
                at_end = False
                yield from reversed(parts[1:-1])
                pieces = []
            pieces.append(parts[0])
        if pieces:
            yield b"".join(reversed(pieces))


def _entries_newest_first(path: str, check_time: Callable[[], None]
                          ) -> Iterator[Tuple[str, str, str, List[str]]]:
    """(time, source, first line, further lines) for each entry, newest first.
    Lines with no time of their own belong to the entry above them."""
    tail: List[str] = []
    for count, raw in enumerate(_lines_newest_first(path), start=1):
        if count % 1000 == 0:
            check_time()
        line = raw.decode("utf-8", errors="replace").rstrip("\r")
        m = _LOG_LINE_RE.match(line)
        if m is None:
            if len(tail) < _MAX_ENTRY_LINES:
                tail.append(line)
            continue
        yield m.group(1), m.group(2), m.group(3), tail[::-1]
        tail = []


def _dates(names: List[str]) -> str:
    """'2026-12-20 and 2026-12-21' from day-file names, oldest first."""
    days = sorted(n.split(" ")[0] for n in names)
    if len(days) > 4:
        return f"{len(days)} days from {days[0]} to {days[-1]}"
    return days[0] if len(days) == 1 else f"{', '.join(days[:-1])} and {days[-1]}"


def scan_problem(meta: Dict[str, Any]) -> Optional[str]:
    """Why a log read says nothing about its window, or None when at least one
    file was read. Every tool that reads the log asks this before it answers
    "nothing found"."""
    if meta.get("files_read") != [] or meta.get("nothing_logged_yet"):
        return None
    missing, unreadable = meta.get("files_missing"), meta.get("files_unreadable")
    if not missing and not unreadable:
        return None
    if meta.get("folder_missing"):
        why = "the Logs folder is not where Indigo says it is"
    else:
        reasons = []
        if unreadable:
            reasons.append(f"the log for {_dates(unreadable)} could not be read")
        if missing:
            reasons.append(f"there is no log file for {_dates(missing)}")
        why = " and ".join(reasons)
    return (f"The event log could not be searched: {why}. This does not mean that nothing "
            f"was logged.")


def _entry_format(show_timestamp: bool) -> str:
    return ("time<TAB>" if show_timestamp else "") + (
        "source<TAB>message, as in Indigo's log file; a source ending in Error or Warning "
        "gives the level")


def _entry_line(entry: Any, show_timestamp: bool) -> str:
    """One entry as one string."""
    if isinstance(entry, str):
        return entry
    line = f"{entry.get('TypeStr', '')}\t{entry.get('Message', '')}"
    if not show_timestamp:
        return line
    stamp = entry.get("TimeStamp", "")
    if isinstance(stamp, datetime):
        stamp = stamp.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
    return f"{stamp}\t{line}"


class LogQueryHandler(BaseToolHandler):
    """Handler for querying Indigo event log entries."""

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None
    ):
        super().__init__(tool_name="log_query", logger=logger)
        self.data_provider = data_provider

    # ── Time-range file reader ────────────────────────────────────────────────

    def _read_log_range(
        self,
        after_dt:   Optional[datetime],
        before_dt:  Optional[datetime],
        line_count: Optional[int],
        limit:      Any = "default",
        keep:       Optional[Callable[[Dict[str, Any]], bool]] = None,
        match:      Optional[Callable[[Dict[str, Any]], bool]] = None,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """Read log file(s) from disk and return entries in the time range.

        Entries are returned oldest first, as dicts matching the format from
        indigo.server.getEventLogList():
          {"TimeStamp": str, "TypeStr": str, "Message": str}

        The files are read newest first and from the end, and reading stops
        once the newest entries asked for are found, so a wide window costs no
        more than the answer needs.

        line_count is how many of the newest matching entries to return.

        limit is the ceiling line_count cannot exceed: _MAX_ENTRIES (read at
        call time) unless given, for the query_event_log tool, whose reply
        carries every entry. None means no ceiling. explain_device_changes needs the
        whole window — with the 2000 cap it saw only the newest day and a half
        whatever search_days said.

        keep, when given, decides per entry (on its first line) whether it is
        kept at all, so a caller that needs only some lines does not hold a
        fortnight of log in memory to find them.

        match, when given, decides on the WHOLE entry, continuation lines
        included, before anything is counted — so a traceback whose interesting
        line is the last one is still found, and the newest N are the newest N
        that match rather than N lines that then get filtered.

        Returns (entries, meta). ``meta`` reports the window, the files read,
        missing and unreadable, and whether older entries were left unread, so
        a caller can tell "nothing matched" from "could not look"; ask
        scan_problem(meta) before saying the first.
        """
        # Anchor on the END of the range, then derive the start. An absent
        # `before` means "up to now"; an absent `after` means "the _MAX_SPAN_DAYS
        # leading up to `before`" — NOT "from today", which used to invert the
        # window and silently return nothing whenever `before` was in the past.
        now        = _now()
        end_date   = min(before_dt or now, now).date()
        # By day number, held at 1: the calendar has no day before that.
        first_day  = date.fromordinal(max(1, end_date.toordinal() - (_MAX_SPAN_DAYS - 1)))
        start_date = after_dt.date() if after_dt else first_day

        span_clamped = False
        if (end_date - start_date).days > _MAX_SPAN_DAYS - 1:
            start_date   = first_day
            span_clamped = True

        read: List[str]        = []
        missing: List[str]     = []
        unreadable: List[str]  = []
        not_reached: List[str] = []
        meta = {
            "time_now":     now.strftime("%Y-%m-%d %H:%M:%S"),
            "scanned_from": start_date.isoformat(),
            "scanned_to":   end_date.isoformat(),
            "span_days":    (end_date - start_date).days + 1,
            "span_clamped": span_clamped,
            "files_read":   read,
            "files_missing": missing,
            "files_unreadable": unreadable,
        }
        if span_clamped:
            meta["span_note"] = (
                f"Range wider than the {_MAX_SPAN_DAYS}-day scan limit — searched the "
                f"{_MAX_SPAN_DAYS} days ending {end_date.isoformat()}. Narrow 'after'/"
                f"'before' to search an earlier window."
            )

        if limit == "default":
            limit = _MAX_ENTRIES
        cap = line_count if limit is None else min(line_count or limit, limit)

        # Entries come newest first; once one is this far before the window the
        # rest of its file is too. The two hours allow for the clocks going back.
        # The calendar's first hours have no two hours before them.
        floor     = after_dt and after_dt - min(timedelta(hours=2), after_dt - datetime.min)
        deadline  = _monotonic() + _READ_SECONDS
        root      = _log_root()
        newest_first: List[Dict[str, Any]] = []
        matched   = 0
        read_to: Optional[str] = None      # time of the oldest entry looked at
        stopped   = False

        def check_time() -> None:
            if _monotonic() > deadline:
                raise _OutOfTime()

        def take(path: str) -> None:
            nonlocal matched, read_to
            for ts_str, source, first, more in _entries_newest_first(path, check_time):
                try:
                    ts = datetime.fromisoformat(ts_str[:26])
                except ValueError:
                    continue
                read_to = ts_str
                if before_dt and ts >= before_dt:
                    continue
                if after_dt and ts < after_dt:
                    if ts < floor:
                        return
                    continue
                entry = {"TimeStamp": ts_str, "TypeStr": source, "Message": first}
                if keep is not None and not keep(entry):
                    continue
                if more:
                    entry["Message"] = "\n".join([first, *more])
                if match is not None and not match(entry):
                    continue
                matched += 1
                if (cap is None or len(newest_first) < cap
                        or (ts_str == newest_first[-1]["TimeStamp"]
                            and len(newest_first) < cap + _SAME_TIME_EXTRA)):
                    newest_first.append(entry)

        for back in range((end_date - start_date).days + 1):
            name = f"{(end_date - timedelta(days=back)).isoformat()} Events.txt"
            if stopped or (cap is not None and len(newest_first) >= cap):
                not_reached.append(name)
                continue
            try:
                take(os.path.join(root, name))
                read.append(name)
            except _OutOfTime:
                stopped = True
                read.append(name)
            except FileNotFoundError:
                missing.append(name)
            except OSError as exc:
                self.logger.warning(f"Could not read log file {name}: {exc}")
                unreadable.append(name)

        results = newest_first[::-1]
        meta["matched_before_limit"] = matched
        self._note_files(meta, root, now)
        if not_reached:
            meta["files_not_reached"] = not_reached
        if stopped:
            meta["stopped_early"] = True
        if stopped or not_reached or matched > len(results):
            meta["truncated"]    = True
            meta["oldest_entry"] = results[0]["TimeStamp"] if results else None
            if stopped:
                meta["read_back_to"] = read_to
                meta["truncated_note"] = (
                    f"Stopped after {_READ_SECONDS} seconds of reading, back to {read_to}: "
                    f"entries before that were not searched. Narrow 'after'/'before' to "
                    f"reach them.")
            else:
                least = "at least " if not_reached else ""
                meta["truncated_note"] = (
                    f"{len(results)} newest of {least}{matched} matching entries; for the "
                    f"earlier ones ask again with before='{meta['oldest_entry']}'.")
        return results, meta

    @staticmethod
    def _note_files(meta: Dict[str, Any], root: str, now: datetime) -> None:
        """Say in words which days of the window were not looked at."""
        missing, unreadable = meta["files_missing"], meta["files_unreadable"]
        if not missing and not unreadable:
            return
        today = f"{now.date().isoformat()} Events.txt"
        others = None
        try:
            others = any(n.endswith(" Events.txt") for n in os.listdir(root))
        except FileNotFoundError:
            meta["folder_missing"] = True
        except OSError:
            pass
        notes = []
        if missing:
            notes.append(f"There is no log file for {_dates(missing)}, so nothing is known of "
                         f"what was logged then.")
        if unreadable:
            notes.append(f"The log for {_dates(unreadable)} could not be read, so entries from "
                         f"then may be left out.")
        # The day's file is made by its first line, so in the first hour of a
        # day with nothing logged yet it is rightly not there.
        if missing == [today] and not unreadable and now.hour == 0 and others:
            meta["nothing_logged_yet"] = True
            notes = [f"The log file for {now.date().isoformat()} is not there yet: it is made "
                     f"with the day's first line."]
        meta["files_note"] = " ".join(notes)

    # ── Public tool method ────────────────────────────────────────────────────

    def query(
        self,
        line_count:     Optional[int]  = 20,
        show_timestamp: bool           = True,
        after:          Optional[str]  = None,
        before:         Optional[str]  = None,
        source:         Optional[str]  = None,
        contains:       Optional[str]  = None,
        level:          Optional[str]  = None,
    ) -> Dict[str, Any]:
        """Query Indigo event log entries.

        Without ``after``/``before``: returns the most recent ``line_count``
        entries from Indigo's in-memory log (same as before).

        With ``after`` and/or ``before``: reads from the on-disk log files and
        returns all entries in that window, capped at ``line_count``.

        TIME_FORMS lists the times ``after``/``before`` take. A start later than
        now is refused.

        Each entry is one string, laid out as in the log file, so its three
        field names are not sent with every line.

        Filters (any mix, all must hold; each ignores case):
          - source   — part of the entry's source, e.g. "Sigenergy" matches both
                       "Sigenergy Manager" and "Sigenergy Manager Error"
          - contains — text anywhere in the message, continuation lines included
          - level    — "errors" (sources naming Error) or "warnings" (Error or
                       Warning)
        A filter reads the log files, so with no after/before it searches the
        last 24 hours rather than the in-memory tail, which would filter only
        the newest line_count lines and find almost nothing.
        """
        params = {
            "line_count":     line_count,
            "show_timestamp": show_timestamp,
            "after":          after,
            "before":         before,
        }
        for key, value in (("source", source), ("contains", contains), ("level", level)):
            if value is not None:
                params[key] = value
        self.log_incoming_request("query", params)

        try:
            # A whole-number float (20.0) is what some clients send for a
            # "number" schema; it was refused as "not a positive integer".
            if isinstance(line_count, float) and line_count.is_integer():
                line_count = int(line_count)

            # Validate line_count for BOTH paths. This check used to sit inside
            # the default path only, so the range path took it raw: a string
            # raised TypeError in the comparison, and a zero or negative silently
            # disabled the cap on a scan that can cover fourteen days.
            if line_count is not None and (
                not isinstance(line_count, int) or isinstance(line_count, bool)
                or line_count <= 0
            ):
                self.log_tool_outcome("query", False, "Invalid line_count parameter")
                return {"error": "line_count must be a positive integer", "success": False}

            hide = text_filter.hider() if source or contains else None
            match, problem = _entry_filter(source, contains, level, hide)
            if problem:
                self.log_tool_outcome("query", False, problem)
                return {"error": problem, "success": False}
            default_window = None
            if match is not None and after is None and before is None:
                after = f"-{_FILTER_DEFAULT_HOURS}h"
                default_window = (f"last {_FILTER_DEFAULT_HOURS} hours (a filter with no "
                                  f"after/before searches the log files that far back)")

            # ── Time-range path: read from disk ───────────────────────────────
            if after is not None or before is not None:
                # _parse_time_param calls string methods, so a number or a list
                # here raised AttributeError from inside the parser rather than
                # returning the clean "could not parse" error below.
                for label, value in (("after", after), ("before", before)):
                    if value is not None and not isinstance(value, str):
                        return {
                            "error": (f"'{label}' must be a time string such as "
                                      f"'14:30:00' or '2026-08-09T14:30:00', "
                                      f"got {type(value).__name__}"),
                            "success": False,
                        }

                after_dt, before_dt, time_notes, problem = _resolve_times(
                    after, before, _now())
                if problem:
                    self.log_tool_outcome("query", False, problem)
                    return {"error": problem, "success": False}

                # An inverted range is a caller mistake, not an empty result —
                # say so rather than returning a confident "count": 0.
                if after_dt and before_dt and after_dt >= before_dt:
                    self.log_tool_outcome("query", False, "Inverted time range")
                    return {
                        "error": (
                            f"'after' ({after_dt.isoformat()}) is not earlier than "
                            f"'before' ({before_dt.isoformat()}) — the range is inverted "
                            f"or empty, so no entry could ever match."
                        ),
                        "success": False,
                    }

                entries, range_meta = self._read_log_range(after_dt, before_dt, line_count,
                                                           match=match)
                if default_window:
                    range_meta["window"] = default_window
                if after_dt:
                    range_meta["after"] = after_dt.isoformat(sep=" ")
                if before_dt:
                    range_meta["before"] = before_dt.isoformat(sep=" ")
                if time_notes:
                    range_meta["time_notes"] = time_notes
                problem = scan_problem(range_meta)
                if problem:
                    self.log_tool_outcome("query", False, problem)
                    return {"success": False, "error": problem, "range": range_meta}
                result = {
                    "success":      True,
                    "count":        len(entries),
                    "entry_format": _entry_format(show_timestamp),
                    "entries":      [_entry_line(e, show_timestamp) for e in entries],
                    "range":        range_meta,
                }
                self.log_tool_outcome(
                    "query", True,
                    f"Retrieved {len(entries)} log entries (file scan, "
                    f"{range_meta['span_days']}d from {range_meta['scanned_from']})"
                )
                return result

            # ── Default path: recent entries from Indigo in-memory log ────────
            # (line_count was validated above, for both paths.)
            self.debug_log(
                f"Querying event log: {line_count} entries, timestamps={show_timestamp}"
            )
            log_entries = self.data_provider.get_event_log_list(
                line_count=line_count,
                show_timestamp=show_timestamp,
            )
            result = {
                "success":      True,
                "count":        len(log_entries),
                "entry_format": _entry_format(show_timestamp),
                "entries":      [_entry_line(e, show_timestamp) for e in log_entries],
            }
            self.log_tool_outcome(
                "query", True, f"Retrieved {len(log_entries)} log entries",
                count=len(log_entries),
            )
            return result

        except Exception as e:
            return self.handle_exception(e, "querying event log")
