#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    change_log.py
# Description: A permanent record of every change made through Claude Bridge:
#              which key, which tool, the arguments with secrets blanked, what
#              happened, and the Python or script it ran.
# Author:      CliveS & Claude Opus 5.5
# Date:        25-09-2026
# Version:     1.0

"""
The change log (3.4.0).

Every tools/call that needs the write or admin scope is recorded, whether it
worked, failed or was refused, one JSON object per line in a file per month.
"Refused" covers the scope check, the delete gate, the confirm step, arguments
that could not be used (missing, null, unknown or of the wrong type) and the
rate limit (once per key and tool a minute, so a flood is one line). Not
recorded: a call to a tool that does not exist, and a request sent without an
id, which is refused before it is read as a call:

    <Indigo>/Preferences/Plugins/com.clives.indigoplugin.claudebridge/
        change-log/changes-2026-09.jsonl

Nothing ever deletes these files. They are made readable by this Mac user only
(0600, folder 0700), because the arguments include the Python Claude ran.

What goes in an entry, and what never does:

  - the key's NAME from scopes.json ("default" without one), never the key;
  - the tool and its arguments. An argument whose name marks a credential
    (pin, password, token, key...) is replaced outright; every other string
    has each known secret value blanked, the same values the error redaction
    uses (IndigoSecrets.py, Indigo's API keys, the plugin's credential prefs);
  - the outcome: ok, failed, refused or running, and for a failure or refusal
    its first 500 characters, redacted the same way;
  - what the call was about to change, looked up just before it (`object`):
    its kind, id and name, and under `was` a variable's old value or the state
    the call sets (change_record.py), redacted the same way;
  - never the tool's reply. A reply can hold anything, and what changed is in
    the arguments and the object.

If the secret values cannot be read, the arguments are withheld from that entry
rather than written unredacted.

Writing happens on a thread of its own. tools/call runs on the web server's
single request thread, and a disk write there makes every page wait for it.
The queue is bounded; a burst beyond it is counted, logged once, and the count
recorded in the next entry, so a gap in the log is never silent. An entry that
cannot be written (folder unwritable, disk full) is counted the same way: a
WARNING once per run of failures, the count in the next entry that is written,
and the running totals in /health for an admin key.

A key without admin scope reading the log through the change_log tool gets
admin calls without their arguments, object or error text (withhold_admin_args).
"""

import json
import os
import queue
import re
import threading
import time
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from ..common.device_props import is_token_count, mask_text
from ..common.json_encoder import finite_only
from ..common.text_safety import whole_text
from .egress_guard import display_url
from .secret_redactor import SecretRedactor, is_credential_name

FILE_PREFIX = "changes-"
FILE_SUFFIX = ".jsonl"
# The months this log writes. Any other changes-*.jsonl in the folder (a copy
# somebody kept) is not part of it: it would be read as extra entries, or
# sorted as the newest month.
_MONTH_FILE_RE = re.compile(r"^changes-\d{4}-(?:0[1-9]|1[0-2])\.jsonl$")
MAX_STRING_CHARS = 64 * 1024        # a whole script or block of Python fits
MAX_ERROR_CHARS = 500
QUEUE_MAX = 2000
REDACTED_ARG = "[redacted: credential]"
# Reading is bounded: it runs on the web server's request thread. A search
# that finds too few matches stops after this many lines or files and says so.
MAX_LINES_SCANNED = 20_000
# How far out of time order the file may be before a `since` search stops.
SINCE_SLACK_SECONDS = 60
MAX_FILES_SCANNED = 24
ADMIN_ARGS_WITHHELD = ("left out: this was an admin call, and its arguments and error text "
                       "need an admin key to read")

# execute_indigo_python / run_script called with only a job_id collect an
# earlier run's result; they change nothing, and a client may ask many times.
COLLECT_ONLY_ARGS = frozenset({"job_id", "wait_seconds"})
JOB_TOOLS = frozenset({"execute_indigo_python", "run_script"})


def is_change(required_scope: str) -> bool:
    """A call is a change when it needs more than the read scope."""
    return required_scope in ("write", "admin")


def is_collect_only(tool: str, args: Dict[str, Any]) -> bool:
    return tool in JOB_TOOLS and bool(args) and set(args) <= COLLECT_ONLY_ARGS


def _cap(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[:limit] + f"... [{len(text) - limit} more characters not kept]"


# Arguments whose name reads as a credential and which are not one.
_NOT_CREDENTIALS = {"execute_indigo_python": frozenset({"code"})}


def redact_args(args: Any, values: Dict[str, str], name: str = "", tool: str = "") -> Any:
    """Arguments as they are kept: a credential-named argument replaced (a lock
    code included), every other string with the credentials inside it and the
    known secret values blanked, a number that is one of those as well, long
    strings capped. Names are judged by the wide rule, because nothing ever
    deletes the log. `tool` is given for a call's own arguments, so that the
    Python it ran is kept."""
    if name and is_credential_name(name) and not is_token_count(name, args) \
            and args not in (None, "", [], {}):
        return REDACTED_ARG
    if name == "webhook_url" and isinstance(args, str):
        # The path of a Slack/Discord/IFTTT hook is its credential.
        return display_url(args)
    if isinstance(args, str):
        args = mask_text(args, is_credential_name)
        return _cap(SecretRedactor.redact_text(args, values), MAX_STRING_CHARS)
    if isinstance(args, dict):
        kept = _NOT_CREDENTIALS.get(tool, frozenset())
        return {SecretRedactor.redact_text(str(k), values):
                redact_args(v, values, "" if k in kept else str(k))
                for k, v in args.items()}
    if isinstance(args, (list, tuple)):
        return [redact_args(v, values) for v in args]
    if isinstance(args, bool) or args is None:
        return args
    if isinstance(args, (int, float)):
        return SecretRedactor.redact_number(args, values)
    return _cap(SecretRedactor.redact_text(str(args), values), MAX_STRING_CHARS)


class ChangeLog:
    """Append-only, month-per-file record of changes. record() never blocks
    and never raises; the writer thread does the redaction and the disk."""

    def __init__(self, folder: str, secret_values: Callable[[], Dict[str, str]],
                 logger=None, clock: Callable[[], float] = time.time):
        self.folder = folder
        self._secret_values = secret_values
        self._logger = logger
        self._clock = clock
        self._queue: "queue.Queue[Optional[Dict[str, Any]]]" = queue.Queue(maxsize=QUEUE_MAX)
        self._dropped = 0
        self._drop_warned = False
        self._write_warned = False
        self._unwritten = 0                  # entries that failed to write, not yet reported
        self._write_failures_total = 0
        self._last_write_error: Optional[str] = None
        self._last_write_failure: Optional[float] = None
        self._lock = threading.Lock()
        # What came back "running" and has not ended: job_id -> (key name, tool).
        self._job_keys: Dict[str, Tuple[str, str]] = {}
        # A job that finished before its "running" entry was recorded (the
        # finish listener fires on the job's thread, which can win the race).
        self._early_finish: Dict[str, Dict[str, Any]] = {}
        self._thread = threading.Thread(target=self._run, daemon=True, name="ChangeLogWriter")
        self._thread.start()

    # ── recording (any thread) ─────────────────────────────────────────────
    def record(self, *, key: str, tool: str, args: Optional[Dict[str, Any]],
               outcome: str, duration_ms: Optional[int] = None,
               error: Optional[str] = None, job_id: Optional[str] = None,
               scope: Optional[str] = None,
               about: Optional[Dict[str, Any]] = None) -> None:
        """Queue one entry. The arguments are copied now (the caller's dict
        may change) and redacted on the writer thread. `about` is what the
        call changed, as it was before (change_record.before_call)."""
        entry: Dict[str, Any] = {
            "ts":      self._clock(),
            "key":     key or "anonymous",
            "tool":    tool,
            "outcome": outcome,
        }
        if scope:
            entry["scope"] = scope
        if args is not None:
            try:
                entry["args"] = json.loads(json.dumps(args, default=str))
            except Exception:
                entry["args"] = {"unreadable": str(type(args).__name__)}
        if about:
            entry["object"] = dict(about)
        if duration_ms is not None:
            entry["duration_ms"] = int(duration_ms)
        if error:
            entry["error"] = str(error)
        early = None
        if job_id:
            entry["job_id"] = str(job_id)
            with self._lock:
                early = self._early_finish.pop(str(job_id), None)
                if early is None:
                    self._job_keys[str(job_id)] = (entry["key"], tool)
                    _trim(self._job_keys)
        self._put(entry)
        if early is not None:
            early["key"] = entry["key"]
            self._put(early)

    def record_job_finished(self, *, tool: str, job_id: str, ok: bool,
                            error: Optional[str] = None,
                            seconds: Optional[float] = None) -> None:
        """A background run has finished. Recorded only for a run whose call
        came back "running": one that finished inside its call already has its
        outcome in that call's entry. A finish that beats its own "running"
        entry is held until that entry arrives."""
        entry: Dict[str, Any] = {"ts": self._clock(), "key": "", "tool": tool,
                                 "outcome": "ok" if ok else "failed",
                                 "job_id": str(job_id), "event": "job finished"}
        if seconds is not None:
            entry["duration_ms"] = int(seconds * 1000)
        if error:
            entry["error"] = str(error)
        with self._lock:
            going = self._job_keys.pop(str(job_id), None)
            if going is None:
                self._early_finish[str(job_id)] = entry
                _trim(self._early_finish)
                return
        entry["key"] = going[0]
        self._put(entry)

    def _end_what_is_still_going(self) -> None:
        """The last entry for each call that outlasts Claude Bridge, such as
        another plugin's action: its end can no longer be seen from here."""
        with self._lock:
            going, self._job_keys = self._job_keys, {}
        for job_id, (key, tool) in going.items():
            self._put({"ts": self._clock(), "key": key, "tool": tool, "outcome": "failed",
                       "job_id": job_id, "event": "job finished",
                       "error": "Claude Bridge stopped before this ended, so how it ended is "
                                "not known; it may have been carried out"})

    def _put(self, entry: Dict[str, Any]) -> None:
        try:
            self._queue.put_nowait(entry)
        except queue.Full:
            with self._lock:
                self._dropped += 1
                warn = not self._drop_warned
                self._drop_warned = True
            if warn and self._logger:
                self._logger.warning("Change log: more changes arrived than could be written; "
                                     "the next entry records how many were missed")

    # ── writing (writer thread) ────────────────────────────────────────────
    def _run(self) -> None:
        while True:
            entry = self._queue.get()
            try:
                if entry is None:
                    return
                out, missed, unwritten = self._finish(entry)
                self._write(out)
                # Only now are the counts it carried reported: a failed write
                # leaves them for the next entry instead of losing them.
                with self._lock:
                    self._dropped -= missed
                    self._unwritten -= unwritten
                    if missed:
                        self._drop_warned = False
                self._write_warned = False
            except Exception as exc:            # noqa: BLE001 — the writer must not die
                with self._lock:
                    self._unwritten += 1
                    self._write_failures_total += 1
                    self._last_write_error = f"{type(exc).__name__}: {exc}"
                    self._last_write_failure = self._clock()
                if not self._write_warned and self._logger:
                    self._logger.warning(f"Change log: could not write an entry ({exc}); "
                                         f"it is counted, and the next entry written says "
                                         f"how many were lost")
                self._write_warned = True
            finally:
                self._queue.task_done()

    def stats(self) -> Dict[str, Any]:
        """For /health (admin only): whether the log is keeping up."""
        with self._lock:
            out: Dict[str, Any] = {
                "folder": self.folder,
                "write_failures_total": self._write_failures_total,
                "lost_not_yet_reported": self._unwritten + self._dropped,
            }
            if self._last_write_error:
                out["last_write_error"] = self._last_write_error
                out["last_write_failure"] = datetime.fromtimestamp(
                    self._last_write_failure).astimezone().isoformat(timespec="seconds")
        return out

    def _finish(self, entry: Dict[str, Any]):
        """Redact, stamp and cap one entry just before it is written. Returns
        the entry and the two counts it reports (queue overflow, failed
        writes), which _run clears only once the entry is on disk."""
        entry = dict(entry)
        with self._lock:
            missed, unwritten = self._dropped, self._unwritten
        try:
            values = self._secret_values() or {}
            if "args" in entry:
                entry["args"] = redact_args(entry["args"], values,
                                            tool=str(entry.get("tool", "")))
            if "object" in entry:
                entry["object"] = redact_args(entry["object"], values)
            if "error" in entry:
                entry["error"] = _cap(SecretRedactor.redact_text(mask_text(entry["error"]), values),
                                      MAX_ERROR_CHARS)
        except Exception as exc:                # noqa: BLE001 — fail closed
            entry.pop("args", None)
            entry.pop("object", None)
            if "error" in entry:
                entry["error"] = "[withheld: the secret values could not be read]"
            entry["args_withheld"] = f"the secret values could not be read ({type(exc).__name__})"
        ts = entry.pop("ts")
        out = {"time": datetime.fromtimestamp(ts).astimezone().isoformat(timespec="seconds")}
        out.update(entry)
        if missed:
            out["missed_before_this"] = missed
        if unwritten:
            out["not_written_before_this"] = unwritten
        return out, missed, unwritten

    def _path_for(self, when: datetime) -> str:
        return os.path.join(self.folder, f"{FILE_PREFIX}{when:%Y-%m}{FILE_SUFFIX}")

    def _write(self, out: Dict[str, Any]) -> None:
        os.makedirs(self.folder, mode=0o700, exist_ok=True)
        path = self._path_for(datetime.fromisoformat(out["time"]))
        data = _line_for(out)
        fd = os.open(path, os.O_RDWR | os.O_CREAT | os.O_APPEND, 0o600)
        try:
            # A line cut off part-way (a full disk, a power cut) has no line
            # end, and this entry would join it and be unreadable with it. End
            # that line first. Nothing already in the file is ever removed.
            size = os.fstat(fd).st_size
            if size and os.pread(fd, 1, size - 1) != b"\n":
                data = b"\n" + data
            while data:                       # a short write (disk nearly full) is finished
                written = os.write(fd, data)
                if written <= 0:
                    raise OSError("the change log file took no bytes")
                data = data[written:]
        finally:
            os.close(fd)

    def flush(self, timeout: float = 5.0) -> bool:
        """Wait until everything queued so far is on disk (tests, shutdown).
        False if the writer did not catch up in time."""
        deadline = time.monotonic() + timeout
        while self._queue.unfinished_tasks:
            if time.monotonic() > deadline:
                return False
            time.sleep(0.005)
        return True

    def stop(self, timeout: float = 2.0) -> None:
        """Write what is queued, and an end for whatever is still going, then
        stop the writer."""
        self._end_what_is_still_going()
        try:
            self._queue.put(None, timeout=timeout)
        except queue.Full:
            return
        self._thread.join(timeout)

    # ── reading ────────────────────────────────────────────────────────────
    def files(self) -> List[str]:
        """The log's own monthly files, oldest first."""
        return [os.path.join(self.folder, n) for n in self._names() if _MONTH_FILE_RE.match(n)]

    def files_passed_over(self) -> List[str]:
        """Names of other changes-*.jsonl files in the folder, which are not read."""
        return [n for n in self._names() if not _MONTH_FILE_RE.match(n)]

    def _names(self) -> List[str]:
        try:
            return sorted(n for n in os.listdir(self.folder)
                          if n.startswith(FILE_PREFIX) and n.endswith(FILE_SUFFIX))
        except OSError:
            return []

    def read(self, *, limit: int = 20, since: Optional[str] = None,
             tool: Optional[str] = None, key: Optional[str] = None,
             outcome: Optional[str] = None, until: Optional[str] = None,
             keep: Optional[Callable[[Dict[str, Any]], bool]] = None) -> Dict[str, Any]:
        """One page of the log (see _search), and under files_not_read the
        names of any other changes-*.jsonl files in the folder."""
        found = self._search(limit=limit, since=since, tool=tool, key=key, outcome=outcome,
                             until=until, keep=keep)
        others = self.files_passed_over()
        if others:
            found["files_not_read"] = others
        return found

    def _search(self, *, limit: int, since: Optional[str], tool: Optional[str],
                key: Optional[str], outcome: Optional[str], until: Optional[str],
                keep: Optional[Callable[[Dict[str, Any]], bool]]) -> Dict[str, Any]:
        """Newest first. `since` is a date or date-time in ISO form; the
        filters match exactly, ignoring case. Reads files newest first and
        stops as soon as it has `limit` matches, or after MAX_LINES_SCANNED
        lines or MAX_FILES_SCANNED files, when `scan_limit_reached` is set:
        it runs on the web server's request thread. `read_back_to` then gives the
        time of the oldest entry it reached.

        until and keep are for this plugin's own use, by the search for what
        changed a device: leave out entries newer than `until`, and those that
        `keep` turns down, so that one read covers a busy stretch of time."""
        limit = max(1, min(int(limit), MAX_LINES_SCANNED if keep else 500))
        since_dt = _parse_since(since)
        until_dt = _parse_since(until)
        # Files are named by LOCAL month, so compare in local time: an
        # offset ahead of local time would otherwise skip last month's file.
        since_month = None
        if since_dt is not None:
            local = since_dt.astimezone()
            since_month = (local.year, local.month)
        want_tool = (tool or "").lower() or None
        want_key = (key or "").lower() or None
        want_outcome = (outcome or "").lower() or None
        found: List[Dict[str, Any]] = []
        skipped = 0
        scanned = 0
        reached = None

        def _stop() -> Dict[str, Any]:
            return {"entries": found, "more": False, "unreadable_lines": skipped,
                    "scan_limit_reached": True, "lines_scanned": scanned,
                    "read_back_to": reached}

        for files_read, path in enumerate(reversed(self.files())):
            if since_month is not None and _month_of(path) < since_month:
                break
            if files_read >= MAX_FILES_SCANNED:
                return _stop()
            for entry in _read_lines_newest_first(path):
                if scanned >= MAX_LINES_SCANNED:
                    return _stop()
                scanned += 1
                if entry is None:
                    skipped += 1
                    continue
                reached = entry.get("time") or reached
                if until_dt is not None and _entry_time(entry) > until_dt:
                    continue
                if since_dt is not None and _entry_time(entry) < since_dt:
                    # Entries are written in close to time order and read
                    # newest first, but not strictly: a background job's held
                    # "finished" entry can be written after a newer one, and
                    # two threads can cross at a second boundary. So an older
                    # entry is skipped, and the search stops only at one more
                    # than SINCE_SLACK_SECONDS older than `since`. Stopping
                    # there, not reading on to the line cap, keeps a `since`
                    # search from reporting scan_limit_reached when no older
                    # match can exist.
                    if _has_time(entry) and \
                            _entry_time(entry) < since_dt - timedelta(seconds=SINCE_SLACK_SECONDS):
                        return {"entries": found, "more": False, "unreadable_lines": skipped}
                    continue
                if want_tool and str(entry.get("tool", "")).lower() != want_tool:
                    continue
                if want_key and str(entry.get("key", "")).lower() != want_key:
                    continue
                if want_outcome and str(entry.get("outcome", "")).lower() != want_outcome:
                    continue
                if keep is not None and not keep(entry):
                    continue
                if len(found) == limit:         # one past the page: there is more
                    return {"entries": found, "more": True, "unreadable_lines": skipped}
                found.append(entry)
        return {"entries": found, "more": False, "unreadable_lines": skipped}


def _line_for(out: Dict[str, Any]) -> bytes:
    """One entry as the line that is written. An entry that cannot be turned
    into JSON is cut down to when, whose key, which tool and how it ended: a
    change is never left out because of what its arguments held."""
    try:
        text = json.dumps(out, ensure_ascii=False, default=str)
    except Exception as exc:                    # noqa: BLE001 - whatever it held
        short = {k: str(out.get(k, "?")) for k in ("time", "key", "tool", "outcome")}
        for k in ("missed_before_this", "not_written_before_this"):
            if k in out:
                short[k] = int(out[k])
        short["cut_down"] = (f"the rest of this entry could not be written "
                             f"({type(exc).__name__})")
        text = json.dumps(short, ensure_ascii=False)
    # Half a character has no UTF-8 form; the rest of the entry is still good.
    return (whole_text(text) + "\n").encode("utf-8", "replace")


def _trim(d: Dict[str, Any], most: int = 200) -> None:
    """Keep a bookkeeping dict bounded: drop the oldest half past `most`."""
    if len(d) > most:
        for old in list(d)[:most // 2]:
            d.pop(old, None)


READ_BLOCK = 64 * 1024


def _read_lines_newest_first(path: str) -> Iterable[Optional[Dict[str, Any]]]:
    """Each entry of one file, newest first, read from the end of the file in
    blocks and parsed only as it is reached, so a search that stops early (at
    `limit`, at `since` or at the line cap) reads only what it used, however
    large the month's file. None for a line that is not a JSON object."""
    try:
        fh = open(path, "rb")
    except OSError:
        return
    with fh:
        try:
            pos = fh.seek(0, os.SEEK_END)
        except OSError:
            return
        tail = b""
        while pos > 0:
            step = min(READ_BLOCK, pos)
            pos -= step
            try:
                fh.seek(pos)
                block = fh.read(step)
            except OSError:
                return
            parts = (block + tail).split(b"\n")
            tail = parts[0]                 # may be the end of an earlier line
            for raw in reversed(parts[1:]):
                parsed = _parse_line(raw)
                if parsed is not _BLANK:
                    yield parsed
        parsed = _parse_line(tail)
        if parsed is not _BLANK:
            yield parsed


_BLANK = object()


def _parse_line(raw: bytes):
    line = raw.strip()
    if not line:
        return _BLANK
    try:
        obj = json.loads(line.decode("utf-8"))
    except (ValueError, UnicodeDecodeError):
        return None
    return obj if isinstance(obj, dict) else None


def _is_admin_entry(entry: Dict[str, Any]) -> bool:
    """Whether an entry records an admin call: its stored scope, or for an
    entry without one (a background job's finish), the tool's own scope.
    An unknown tool counts as admin, failing closed."""
    scope = entry.get("scope")
    if scope:
        return scope == "admin"
    from .scope_manager import required_scope_for
    args = entry.get("args") if isinstance(entry.get("args"), dict) else None
    return required_scope_for(str(entry.get("tool", "")), args) == "admin"


def withhold_admin_args(result: Any) -> str:
    """The change_log tool's reply for a caller without admin: entries for
    admin calls keep their time, key name, tool, outcome and duration, and
    lose their arguments, what they changed and error text. Fails closed: a
    reply that cannot be read is replaced by a refusal."""
    try:
        obj = json.loads(result) if isinstance(result, str) else result
    except (TypeError, ValueError):
        obj = None
    if not isinstance(obj, dict):
        return json.dumps({"success": False, "error": "the change log reply could not be "
                                                      "checked, so it is withheld"})
    for entry in obj.get("entries") or ():
        if isinstance(entry, dict) and _is_admin_entry(entry):
            had = [k for k in ("args", "object", "error", "args_withheld") if k in entry]
            for k in had:
                entry.pop(k, None)
            if had:
                entry["args_withheld"] = ADMIN_ARGS_WITHHELD
    return whole_text(json.dumps(finite_only(obj), ensure_ascii=False, default=str))


def _month_of(path: str):
    stem = os.path.basename(path)[len(FILE_PREFIX):-len(FILE_SUFFIX)]
    try:
        y, m = stem.split("-")
        return int(y), int(m)
    except ValueError:
        return (0, 0)


def _parse_since(since: Optional[str]) -> Optional[datetime]:
    if not since:
        return None
    try:
        dt = datetime.fromisoformat(str(since).strip())
    except ValueError:
        raise ValueError(f"since must be a date like 2026-09-25 or 2026-09-25T14:30, got {since!r}")
    return dt.astimezone() if dt.tzinfo is None else dt


def _has_time(entry: Dict[str, Any]) -> bool:
    try:
        datetime.fromisoformat(str(entry.get("time")))
        return True
    except ValueError:
        return False


def _entry_time(entry: Dict[str, Any]) -> datetime:
    try:
        dt = datetime.fromisoformat(str(entry.get("time")))
        return dt if dt.tzinfo else dt.astimezone()
    except ValueError:
        return datetime.min.replace(tzinfo=datetime.now().astimezone().tzinfo)


def summarise(entries: Iterable[Dict[str, Any]], max_chars: int = 200) -> List[Dict[str, Any]]:
    """Entries with every argument string cut to max_chars, for a short view."""
    def cut(v):
        if isinstance(v, str):
            return v if len(v) <= max_chars else v[:max_chars] + f"... [{len(v) - max_chars} more]"
        if isinstance(v, dict):
            return {k: cut(x) for k, x in v.items()}
        if isinstance(v, list):
            return [cut(x) for x in v]
        return v
    return [cut(dict(e)) for e in entries]


_OUTCOME_WORDS = {"ok": "done", "failed": "failed", "refused": "refused",
                  "running": "started in the background",
                  "awaiting confirmation": "held for the confirm step"}


def describe(entry: Dict[str, Any]) -> str:
    """One entry as a line a person can read, for the menu item."""
    try:
        when = datetime.fromisoformat(str(entry.get("time"))).strftime("%d %b %H:%M:%S")
    except ValueError:
        when = str(entry.get("time", "?"))
    args = entry.get("args") if isinstance(entry.get("args"), dict) else {}
    what = str(entry.get("tool", "?"))
    if entry.get("event") == "job finished":
        what += " (background job finished)"
    elif args.get("action"):
        what += f" {args['action']}"
    about = entry.get("object") if isinstance(entry.get("object"), dict) else {}
    if about.get("name"):
        name = " ".join(str(about["name"]).split())
        what += f" on {about.get('kind', 'object')} '{name[:60]}{'...' if len(name) > 60 else ''}'"
    outcome = str(entry.get("outcome", "?"))
    line = f"{when}  key '{entry.get('key', '?')}'  {what}: {_OUTCOME_WORDS.get(outcome, outcome)}"
    if entry.get("job_id"):
        line += f" (job {entry['job_id']})"
    if entry.get("duration_ms") is not None and outcome != "running":
        line += f" in {entry['duration_ms'] / 1000:.1f} s"
    if entry.get("error"):
        err = " ".join(str(entry["error"]).splitlines())
        line += f" - {err[:120]}{'...' if len(err) > 120 else ''}"
    return line
