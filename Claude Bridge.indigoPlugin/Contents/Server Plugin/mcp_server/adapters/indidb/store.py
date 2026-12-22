"""
Cached, read-only access to the parsed .indiDb automation structures.

The Indigo server rewrites the database file within minutes of any change,
so a parse is cached on (mtime, size) and refreshed lazily. A failed parse
(torn mid-rewrite read) keeps the last good snapshot; the next access
retries. os.stat checks are throttled so bursts of tool calls don't hammer
the filesystem.
"""

import datetime
import logging
import os
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .parser import ParsedDb, parse_indidb
from .reverse_index import build_reverse_index

_KIND_TO_ATTR = {
    "trigger":      "triggers",
    "schedule":     "schedules",
    "action_group": "action_groups",
}

# A file that failed to parse is retried after these many seconds, by how many
# times this same file (path, mtime and size) has failed so far. A torn read
# mid-rewrite deserves a quick second look; a file that fails the same way
# three times is not torn, it is something the parser cannot read, and
# re-parsing it every 2 s was wasted work with nothing said about it.
_FAILED_RETRY_SECONDS = {1: 2.0, 2: 30.0}
_FAILED_RETRY_SECONDS_AFTER_WARNING = 600.0
FAILURES_BEFORE_WARNING = 3

FRESHNESS_NOTE = (
    "Action steps and conditions are read from Indigo's database file, which "
    "the server rewrites within minutes of changes — very recent edits may "
    "not be reflected yet."
)


def unread_warning(freshness: Dict[str, Any]) -> Optional[str]:
    """What a reply resting on the database file has to say about it, or None
    when the file was read whole and is the current one. `freshness` is
    IndiDbStructureStore.freshness()'s answer."""
    if not freshness.get("available"):
        return ("Indigo's database file could not be read, so no trigger, schedule or "
                "action group was checked. Finding none here does not mean there is none.")
    if freshness.get("stale"):
        return str(freshness.get("note"))
    skipped = freshness.get("skipped_records")
    if skipped:
        return (f"{skipped} automation record{' was' if skipped == 1 else 's were'} not "
                f"readable, so a use in {'it' if skipped == 1 else 'one of them'} would be "
                f"missed.")
    return None


class IndiDbStructureStore:
    """Lazy, mtime-cached, strictly read-only view of the database file."""

    def __init__(
        self,
        db_path_supplier: Callable[[], Optional[str]],
        logger: Optional[logging.Logger] = None,
        stat_throttle_seconds: float = 2.0,
    ):
        """
        Args:
            db_path_supplier: returns the .indiDb path — in production a
                lambda around indigo.server.getDbFilePath(), in tests a
                fixture path. May return None when unavailable.
            logger: plugin logger.
            stat_throttle_seconds: minimum interval between os.stat checks.
        """
        self._db_path_supplier = db_path_supplier
        self.logger = logger or logging.getLogger("Plugin")
        self._stat_throttle_seconds = stat_throttle_seconds
        self._lock = threading.Lock()
        self._snapshot: Optional[ParsedDb] = None
        self._last_stat_time = 0.0
        # The file that last failed to parse, as (path, mtime, size); how many
        # times in a row it has failed; and when it may be tried again.
        self._failed_key: Optional[tuple] = None
        self._failed_count = 0
        self._failed_retry_at = 0.0
        # True while the file cannot be found or stat'd at all (its path is
        # unknown, it has gone, or stat fails), so whatever get_structure
        # returns is from an earlier read.
        self._file_missing = False

    # ── Public accessors — degrade to None/empty rather than raising ────────

    def get_structure(self, kind: str, entity_id: int) -> Optional[dict]:
        """Decoded record dict for one trigger / schedule / action_group."""
        snapshot = self._refresh_if_stale()
        attr = _KIND_TO_ATTR.get(kind)
        if snapshot is None or attr is None:
            return None
        return getattr(snapshot, attr).get(entity_id)

    def current_file_failing(self) -> bool:
        """True while the newest database file seen has failed to parse, so
        what get_structure returns is from an older file, and while the file
        cannot be found at all. The confirm step holds an automation then
        rather than judge it on old steps."""
        with self._lock:
            return self._failed_key is not None or self._file_missing

    def get_all_structures(self, kind: str) -> Dict[int, dict]:
        snapshot = self._refresh_if_stale()
        attr = _KIND_TO_ATTR.get(kind)
        if snapshot is None or attr is None:
            return {}
        return getattr(snapshot, attr)

    def find_references(self, entity_kind: str, entity_id: int) -> List[Dict[str, Any]]:
        """Role-tagged containers referencing (entity_kind, entity_id). The kind
        "house_wide" with an action code gives those with that all-devices step."""
        snapshot = self._refresh_if_stale()
        if snapshot is None or snapshot.reverse_index is None:
            return []
        return snapshot.reverse_index.references_to(entity_kind, entity_id)

    def undecoded_steps(self) -> List[Tuple[str, int, Any]]:
        """(kind, id, class) of every step of a class Claude Bridge has no table
        for, so a reply can say how many it could not read."""
        snapshot = self._refresh_if_stale()
        if snapshot is None or snapshot.reverse_index is None:
            return []
        return list(snapshot.reverse_index.undecoded)

    def lookup_name(self, entity_kind: str, entity_id: int) -> Optional[str]:
        """Name resolution from the file (devices/variables/automations)."""
        snapshot = self._refresh_if_stale()
        if snapshot is None:
            return None
        if entity_kind == "device":
            return snapshot.device_names.get(entity_id)
        if entity_kind == "variable":
            return snapshot.variable_names.get(entity_id)
        attr = _KIND_TO_ATTR.get(entity_kind)
        if attr is not None:
            record = getattr(snapshot, attr).get(entity_id)
            if isinstance(record, dict):
                return record.get("Name")
        return None

    def freshness(self) -> Dict[str, Any]:
        """Provenance metadata attached to tool responses."""
        snapshot = self._refresh_if_stale()
        if snapshot is None:
            return {"available": False,
                    "note": "Indigo database file not readable — action steps "
                            "and conditions unavailable."}
        result = {
            "available": True,
            "file_modified": datetime.datetime.fromtimestamp(snapshot.mtime).isoformat(),
            "counts": snapshot.counts(),
            "note": FRESHNESS_NOTE,
        }
        if snapshot.skipped_records:
            result["skipped_records"] = snapshot.skipped_records
            result["note"] = (
                f"{FRESHNESS_NOTE} WARNING: {snapshot.skipped_records} "
                "automation record(s) were skipped during parsing "
                "(missing/unparseable ID, or not readable) — results may be incomplete.")
        with self._lock:
            failed_key, missing = self._failed_key, self._file_missing
        if failed_key is not None:
            # A newer database file exists and does not parse: what this
            # reply rests on is the older copy.
            try:
                newer = datetime.datetime.fromtimestamp(failed_key[1]).isoformat()
            except (TypeError, ValueError, OverflowError, OSError, IndexError):
                newer = "an unknown time"
            result["stale"] = True
            result["newer_file_modified"] = newer
            result["note"] = (
                f"{result['note']} WARNING: the database file written {newer} could not "
                f"be read, so this is from the copy written {result['file_modified']}; "
                f"anything changed since then is missing.")
        elif missing:
            result["stale"] = True
            result["note"] = (
                f"{result['note']} WARNING: the database file cannot be found now, so "
                f"this is from the copy written {result['file_modified']}.")
        return result

    # ── Cache management ─────────────────────────────────────────────────────

    def _refresh_if_stale(self) -> Optional[ParsedDb]:
        with self._lock:
            now = time.monotonic()
            if (self._snapshot is not None
                    and (now - self._last_stat_time) < self._stat_throttle_seconds):
                return self._snapshot

            try:
                path = self._db_path_supplier()
            except Exception as exc:
                self.logger.debug(f"[indidb] db path lookup failed: {exc}")
                self._file_missing = True
                return self._snapshot
            if not path or not os.path.isfile(path):
                self._file_missing = True
                return self._snapshot

            self._last_stat_time = now
            try:
                stat = os.stat(path)
            except OSError as exc:
                self.logger.debug(f"[indidb] stat failed: {exc}")
                self._file_missing = True
                return self._snapshot
            self._file_missing = False

            # Path is part of the key: a server database SWITCH (same-ish
            # mtime/size on a different file) must invalidate the snapshot.
            if (self._snapshot is not None
                    and path == self._snapshot.path
                    and stat.st_mtime == self._snapshot.mtime
                    and stat.st_size == self._snapshot.size):
                # The file held is the file on disk: a newer one that would
                # not parse has gone, so nothing is out of date any more.
                self._failed_key, self._failed_count = None, 0
                self._failed_retry_at = 0.0
                return self._snapshot

            key = (path, stat.st_mtime, stat.st_size)
            if key == self._failed_key and now < self._failed_retry_at:
                return self._snapshot

            try:
                started = time.monotonic()
                parsed = parse_indidb(path)
                parsed.path = path
                parsed.mtime = stat.st_mtime
                parsed.size = stat.st_size
                parsed.reverse_index = build_reverse_index(parsed)
                parsed.skipped_records += parsed.reverse_index.failed
                self._snapshot = parsed
                self._failed_key, self._failed_count = None, 0
                elapsed_ms = (time.monotonic() - started) * 1000
                self.logger.debug(
                    f"[indidb] parsed in {elapsed_ms:.0f}ms: {parsed.counts()}")
                if parsed.skipped_records:
                    self.logger.warning(
                        f"[indidb] {parsed.skipped_records} automation "
                        f"record(s) skipped during parse (missing/unparseable "
                        f"ID, or not readable) — automation tools may under-report")
            except Exception as exc:
                # A mid-rewrite read can hand us a torn file. Keep the last
                # good snapshot; retry after a back-off that grows while the
                # SAME file keeps failing, and say so once it is plainly not
                # a torn read.
                if key == self._failed_key:
                    self._failed_count += 1
                else:
                    self._failed_key, self._failed_count = key, 1
                self._failed_retry_at = now + _FAILED_RETRY_SECONDS.get(
                    self._failed_count, _FAILED_RETRY_SECONDS_AFTER_WARNING)
                if self._failed_count == FAILURES_BEFORE_WARNING:
                    self.logger.warning(
                        f"[indidb] the Indigo database file has failed to parse "
                        f"{FAILURES_BEFORE_WARNING} times without changing ({exc}); "
                        f"automation details are "
                        + ("from the last good read" if self._snapshot is not None
                           else "unavailable")
                        + " until it does")
                else:
                    self.logger.debug(f"[indidb] parse failed (mid-rewrite?): {exc}")
            return self._snapshot
