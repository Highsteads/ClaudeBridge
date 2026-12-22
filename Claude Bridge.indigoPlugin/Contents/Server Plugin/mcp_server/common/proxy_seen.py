#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    proxy_seen.py
# Description: Which copy of the go-between script (indigo_mcp_proxy.py) each
#              client uses, from what its requests say, so one that is out of
#              date can be named together with the step that cures it.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import hashlib
import re
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

from .text_safety import short_label
from .web_address import host_of

HEADER = "x-claude-bridge-proxy"

# The plugin version that last changed what the script does. A copy stamped with
# this version or a later one is up to date, whatever the plugin has become
# since. tests/test_proxy_seen.py fails when the script changes, as a reminder.
PROXY_CHANGED_IN = "3.16.0"

MAX_CLIENTS = 50
_THIS_MAC = frozenset({"localhost", "127.0.0.1", "::1"})


def version_tuple(text: Any) -> Tuple[int, ...]:
    """"3.16.0" as (3, 16, 0); () for anything that is not a version."""
    text = str(text or "").strip()
    if not re.fullmatch(r"\d{1,6}(\.\d{1,6}){0,3}", text):
        return ()
    return tuple(int(part) for part in text.split("."))


def _is_silent_go_between(headers: Dict[str, str]) -> bool:
    """True for a request as every copy older than the version header sends it:
    Python's plain web client names no User-Agent and asks for no compression.
    Anything else that sends no version came straight over HTTP."""
    return ("user-agent" not in headers
            and str(headers.get("accept-encoding") or "").strip().lower() == "identity")


class ProxySeen:
    """The go-betweens heard from since the plugin started. `writes_script`
    says whether the plugin puts the script on this Mac itself, which decides
    what cures an old one here."""

    def __init__(self, plugin_version: Any = "",
                 writes_script: Optional[Callable[[], bool]] = None):
        self._writes_script = writes_script or (lambda: True)
        needed = version_tuple(PROXY_CHANGED_IN)
        # A plugin not yet at that version writes its own on the copies it makes.
        self._needed = min(needed, version_tuple(plugin_version) or needed)
        self._lock = threading.Lock()
        self._seen: Dict[Tuple[str, str, str], Dict[str, Any]] = {}

    def note(self, headers: Dict[str, str], key: Optional[str], client: str) -> None:
        """Remember one request. `headers` have lower-case names. The access key
        only tells two clients apart; no part of it is kept.

        A script that was running before the plugin started sends its old
        session first, which names nobody. It is noted all the same, because
        until another client connects that session is served and no name ever
        comes; once a name does come from there, that is who it was."""
        version = headers.get(HEADER)
        if version is None and not _is_silent_go_between(headers):
            return
        host = short_label(host_of("//" + str(headers.get("host") or "")) or "", 80)
        client = short_label(client, 60) if client else ""
        who = hashlib.sha256(str(key or "").encode("utf-8", "replace")).hexdigest()
        now = time.time()
        with self._lock:
            slot = (who, host, client)
            if client:
                self._seen.pop((who, host, ""), None)
            if slot not in self._seen and len(self._seen) >= MAX_CLIENTS:
                del self._seen[min(self._seen, key=lambda k: self._seen[k]["last_seen"])]
            self._seen[slot] = {"client": client, "host": host, "last_seen": now,
                                "version": short_label(version, 20) if version else ""}

    def _is_old(self, version: str) -> bool:
        return version_tuple(version) < self._needed

    def report(self) -> List[Dict[str, Any]]:
        """Every go-between heard from: its client, version, where it runs and
        whether it is out of date."""
        now = time.time()
        with self._lock:
            entries = [dict(e) for e in self._seen.values()]
        out = []
        for e in sorted(entries, key=lambda e: -e["last_seen"]):
            line = {"client": e["client"] or "a client that gave no name",
                    "version": e["version"] or "does not say",
                    "runs_on": _where(e["host"]),
                    "last_seen_ago_seconds": round(now - e["last_seen"], 1),
                    "out_of_date": self._is_old(e["version"])}
            if line["out_of_date"]:
                line["what_to_do"] = _cure(e["host"], self._writes_script())
            out.append(line)
        return out

    def warnings(self) -> List[str]:
        """One sentence for each go-between that is out of date. One that sends
        no version is known only by how it asks, so it only seems to be."""
        return [f"The go-between script (indigo_mcp_proxy.py) used by {e['client']} on "
                f"{e['runs_on']} {'is' if version_tuple(e['version']) else 'seems to be'} out of "
                f"date (version: {e['version']}). {e['what_to_do']}"
                for e in self.report() if e["out_of_date"]]


def _where(host: str) -> str:
    if host in _THIS_MAC:
        return "this Mac"
    return f"another Mac, which reaches Indigo as {host}" if host else "a Mac it does not name"


def _cure(host: str, plugin_writes_it: bool) -> str:
    if host in _THIS_MAC and plugin_writes_it:
        return ("Restart the client. Claude Bridge writes the script again each time it starts, "
                "so if the client is still out of date after that, restart the plugin and then "
                "the client.")
    if host in _THIS_MAC:
        return ("Auto-configure Claude Code is off, so the plugin does not write the script: copy "
                "indigo_mcp_proxy.py out of the plugin again, put the access key and web server "
                "address the old copy has into it, then restart the client.")
    return ("Copy indigo_mcp_proxy.py to that Mac again, give the new copy the access key and web "
            "server address the old one has, then restart the client there.")
