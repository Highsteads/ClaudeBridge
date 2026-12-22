#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    stuck_actions.py
# Description: The one record of actions sent to other plugins that have not
#              come back. Used by execute_device_action and by the tools other
#              plugins provide: each waits on a plugin's single thread, and
#              each new call to one that is not answering left one more of our
#              threads waiting there for good.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import threading
import time
from typing import Any, Dict, Optional

from .text_safety import server_log

# A new call first waits this long for the earlier one: most overruns end soon
# after their reply went back.
GRACE_SECONDS  = 2.0
# Past this the earlier call no longer holds others back. One that has not
# ended by then never will, and a record of it kept for ever would shut the
# plugin off until Claude Bridge was restarted.
EXPIRY_SECONDS = 600.0

_lock = threading.Lock()
_stuck: Dict[str, Dict[str, Any]] = {}


def mark(plugin_id: str, label: str, call_id: str, started: float) -> None:
    """A call to this plugin was left running. `started` is time.monotonic()."""
    with _lock:
        _stuck[plugin_id] = {"label": label, "call_id": call_id, "since": started}


def ended(plugin_id: str, call_id: str) -> None:
    """That call has come back. Another call's record is left alone."""
    with _lock:
        if _stuck.get(plugin_id, {}).get("call_id") == call_id:
            del _stuck[plugin_id]


def clear() -> None:
    with _lock:
        _stuck.clear()


def current(plugin_id: str, logger: logging.Logger,
            expiry: float = EXPIRY_SECONDS) -> Optional[Dict[str, Any]]:
    """{"label", "call_id", "seconds_ago"} of the call this plugin is still
    busy with, or None. One past `expiry` is forgotten, with a warning."""
    with _lock:
        entry = _stuck.get(plugin_id)
        if entry is None:
            return None
        age = time.monotonic() - entry["since"]
        if age <= expiry:
            return {"label": entry["label"], "call_id": entry["call_id"], "seconds_ago": age}
        del _stuck[plugin_id]
    logger.warning(f"{entry['label']} has not finished after {expiry / 60:g} minutes; no "
                   f"longer holding back other actions to '{plugin_id}'")
    return None


def refusal(plugin_id: str, logger: logging.Logger, grace: float = GRACE_SECONDS,
            expiry: float = EXPIRY_SECONDS) -> Optional[Dict[str, Any]]:
    """The reply to a call to a plugin still busy with an earlier one, or None
    when it is free. Waits up to `grace` for the earlier one to finish."""
    deadline = time.monotonic() + grace
    stuck = current(plugin_id, logger, expiry)
    while stuck and time.monotonic() < deadline:
        time.sleep(0.05)
        stuck = current(plugin_id, logger, expiry)
    if stuck is None:
        return None
    return {
        "success": False,
        "error": (f"That plugin ('{plugin_id}') is still busy with an earlier action "
                  f"({stuck['label']}, call_id {stuck['call_id']}), started "
                  f"{stuck['seconds_ago']:.0f} s ago, so nothing was sent. Try again shortly; "
                  f"change_log shows how the earlier one ended. If it never finishes, Claude "
                  f"Bridge stops waiting for it {expiry / 60:g} minutes after it started and "
                  f"sends again; restarting the plugin may free it sooner."),
        "still_running": stuck["label"],
    }


def log_end(text: str, ok: bool, logger: logging.Logger) -> None:
    """One line on how a call ended after its reply had gone back. Straight to
    the event log, whatever the plugin's log level: the reply said to look there."""
    try:
        server_log(text, level=logging.INFO if ok else logging.WARNING)
    except Exception:                # noqa: BLE001 — outside Indigo, or it is stopping
        logger.log(logging.INFO if ok else logging.WARNING, text)
