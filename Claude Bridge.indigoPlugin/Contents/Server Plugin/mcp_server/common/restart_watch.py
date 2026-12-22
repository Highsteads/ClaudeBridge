#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    restart_watch.py
# Description: Watch the event log across a plugin restart and say how it went.
# Author:      CliveS & Claude Opus 5.5
# Date:        24-09-2026
# Version:     1.0

"""
What a plugin logged while it restarted.

restart_plugin used to return "restart requested" and nothing else, so every
restart was followed by a status check and a log search to learn whether it
had come back and what it said on the way. This module remembers where the
day's log file ended when the restart was asked for, reads only what was
written after that, and picks out the lines that belong to the plugin:
Indigo's own "Stopping/Starting/Started plugin" lines, and everything the
plugin logged under its own name ("Sigenergy Manager", "Sigenergy Manager
Error"...).
"""

import os
import re
from datetime import date
from typing import Any, Dict, Iterable, List, Optional, Tuple, Union

from .log_levels import SOURCE_LEVELS

_LINE_RE = re.compile(r"^(\d{4}-\d{2}-\d{2} \d{2}:\d{2}:\d{2}\.\d+)\t([^\t]*)\t(.*)$")

# Indigo writes these under the "Application" source, naming the plugin as
# "<display name> <version>" in quotes. While it replaces a bundle it leaves
# out the quotes and the version: Stopping plugin Widget (pid 12). Its own
# Z-Wave and Virtual Devices plugins are called an interface instead.
_STEP_RE = re.compile(
    r'^(?P<step>Reloading|Loading|Upgrading|Stopping|Stopped|Starting|Started) (?:plugin|interface) '
    r'(?:"(?P<label>[^"]+)"|(?P<bare>.+?)(?= to newer version | \(pid \d+\)|$))')
# After a forced stop Indigo names the process and not the plugin.
_STOPPED_PID_RE = re.compile(r"^Stopped plugin process \(pid (\d+)\)")
# Names no plugin at all: which restart it answers is told by its place.
_IGNORED_RE = re.compile(r"^Plugin restart request ignored\b")
# Indigo's own lines for a start that came to nothing.
_FAILED_RE = re.compile(r"unexpectedly stopped|timeout waiting for plugin|"
                        r"failed to (?:start|load|initiali[sz]e)", re.I)
# One of those is only a start that is late: the plugin was seen to come up 40 s
# after Indigo had given up waiting for it.
_LATE_RE = re.compile(r"timeout waiting for plugin", re.I)
# What the plugin's own process logs when its __init__ or startup() raised.
# After a failed startup() Indigo has already logged "Started", still calls the
# plugin running and does not try again (measured on 2026.1), so this line is
# the only sign that it does nothing.
_STARTUP_ERROR_RE = re.compile(r"^Error in plugin execution (?:startup|InitializeMain)\b", re.I)
_PLACE_RE = re.compile(r'File "([^"]+)", line (\d+)')
_PID_RE = re.compile(r"\(pid (\d+)\)")
_QUOTED_RE = re.compile(r'(?:\b(plugin|interface) )?"([^"]+)"')
# The sources Indigo writes its own lines under. A plugin that watches others
# ("Watchdog Error") may use the very same words, of today or of last week.
_INDIGOS_OWN_RE = re.compile(
    r"^(?:Error|Warning|(?:Application|Indigo|Server|Interface)(?: Error| Failure| Warning)?)$")


def _what_was_raised(message: str) -> str:
    """The last line of a logged traceback, and the plugin's own line it came
    from. Indigo writes the word "type" where the kind of error belongs
    ("type: no port is set"), which says nothing, so it is left out."""
    lines = [line.strip() for line in message.splitlines() if line.strip()]
    if len(lines) < 2:
        return lines[0].rstrip(":")
    raised = re.sub(r"^type: (?=\S)", "", lines[-1])
    places = [found for found in map(_PLACE_RE.match, lines) if found]
    if not places:
        return raised
    own = [p for p in places if not p[1].startswith("/") or "/Server Plugin/" in p[1]]
    last = (own or places)[-1]
    return f"{raised} ({os.path.basename(last[1])}, line {last[2]})"


def _day_file(log_root: str, day: date) -> str:
    return os.path.join(log_root, f"{day.strftime('%Y-%m-%d')} Events.txt")


def log_position(log_root: str, today: Optional[date] = None) -> Tuple[date, int]:
    """Where today's log ends right now: (day, byte offset)."""
    day = today or date.today()
    try:
        return day, os.path.getsize(_day_file(log_root, day))
    except OSError:
        return day, 0


def read_since(log_root: str, position: Tuple[date, int],
               today: Optional[date] = None,
               not_read: Optional[List[str]] = None) -> List[Dict[str, str]]:
    """Every log entry written after `position`, continuation lines folded in.

    Crosses midnight: when the day has changed it reads the rest of the old
    file and then the new one from its start. A file that could not be read is
    added to `not_read`, and so are the files when none of them is there: a day
    with nothing logged yet has no file, but a restart always logs something.
    """
    start_day, offset = position
    now_day = today or date.today()
    files = [(_day_file(log_root, start_day), offset)]
    if now_day != start_day:
        files.append((_day_file(log_root, now_day), 0))
    entries: List[Dict[str, str]] = []
    unread: List[str] = []
    absent: List[str] = []
    for path, from_byte in files:
        try:
            with open(path, "rb") as fh:
                fh.seek(from_byte)
                text = fh.read().decode("utf-8", errors="replace")
        except OSError as exc:
            (absent if isinstance(exc, FileNotFoundError) else unread).append(
                os.path.basename(path))
            continue
        last: Optional[Dict[str, str]] = None
        for line in text.splitlines():
            m = _LINE_RE.match(line)
            if m:
                last = {"TimeStamp": m.group(1), "TypeStr": m.group(2),
                        "Message": m.group(3)}
                entries.append(last)
            elif last is not None:
                last["Message"] += "\n" + line
    if not_read is not None:
        not_read += unread + (absent if len(absent) == len(files) else [])
    return entries


# What Indigo appends to a plugin's name for its non-Info log lines, and how
# each counts. "Widget Requirements" is where its library install is logged.
_LEVEL_SUFFIXES = {"Error": "error", "Failure": "error", "Critical": "error",
                   "Warning": "warning", "Debug": ""}


def _one_or_many(value: Union[str, Iterable[str], None]) -> List[str]:
    items = [value] if isinstance(value, str) else list(value or ())
    return [i for i in items if i]


def _is_ours(label: str, names: List[str], labels: List[str]) -> bool:
    """Whether a "<name> <version>" label is this plugin's.

    Either it is exactly one of `labels`, the name and version pairs known to
    be this plugin's, or it is one of its names and a version with no space.
    "Widget Pro 2.0" is therefore not "Widget", while "Widget 1.1 beta" is
    recognised once its bundle has been read."""
    if label in labels or label in names:
        return True
    return any(label.startswith(n + " ") and " " not in label[len(n) + 1:] for n in names)


def _quoted_ours(message: str, names: List[str], labels: List[str]) -> bool:
    """Whether one of Indigo's own lines is about this plugin. The word plugin
    goes before the name in every such line, so a device or a trigger that has
    the plugin's name is not taken for it."""
    return any(word and _is_ours(quoted, names, labels)
               for word, quoted in _QUOTED_RE.findall(message))


def _level(source: str, names: List[str]) -> Optional[str]:
    """"error", "warning" or "" for a line under one of the plugin's own
    sources, None for a source that is not the plugin's."""
    for name in names:
        for base in (name, name + " Requirements"):
            if source == base:
                return ""
            if source.startswith(base + " ") and source[len(base) + 1:] in _LEVEL_SUFFIXES:
                return _LEVEL_SUFFIXES[source[len(base) + 1:]]
    return None


def summarise(entries: List[Dict[str, str]], names: Union[str, Iterable[str]],
              labels: Union[str, Iterable[str]] = ()) -> Dict[str, Any]:
    """What the log says became of one restart, read in order.

    `names` are the display names the plugin goes by (an update can change
    it), `labels` its known "<name> <version>" pairs. The reply holds:

      stage      where it has got to: "asked" (nothing logged yet), "stopping",
                 "stopped", "starting", "started" or "failed"
      ignored    Indigo refused the request, because an earlier restart was
                 still going on
      reason     Indigo's line for a failed start, "" when it logged none
      startup_error  the error its __init__ or startup() ended with, "" when
                 none. With "started" it is a plugin that is up and does nothing
      crashes    how often the plugin has died since it was started again, and
      last_crash Indigo's line for the last time. Indigo starts it again by
                 itself, so "started" with crashes is a plugin that keeps dying
      errors, warnings            logged since the plugin was started again
      errors_while_stopping, warnings_while_stopping   logged before that
      log        the plugin's own lines, each marked with its "level" and
                 whether it is one of Indigo's "step" lines
    """
    names, labels = _one_or_many(names), _one_or_many(labels)
    own: List[Dict[str, Any]] = []
    stage, version, reason, startup_error = "asked", None, "", ""
    ignored = reloading = start_seen = False
    # Where in `own` the new run begins: the first Starting after a stop. The
    # start Indigo makes by itself after a crash has no stop before it, and
    # does not move this, or the crash would be put down to the old run.
    new_run_from: Optional[int] = None
    stop_seen = dead = False
    crashes, last_crash = 0, ""
    pids = set()

    for entry in entries:
        source, message = entry.get("TypeStr", ""), entry.get("Message", "")
        level = _level(source, names)
        if level is not None:
            own.append({**entry, "level": level, "step": False})
            if level == "error" and _STARTUP_ERROR_RE.match(message):
                startup_error = _what_was_raised(message)
            continue

        # From here on it is one of Indigo's own lines, or somebody else's.
        if _IGNORED_RE.match(message):
            # The line names no plugin. It answers this request only while
            # nothing of this plugin's restart has been logged: later ones
            # belong to others (SQL Logger brings on several at a time).
            if not any(e["step"] for e in own):
                ignored = True
                own.append({**entry, "level": "warning", "step": True})
            continue
        stopped_pid = _STOPPED_PID_RE.match(message)
        step = _STEP_RE.match(message) if source.startswith("Application") else None
        ours = (stopped_pid.group(1) in pids if stopped_pid
                else _is_ours((step.group("label") or step.group("bare")).strip(), names, labels)
                if step else bool(_INDIGOS_OWN_RE.match(source))
                and _quoted_ours(message, names, labels))
        if not ours:
            continue
        level = next((word for key, word in (("errors", "error"), ("warnings", "warning"))
                      if SOURCE_LEVELS[key].search(source)), "")
        failed = not step and level == "error" and _FAILED_RE.search(message)
        own.append({**entry, "level": level, "step": bool(step or stopped_pid or failed)})
        pids.update(_PID_RE.findall(message))

        if failed:
            # A process that dies while it is being stopped is the old run's
            # end, and Indigo starts the plugin again by itself.
            if stage in ("stopping", "stopped"):
                stage, reason = "stopped", ""
                continue
            stage, reason = "failed", message.strip()
            if not dead and not _LATE_RE.search(message):
                dead = True
                if new_run_from is not None:
                    crashes, last_crash = crashes + 1, reason
            continue
        if stopped_pid:
            word = "Stopped"
        elif step:
            word = step.group("step")
        else:
            continue
        if word in ("Reloading", "Loading", "Upgrading", "Stopping"):
            # A restart that began after the ignored line is one that worked,
            # so that line was about somebody else's.
            if ignored:
                ignored = False
                own = [e for e in own if not _IGNORED_RE.match(e["Message"])]
        if word in ("Reloading", "Loading", "Upgrading"):
            reloading, start_seen = True, False
            # Loading comes after the old one has gone, on the way to Starting.
            # After a crash there is nothing left to stop.
            stage = "stopped" if word == "Loading" or dead else "stopping"
            reason, version = "", None
        elif word in ("Stopping", "Stopped"):
            stop_seen = True
            if start_seen and not reloading:
                stage, version, reason = "failed", None, startup_error
            else:
                stage = "stopping" if word == "Stopping" else "stopped"
        elif word == "Starting":
            stage, reason, version, startup_error = "starting", "", None, ""
            start_seen, reloading = True, False
            if new_run_from is None or stop_seen:
                new_run_from, crashes, last_crash = len(own) - 1, 0, ""
            stop_seen = dead = False
        elif word == "Started":
            stage, reason = "started", ""
            start_seen, reloading = True, False
            version = _version_of((step.group("label") or step.group("bare")).strip(), names)

    if new_run_from is None and stage in ("stopping", "stopped"):
        new_run_from = len(own)             # the new run has not begun
    old, new = own[:new_run_from or 0], own[new_run_from or 0:]

    def count(lines, level):
        return sum(1 for e in lines if e["level"] == level and not _IGNORED_RE.match(e["Message"]))

    return {
        "stage":    stage,
        "started":  stage == "started",
        "ignored":  ignored,
        "reason":   reason,
        "startup_error": startup_error[:300],
        "version":  version,
        "crashes":    crashes,
        "last_crash": last_crash,
        "errors":   count(new, "error"),
        "warnings": count(new, "warning"),
        "errors_while_stopping":   count(old, "error"),
        "warnings_while_stopping": count(old, "warning"),
        "log":      own,
    }


def _version_of(label: str, names: List[str]) -> Optional[str]:
    for name in sorted(names, key=len, reverse=True):
        if label.startswith(name + " "):
            return label[len(name) + 1:].strip() or None
    return None


# The most error and warning lines a restart reply carries, and the most of
# one line: a plugin that logs hundreds while it starts must not fill it.
PROBLEM_LINES_MAX = 40
LINE_CHARS_MAX = 1500


def lines_that_matter(own: List[Dict[str, Any]]) -> Dict[str, Any]:
    """Every error and warning line, with Indigo's step lines round them, in
    the order they were logged. What was left out is counted, never silent."""
    problems = [i for i, e in enumerate(own) if e["level"]]
    if len(problems) > PROBLEM_LINES_MAX:
        half = PROBLEM_LINES_MAX // 2
        kept = set(problems[:half] + problems[-half:])
    else:
        kept = set(problems)
    left_out = len(problems) - len(kept)
    kept |= {i for i, e in enumerate(own) if e["step"]}
    lines = []
    for i in sorted(kept):
        text = own[i]["Message"]
        if len(text) > LINE_CHARS_MAX:
            # Both ends: a traceback names the error on its last line.
            text = (f"{text[:LINE_CHARS_MAX // 3]}\n[... {len(text) - LINE_CHARS_MAX} "
                    f"characters left out ...]\n{text[-(LINE_CHARS_MAX * 2 // 3):]}")
        lines.append({"TimeStamp": own[i]["TimeStamp"], "TypeStr": own[i]["TypeStr"],
                      "Message": text})
    out: Dict[str, Any] = {"log": lines}
    if len(lines) < len(own):
        out["log_lines_left_out"] = len(own) - len(lines)
        if left_out:
            out["errors_and_warnings_left_out"] = left_out
    return out
