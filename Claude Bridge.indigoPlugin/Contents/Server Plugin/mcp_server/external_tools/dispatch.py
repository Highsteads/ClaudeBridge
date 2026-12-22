#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    dispatch.py
# Description: Calls one plugin-provided tool through Indigo's cross-plugin
#              executeAction and maps the provider's reply to Claude Bridge's
#              house result shape. The contract: the call carries props
#              {"tool": <bare name>, "arguments": <JSON string>} and the
#              provider returns a JSON-string envelope, {"status": "ok",
#              "result": ...} or {"status": "error", "error": {type, message,
#              details}}. Arguments and results cross as JSON strings because
#              indigo.Dict cannot hold None or $-prefixed keys.
#              executeAction has no timeout of its own and raises one
#              undifferentiated Exception on failure, so every call runs on a
#              short-lived thread joined with the tool's declared deadline.
#              A call that overruns is abandoned — it cannot be cancelled —
#              and the thread is left to finish; that leak is bounded by the
#              deadline and is logged loudly.
#              1.1 (24-09-2026): the wait on the request thread is capped at
#              exec_lock.MAX_WAIT_SECONDS (20 s). That thread is Indigo's web
#              server thread too, so a provider allowed 120 s used to freeze
#              every dashboard for up to two minutes. A call still going at
#              the cap is reported as running, honestly, and its outcome is
#              logged when it lands.
#              1.2 (07-12-2026): a reply that comes back while the call is
#              still running carries a call_id, and the late outcome reaches
#              the change log through on_late_outcome. A call past its own
#              deadline says it may still finish, instead of "failed".
# Author:      CliveS & Claude Fable 5.1; Claude Opus 5.5 (1.1, 1.2)
# Date:        07-12-2026
# Version:     1.2

import json
import logging
import threading
import time
import uuid
from typing import Any, Callable, Dict, Optional

from ..common import stuck_actions
from ..common.exec_lock import MAX_WAIT_SECONDS

try:
    import indigo
except ImportError:      # unit tests run outside the plugin host
    indigo = None


def _default_get_plugin(plugin_id: str):
    return indigo.server.getPlugin(plugin_id)


def invoke_provider_tool(
    provider_id: str,
    action_id: str,
    bare_name: str,
    display_name: str,
    arguments: Dict[str, Any],
    timeout_seconds: float,
    logger: Optional[logging.Logger] = None,
    get_plugin: Optional[Callable[[str], Any]] = None,
    max_wait_seconds: Optional[float] = None,
    on_late_outcome: Optional[Callable[[str, bool, Optional[str], float], None]] = None,
) -> dict:
    """Run one provider tool. Never raises: every failure comes back as
    {"success": False, "provider": ..., "error": ...} so the AI can read it.

    The request thread waits at most max_wait_seconds (default
    exec_lock.MAX_WAIT_SECONDS). A call still running then is NOT a failure:
    the reply says so, and the late outcome is logged when it arrives.

    Such a reply carries a call_id. When the call lands, on_late_outcome is
    called as (call_id, ok, error, seconds), so the change log can record
    the end of a call whose own entry said "running"."""
    logger = logger or logging.getLogger("Plugin")
    cap = MAX_WAIT_SECONDS if max_wait_seconds is None else max(0.0, float(max_wait_seconds))
    wait = min(float(timeout_seconds), cap)
    get_plugin = get_plugin or _default_get_plugin
    label = f"{display_name}: {bare_name}"

    try:
        plugin = get_plugin(provider_id)
        running = bool(plugin.isRunning())
    except Exception as exc:
        return {"success": False, "provider": provider_id,
                "error": f"could not reach the {display_name} plugin: {exc}"}
    # isRunning(), not isEnabled(): a plugin that hit a fatal error stays
    # enabled but is not running, and executeAction would only raise.
    if not running:
        return {"success": False, "provider": provider_id,
                "error": (f"The {display_name} plugin is not running, so its tools are "
                          f"unavailable. Enable or restart it in Indigo and try again.")}

    # The plugin answers one call at a time, so while an earlier one is still
    # going this one could only wait behind it, on a thread left there for good.
    busy = stuck_actions.refusal(provider_id, logger, stuck_actions.GRACE_SECONDS)
    if busy:
        return {**busy, "provider": provider_id}

    props = {"tool": bare_name, "arguments": json.dumps(arguments or {})}
    slot: Dict[str, Any] = {}
    handoff = threading.Lock()
    started = time.monotonic()
    call_id = f"ext-{uuid.uuid4().hex[:12]}"

    def _run():
        try:
            slot["value"] = plugin.executeAction(action_id, props=props, waitUntilDone=True)
        except Exception as exc:          # undifferentiated by design of the platform
            slot["exception"] = exc
        with handoff:
            slot["done"] = True
            abandoned = slot.get("abandoned", False)
        if abandoned:
            stuck_actions.ended(provider_id, call_id)
            ok, error = _log_late_outcome(slot, provider_id, f"{label} (call {call_id})",
                                          time.monotonic() - started, logger)
            if on_late_outcome is not None:
                try:
                    on_late_outcome(call_id, ok, error, time.monotonic() - started)
                except Exception as exc:      # noqa: BLE001 — never kill the worker
                    logger.debug(f"late-outcome listener for {label} raised: {exc}")

    worker = threading.Thread(target=_run, name=f"ext-tool-{provider_id}-{bare_name}", daemon=True)
    worker.start()
    worker.join(wait)

    with handoff:
        still_running = not slot.get("done", False)
        if still_running:
            slot["abandoned"] = True
            stuck_actions.mark(provider_id, label, call_id, started)
    if still_running:
        if wait < timeout_seconds:
            # Capped, not timed out: the provider is inside its declared
            # deadline and may well finish.
            logger.warning(f"⏱ {label} (call {call_id}) still running after {wait:g}s — replying "
                           f"now so the web server is not held; its outcome will be logged when "
                           f"it lands")
            return {"status": "running", "provider": provider_id, "call_id": call_id,
                    "elapsed_seconds": round(time.monotonic() - started, 1),
                    "note": (f"{label} is still working after {wait:g}s. Claude Bridge will "
                             f"not hold Indigo's web server any longer than that, so this "
                             f"reply comes back now. The call cannot be cancelled: it keeps "
                             f"running inside {display_name} and may still finish, including "
                             f"any change it makes. Its outcome is written to the event "
                             f"log and to the change log (change_log) when it lands; check "
                             f"that, or read the state it changes, before trying again.")}
        logger.error(f"⏱ {label} (call {call_id}) timed out after {timeout_seconds}s — it is still "
                     f"running inside {display_name} and cannot be cancelled")
        # Not a plain failure: the call is still running inside the provider
        # and may yet finish, change included. Say so, so the model does not
        # simply try again and make the change twice.
        return {"success": False, "status": "running", "provider": provider_id,
                "timeout": True, "call_id": call_id,
                "error": (f"{label} did not reply within {timeout_seconds}s. The call "
                          f"cannot be cancelled: it is still running inside "
                          f"{display_name} and may still finish, including any change it "
                          f"makes. Its outcome is written to the event log and to the change "
                          f"log (change_log) when it lands; check that, or read the state it "
                          f"changes, before trying again. If it never lands, the provider may be hung: check "
                          f"its plugin.log.")}

    if "exception" in slot:
        exc = slot["exception"]
        logger.error(f"❌ {label} raised: {exc}")
        return {"success": False, "provider": provider_id,
                "error": (f"{label} failed: {exc}. Possible causes: the provider does not "
                          f"define action '{action_id}', it crashed mid-call, or its handler "
                          f"raised — check the provider's plugin.log.")}

    return parse_envelope(slot.get("value"), provider_id, label, logger)


def _log_late_outcome(slot: Dict[str, Any], provider_id: str, label: str,
                      elapsed: float, logger: logging.Logger):
    """One line for a call whose reply had already gone back as "running".
    Returns (ok, error) for the change log."""
    try:
        if "exception" in slot:
            ok, error = False, str(slot["exception"]) or repr(slot["exception"])
        else:
            outcome = parse_envelope(slot.get("value"), provider_id, label, logger)
            ok = bool(outcome.get("success"))
            error = None if ok else str(outcome.get("error") or "failed")
        stuck_actions.log_end(f"{label} finished after {elapsed:.0f}s, after its reply had gone "
                              f"back, and {'succeeded' if ok else f'FAILED: {error}'}",
                              ok, logger)
        return ok, error
    except Exception as exc:      # noqa: BLE001 — a log line must never kill the thread
        return False, f"outcome could not be read ({type(exc).__name__})"


def parse_envelope(raw: Any, provider_id: str, label: str,
                   logger: Optional[logging.Logger] = None) -> dict:
    """The provider's JSON-string envelope, mapped to the house result shape.
    A reply that is not a JSON string with a valid status is a protocol
    violation, reported as such rather than guessed at."""
    logger = logger or logging.getLogger("Plugin")
    if not isinstance(raw, str):
        logger.error(f"❌ {label} returned {type(raw).__name__} instead of a JSON string")
        return {"success": False, "provider": provider_id,
                "error": (f"{label} violated the provider protocol: expected a JSON string "
                          f"reply, got {type(raw).__name__}.")}
    try:
        envelope = json.loads(raw)
    except RecursionError:
        logger.error(f"❌ {label} returned JSON nested too deeply to read")
        return {"success": False, "provider": provider_id,
                "error": f"{label} violated the provider protocol: reply is nested too deeply."}
    except ValueError as exc:
        logger.error(f"❌ {label} returned invalid JSON: {exc}")
        return {"success": False, "provider": provider_id,
                "error": f"{label} violated the provider protocol: reply is not valid JSON ({exc})."}

    status = envelope.get("status") if isinstance(envelope, dict) else None
    if status == "ok":
        return {"success": True, "provider": provider_id, "result": envelope.get("result")}
    if status == "error":
        error = envelope.get("error") if isinstance(envelope.get("error"), dict) else {}
        out = {"success": False, "provider": provider_id,
               "error": error.get("message") or "unknown provider error",
               "error_type": error.get("type") or "internal"}
        if error.get("details") is not None:
            out["details"] = error["details"]
        return out

    logger.error(f"❌ {label} returned an envelope without a valid status")
    return {"success": False, "provider": provider_id,
            "error": (f"{label} violated the provider protocol: the reply must be "
                      f'{{"status": "ok"|"error", ...}}.')}
