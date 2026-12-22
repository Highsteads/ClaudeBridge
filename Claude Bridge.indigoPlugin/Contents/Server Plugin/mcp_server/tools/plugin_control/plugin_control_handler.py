"""
Plugin Control Handler

Provides MCP tools for managing Indigo plugins.
"""

import json
import logging
import os
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import indigo
except ImportError:
    indigo = None

from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...common import command_check, names, plugin_actions, restart_watch
from ...common.exec_lock import MAX_WAIT_SECONDS
from ...common.indigo_plain import to_plain
from ...common.text_safety import server_log, short_label
from ...external_tools.discovery import runs_provider_tools
from ..base_handler import BaseToolHandler
from .plugin_scanner import PluginScanner, find_plugin, read_bundle

# Restarting ClaudeBridge from within its own MCP session tears down the very
# connection serving the request (IWS goes dark for several minutes). Refuse it.
_OWN_PLUGIN_ID = "com.clives.indigoplugin.claudebridge"

# How much of one prop value the reply echoes back. The plugin always gets the
# whole value: this only stops a large one (a 250 KB automation spec, measured
# 07-12-2026 with Majordomo) coming back in full in the reply.
_ECHO_LIMIT = 200


def _echo_value(value: Any) -> Any:
    """One prop value as the reply echoes it: whole when short, else its start and size."""
    if isinstance(value, str):
        if len(value) <= _ECHO_LIMIT:
            return value
        return (f"{value[:_ECHO_LIMIT]}... ({len(value)} characters in all, "
                f"shortened here; the plugin got all of it)")
    try:
        text = json.dumps(value, default=str)
    except (TypeError, ValueError):
        text = str(value)
    if len(text) <= _ECHO_LIMIT:
        return value
    return (f"{text[:_ECHO_LIMIT]}... ({len(text)} characters as JSON in all, "
            f"shortened here; the plugin got all of it)")




def _props_echo(props: Any, plugin_id: str) -> Dict[str, Any]:
    """The props of an action as the reply shows them: long ones shortened and
    credentials masked. If they cannot be checked, no value is shown."""
    from ...common import device_props
    props = props or {}
    try:
        return {k: _echo_value(v) for k, v in
                device_props.redact_action_props(props, plugin_id).items()}
    except Exception:                                              # noqa: BLE001
        return {k: "<not shown: it could not be checked for credentials>" for k in props}


def _setting_names(props: Optional[Dict[str, Any]]) -> str:
    """The names of the settings an action was sent, for the event log.

    Never their values: they can hold a message, a private address or a PIN,
    and any key that may read the event log would see them. The change log
    keeps the values, for an admin key."""
    names = sorted(str(k) for k in (props or {}))
    if not names:
        return "no settings"
    shown = ", ".join(short_label(n, 60) for n in names[:30])
    return f"settings: {shown}" + (f" and {len(names) - 30} more" if len(names) > 30 else "")


def _text(value: Any) -> str:
    """A version or a name from Indigo as text; "" for anything else."""
    return str(value).strip() if isinstance(value, (str, int, float)) else ""


def _shown_reply(returned: Any, plugin_id: str) -> Any:
    """What a plugin answered, with credentials masked. Names are judged as a
    device state's are: a reply is read for what it says, and "key" or "code"
    there is as often an ordinary word."""
    from ...common import device_props
    try:
        return device_props.mask_tree(returned,
                                      device_props._secure_fields(plugin_id, "Actions.xml"),
                                      is_secret=device_props.is_secret_state_name)
    except Exception:                                              # noqa: BLE001
        return "<not shown: it could not be checked for credentials>"


class PluginControlHandler(BaseToolHandler):
    """Handler for plugin control operations"""

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None,
        provider_tools: Optional[Callable[[str, str], List[str]]] = None,
        late_outcome_listener: Optional[Callable[..., None]] = None,
    ):
        """
        Initialize the plugin control handler.

        Args:
            data_provider: Data provider instance
            logger: Logger instance
            provider_tools: (plugin id, action id) -> the plugin-provided tools
                that run through that action
            late_outcome_listener: called with tool, call_id, ok, error and
                seconds when an action whose reply had already gone back as
                still running comes to its end
        """
        super().__init__(tool_name="plugin_control", logger=logger)
        self.data_provider = data_provider
        self.provider_tools = provider_tools or (lambda plugin_id, action_id: [])
        self.scanner = PluginScanner(logger or self.logger)
        self.late_outcome_listener = late_outcome_listener
        # plugin id -> the last restart asked for here, so get_plugin_status
        # can say how one that outlasted its wait came out.
        self._restarts: Dict[str, Dict[str, Any]] = {}
        # plugin id -> the overrun action still blocked inside that plugin
        self._stuck_actions: Dict[str, Dict[str, Any]] = {}
        self._stuck_lock = threading.Lock()

    def list_plugins(self, include_disabled: bool = False) -> Dict[str, Any]:
        """
        List all Indigo plugins.

        Args:
            include_disabled: Whether to include disabled plugins (default: False)

        Returns:
            Dictionary with success status and list of plugins
        """
        try:
            rows: List[Dict[str, Any]] = []
            not_running, unknown, restart_needed = [], [], []
            for entry in self._scan_plugins(include_disabled):
                row = {k: entry.get(k) for k in ("id", "name", "version", "enabled", "path")}
                state = self._run_state(self._plugin_info(entry["id"]), entry)
                row["running"] = state["running"]
                if state["running_from"]:
                    row["running_version"] = state["running_version"]
                    row["running_from"] = state["running_from"]
                if state["running"] is None:
                    unknown.append(row["name"])
                elif not state["running"] and row["enabled"]:
                    not_running.append(row["name"])
                if state["restart_needed"]:
                    row["running_version"] = state["running_version"]
                    row["restart_needed"] = True
                    restart_needed.append(row["name"])
                rows.append(row)

            reply: Dict[str, Any] = {
                "success": True,
                "count": len(rows),
                "include_disabled": include_disabled,
                # Enabled, and yet not running: a plugin that is switched off
                # on purpose is not in here.
                "not_running": not_running,
            }
            if unknown:
                reply["running_not_known"] = unknown
            if restart_needed:
                reply["restart_needed"] = restart_needed
            reply["plugins"] = rows
            return reply

        except Exception as e:
            error_msg = f"Failed to list plugins: {e}"
            self.logger.error(error_msg, exc_info=True)
            return {"success": False, "error": error_msg, "plugins": []}

    # Longest restart_plugin will wait for the plugin to come back. The wait
    # holds the web server's request thread (every dashboard waits with it),
    # so it is short, and it ends the moment Indigo logs "Started plugin".
    RESTART_WAIT_MAX = 20
    # 10, not 5 (3.2.1): Dashboards takes about 6.5 s to come back, because it
    # waits 4 s for in-flight web requests before it stops, so a 5 s wait
    # reported every one of its restarts as "not started yet". The wait still
    # ends the moment the plugin has started, so a quick plugin costs no more.
    RESTART_WAIT_DEFAULT = 10
    # After "Started plugin", how long to keep reading for the errors a
    # startup() that fails straight away logs just behind it.
    RESTART_SETTLE = 0.75
    # Indigo logs "Started plugin" as startup() begins, and its documents say
    # isRunning() is true once the plugin is "enabled, initialized, and
    # running". So "not running" after that line, with no failure logged, is
    # taken for a startup that is still going on for this long after the
    # restart was asked for, and for a plugin that is down after that.
    STARTUP_ALLOWANCE = 60.0
    # How long get_plugin_status goes on saying how the last restart went.
    RESTART_REMEMBERED = 600.0

    def restart_plugin(self, plugin_id: str, wait_seconds: Any = None) -> Dict[str, Any]:
        """
        Restart an Indigo plugin and, unless wait_seconds is 0, wait for it to
        come back and say how it went.

        Args:
            plugin_id: The plugin's bundle id, name or folder name
            wait_seconds: How long to wait for "Started plugin" (default 10,
                most 20, 0 = do not wait)

        Returns:
            Dictionary with restart status
        """
        try:
            if not indigo:
                return {
                    "success": False,
                    "error": "Indigo module not available",
                }

            # getPlugin() returns a live-looking object for ANY string, so a
            # mistyped id used to be reported as "not enabled". Find it among
            # the installed bundles first, as get_plugin_status does.
            entry, error = ((None, "") if plugin_id == _OWN_PLUGIN_ID
                            else self._find_plugin(plugin_id))
            if error:
                return {
                    "success": False,
                    "error": error,
                    "suggestion": "Use list_plugins to see the installed bundle ids.",
                }

            # Refuse to restart ourselves — it kills the in-flight MCP session
            # mid-response and blacks out IWS for minutes.
            if entry is None or entry["id"] == _OWN_PLUGIN_ID:
                return {
                    "success": False,
                    "error": ("Refusing to restart ClaudeBridge from within its own MCP "
                              "session — restart it from the Indigo Plugins menu instead."),
                }

            plugin_id = entry["id"]
            if wait_seconds is None:
                wait = float(self.RESTART_WAIT_DEFAULT)
            else:
                try:
                    wait = float(wait_seconds)
                except (TypeError, ValueError):
                    return {"success": False,
                            "error": f"wait_seconds must be a number, got {wait_seconds!r}"}
                if wait != wait or wait < 0:
                    return {"success": False,
                            "error": "wait_seconds must be 0 or more"}
                wait = min(wait, float(self.RESTART_WAIT_MAX))

            # Get plugin from Indigo API
            plugin = indigo.server.getPlugin(plugin_id)

            # Check if plugin is enabled
            if not plugin.isEnabled():
                return {
                    "success": False,
                    "error": f"Plugin '{plugin_id}' is not enabled",
                    "suggestion": "Enable the plugin in Indigo before restarting",
                }

            # Restart the plugin (fire-and-forget — plugin.restart() defaults to
            # waitUntilDone=True, which would BLOCK this IWS request thread for the
            # whole stop+start cycle, contradicting the intent. Pass False.)
            from ..log_query.log_query_handler import _log_root
            log_root = _log_root()
            watch: Dict[str, Any] = {
                "asked": time.monotonic(), "log_root": log_root,
                "position": restart_watch.log_position(log_root),
                "path": self._bundle_in_use(plugin, entry)["path"], "names": [], "labels": [],
            }
            # The name and version it goes by now, and those of its bundle: an
            # update can change both, and Indigo's lines quote them.
            self._note_names(watch, getattr(plugin, "pluginDisplayName", ""),
                             getattr(plugin, "pluginVersion", ""))
            self._note_names(watch, entry.get("name"), entry.get("version"))
            if not watch["names"]:
                watch["names"].append(plugin_id)
            self.logger.info(f"Restarting plugin: {plugin_id}")
            plugin.restart(waitUntilDone=False)
            self._restarts[plugin_id] = watch

            if wait <= 0:
                return {
                    "success": True,
                    "message": (f"Plugin '{plugin_id}' restart requested. get_plugin_status "
                                f"says how it went."),
                    "plugin_id": plugin_id,
                }
            return self._watch_restart(plugin_id, watch, wait)

        except AttributeError as e:
            error_msg = f"Plugin '{plugin_id}' not found: {e}"
            self.logger.error(error_msg)
            return {
                "success": False,
                "error": error_msg,
                "suggestion": "Use list_plugins to see available plugins",
            }
        except Exception as e:
            error_msg = f"Failed to restart plugin '{plugin_id}': {e}"
            self.logger.error(error_msg, exc_info=True)
            return {"success": False, "error": error_msg}

    @staticmethod
    def _note_names(watch: Dict[str, Any], name: Any, version: Any) -> None:
        name, version = _text(name), _text(version)
        if name and name not in watch["names"]:
            watch["names"].append(name)
        if name and version and f"{name} {version}" not in watch["labels"]:
            watch["labels"].append(f"{name} {version}")

    def _read_restart(self, watch: Dict[str, Any]) -> Dict[str, Any]:
        """The log since the restart was asked for, read as this plugin's. The
        bundle is read again each time, so a new name or version put in place
        in the meantime is recognised."""
        if watch["path"]:
            try:
                now = read_bundle(watch["path"])
                self._note_names(watch, now["name"], now["version"])
            except Exception:                                      # noqa: BLE001
                pass                    # half-copied bundle: the old names stand
        not_read: List[str] = []
        entries = restart_watch.read_since(watch["log_root"], watch["position"], not_read=not_read)
        return {**restart_watch.summarise(entries, watch["names"], watch["labels"]),
                "not_read": not_read}

    def _watch_restart(self, plugin_id: str, watch: Dict[str, Any],
                       wait: float) -> Dict[str, Any]:
        """Poll the log until the restart has come to an end (plus a short
        settle for what follows close behind) or the wait runs out, ask Indigo
        whether the plugin is running, and say how it went in few words."""
        deadline = watch["asked"] + wait
        settle_until = running = None
        while True:
            seen = self._read_restart(watch)
            now = time.monotonic()
            over = seen["ignored"] or seen["stage"] in ("started", "failed")
            if not over:
                settle_until = None
            elif settle_until is None:
                settle_until = min(deadline, now + self.RESTART_SETTLE)
            if (settle_until is not None and now >= settle_until) or now >= deadline:
                running = self._is_running(self._plugin_info(plugin_id))
                # Started in the log and not running yet: a long startup() has
                # what is left of the caller's own wait to finish.
                if running is not False or seen["stage"] != "started" or seen["ignored"] \
                        or now >= deadline:
                    break
            time.sleep(0.25)
        elapsed = round(time.monotonic() - watch["asked"], 1)
        stage = self._stage_now(seen, running, elapsed)
        ok, message = self._restart_verdict(watch, seen, stage, running, elapsed)
        up = stage == "started" and not seen["ignored"]

        said = "message" if ok else "error"
        reply: Dict[str, Any] = {"success": ok, "plugin_id": plugin_id, said: message}
        reply.update(
            started=up,
            running_version=seen["version"] if up else None,
            errors=seen["errors"],
            warnings=seen["warnings"],
            waited_seconds=elapsed,
        )
        if seen["started"] and not seen["ignored"]:
            # Only then is it about the new run: until it has started, Indigo
            # is still answering for the old one.
            reply["running"] = running
        if seen["ignored"]:
            reply["restart_ignored"] = True
        elif not up:
            reply["stage"] = stage
        if seen["crashes"] and not seen["ignored"]:
            reply["crashes_since_restart"] = seen["crashes"]
        if seen["startup_error"] and not seen["ignored"]:
            reply["startup_error"] = seen["startup_error"]
        for key in ("errors_while_stopping", "warnings_while_stopping"):
            if seen[key]:
                reply[key] = seen[key]
        if up:
            devices = self._device_health(plugin_id)
            if devices is None:
                reply["devices"] = None
                reply[said] += " Its devices could not be read."
            else:
                total, faults = devices
                reply["devices"] = total
                reply[said] += (" It has no devices." if not total else
                                f" It has {total} device{'' if total == 1 else 's'}, "
                                f"{len(faults) or 'none'} in error.")
                if faults:
                    reply["devices_in_error"] = faults[:20]
        if seen["not_read"]:
            # What was not read may hold the start line or an error.
            reply["log_not_read"] = seen["not_read"]
            for key in ("errors", "warnings", "started"):
                reply[key] = reply[key] or None
        clean = (ok and up and not any(e["level"] for e in seen["log"]))
        if not clean:
            reply.update(restart_watch.lines_that_matter(seen["log"]))
        return reply

    @classmethod
    def _stage_now(cls, seen: Dict[str, Any], running: Any, elapsed: float) -> str:
        """The stage the log gives, put right by Indigo's own answer: started
        in the log and yet not running is "starting" while a startup() may
        still be going on, and "failed" when it has been too long for that."""
        if seen["stage"] != "started" or running is not False:
            return seen["stage"]
        return "starting" if elapsed <= cls.STARTUP_ALLOWANCE else "failed"

    @staticmethod
    def _restart_verdict(watch: Dict[str, Any], seen: Dict[str, Any], stage: str, running: Any,
                         elapsed: float, waited: bool = True) -> Tuple[bool, str]:
        """(whether nothing went wrong, a few sentences on where the restart
        has got to). `stage` is _stage_now's. Shared by restart_plugin and by
        get_plugin_status, which did not wait for the start and so cannot say
        how long it took (waited False)."""
        name = watch["names"][-1]
        after = f"{elapsed:g} s"
        crashes = seen["crashes"]
        times = "once" if crashes == 1 else f"{crashes} times"
        if seen["ignored"]:
            return False, (f"Indigo ignored this restart, because {name} was already stopping "
                           f"or starting from an earlier one. "
                           + ("The earlier one has finished since. Restart it again"
                              if stage == "started" else
                              "Ask get_plugin_status in 10 seconds. When the earlier one has "
                              "finished, restart it again")
                           + " if it must load what you changed.")
        if seen["not_read"] and stage not in ("started", "failed"):
            return True, (f"{name} was asked to restart, but the event log could not be read, so "
                          f"how it went is not known. "
                          + ("Indigo says it is not running just now. " if running is False else "")
                          + "Ask get_plugin_status in 10 seconds.")
        if stage == "failed":
            why = (f"Indigo's log says: {seen['reason']}." if seen["reason"] else
                   f"It logged that it had started, but Indigo says it is not running {after} "
                   f"after the restart was asked for." if seen["stage"] == "started" else
                   "It started and then stopped again.")
            return False, (f"{name} did not stay up. {why}"
                           + (f" It has failed {times} since this restart." if crashes > 1 else ""))
        if crashes:
            return False, (f"{name} has failed {times} since this restart, and Indigo "
                           + ("has started" if stage == "started" else "is starting")
                           + f" it again. Indigo's log says: {seen['last_crash']}. Ask "
                             f"get_plugin_status in 30 seconds to see whether it stays up.")
        if seen["startup_error"] and stage in ("started", "starting"):
            return False, (f"{name} restarted, but its startup() failed, so it may do nothing "
                           f"even though Indigo calls it running: {seen['startup_error']}. "
                           f"Mend that, then restart it again.")
        if stage == "started":
            logged = [f"{seen[key]} {word}{'' if seen[key] == 1 else 's'}"
                      for key, word in (("errors", "error"), ("warnings", "warning")) if seen[key]]
            return True, (f"{name} restarted"
                          + (f" as {seen['version']}" if seen["version"] else "")
                          + (f" in {after}" if waited else "")
                          + (f", logging {' and '.join(logged)}" if logged else "")
                          + "."
                          + (" Indigo could not say whether it is running."
                             if running is None else ""))
        if stage == "starting":
            return True, (f"{name} is still starting after {after}. "
                          + ("It has logged that it started, but Indigo does not call it running "
                             "yet. " if seen["stage"] == "started" else "")
                          + "Do not restart it again; ask get_plugin_status in 5 seconds.")
        if stage == "stopped":
            return True, (f"{name} has stopped and has not started again after {after}. Do not "
                          f"restart it again; ask get_plugin_status in 5 seconds.")
        if stage == "stopping":
            return True, (f"{name} is still shutting down after {after}. Do not restart it again; "
                          f"ask get_plugin_status in 10 seconds.")
        return True, (f"{name} had not logged anything about a restart after {after}, not even "
                      f"that it was stopping. Do not restart it again yet; ask "
                      f"get_plugin_status in 10 seconds.")

    @staticmethod
    def _device_health(plugin_id: str) -> Optional[Tuple[int, List[Dict[str, Any]]]]:
        """(how many devices the plugin has, those in error), or None when they
        could not be read. A device that is switched off is not a fault."""
        try:
            total, faults = 0, []
            for dev in indigo.devices.iter(plugin_id):
                if getattr(dev, "pluginId", plugin_id) != plugin_id:
                    continue
                total += 1
                error = str(getattr(dev, "errorState", "") or "").strip()
                if error and getattr(dev, "enabled", True):
                    faults.append({"id": dev.id, "name": dev.name, "error": error})
            return total, faults
        except Exception:                                          # noqa: BLE001
            return None

    @staticmethod
    def _is_a_tool(action_type_id: str, tools: List[str]) -> Dict[str, Any]:
        return {
            "success": False,
            "error": (f"'{action_type_id}' is how that plugin's own tools are run. "
                      f"Call the tool itself, so its own checks apply."),
            "tools": tools[:50],
        }

    def execute_device_action(
        self,
        action_type_id: str,
        device_id: Optional[Any] = None,
        props: Optional[Dict[str, Any]] = None,
        plugin_id: Optional[str] = None,
        wait_until_done: bool = True,
    ) -> Dict[str, Any]:
        """Invoke a plugin's own Actions.xml action, with the guards Indigo lacks.

        The bare `executeAction` call has three failure modes that do nothing,
        and this method converts each into an error the caller can act on: an
        unknown action id (silent without waiting; with waitUntilDone Indigo
        raises InvalidAction and the owning plugin logs an Error, measured
        01-12-2026), a device action called with no device (silent), and an
        owning plugin that is not running (a stopped plugin swallows every
        action and the caller sees no exception at all).
        """
        self.log_incoming_request(
            "execute_device_action",
            {"action_type_id": action_type_id, "device_id": device_id,
             "plugin_id": plugin_id, "prop_keys": sorted(props or {})},
        )
        try:
            if not indigo:
                return {"success": False, "error": "Indigo module not available"}

            action_type_id = (action_type_id or "").strip()
            if not action_type_id:
                return {"success": False, "error": "action_type_id is required"}

            # ── Resolve the device (id or name), if one was given ───────────
            device = None
            dev_id: Optional[int] = None
            if device_id is not None:
                device, err = self._resolve_device(device_id)
                if err:
                    return {"success": False, "error": err}
                dev_id = device.id

            # ── Resolve the owning plugin ──────────────────────────────────
            if not plugin_id:
                if device is None:
                    return {
                        "success": False,
                        "error": ("Pass device_id (the action's device) or plugin_id "
                                  "(for a plugin-level action) so the owning plugin "
                                  "can be identified."),
                    }
                plugin_id = device.pluginId
                if not plugin_id:
                    return {
                        "success": False,
                        "error": (f"Device {dev_id} ('{device.name}') is not owned by a "
                                  f"plugin, so it has no plugin actions of its own. Pass "
                                  f"plugin_id for an action another plugin declares for "
                                  f"it, or use the built-in device tools."),
                    }

            else:
                plugin_id, err = self._plugin_id_for_action(plugin_id)
                if err:
                    return {"success": False, "error": err}

            # Claude Bridge's own actions would run on the plugin that is
            # serving this very request, and with waitUntilDone it would wait
            # on itself (see docs/providers.md: never call back with
            # waitUntilDone=True).
            if plugin_id == _OWN_PLUGIN_ID:
                return {
                    "success": False,
                    "error": ("execute_device_action refuses Claude Bridge's own actions: "
                              "they would run inside the plugin answering this request, "
                              "which then waits on itself. Use the matching tool instead."),
                }

            # The action a plugin's own MCP tools run through, run from here,
            # would pass by the admin key and the confirm step those tools ask for.
            behind = self.provider_tools(plugin_id, action_type_id)
            if behind:
                return self._is_a_tool(action_type_id, behind)

            # An earlier action to this plugin that overran its deadline may
            # still be blocked inside it; each retry would leave one more
            # thread waiting on a plugin that is not answering.
            stuck = self._wait_for_stuck_action(plugin_id)
            if stuck:
                expiry_min = self.STUCK_EXPIRY_SECONDS / 60
                return {
                    "success": False,
                    "error": (f"That plugin ('{plugin_id}') is still busy with an earlier "
                              f"action ({stuck['label']}), started {stuck['seconds_ago']:.0f} s "
                              f"ago, so nothing was sent. Try again shortly. If the earlier "
                              f"action never finishes, Claude Bridge stops waiting for it "
                              f"{expiry_min:g} minutes after it started and sends again; "
                              f"restarting the plugin may free it sooner."),
                    "still_running": stuck["label"],
                }

            plugin = indigo.server.getPlugin(plugin_id)

            # getPlugin() with a WRONG id does not raise — it returns an object
            # whose isInstalled/isEnabled/isRunning are all False, which reads
            # exactly like a real outage. An empty pluginFolderPath is the only
            # thing that tells the two apart.
            if not plugin.pluginFolderPath:
                return {
                    "success": False,
                    "error": (f"No plugin is installed with id '{plugin_id}'. Check the "
                              f"id — a typo here looks identical to a stopped plugin."),
                    "suggestion": "Use list_plugins to see installed plugin ids",
                }

            if runs_provider_tools(plugin.pluginFolderPath, action_type_id):
                return self._is_a_tool(action_type_id, [])

            stopped = command_check.plugin_refusal(plugin_id)
            if stopped:
                return {
                    "success": False,
                    "error": stopped,
                    "plugin": {"id": plugin_id, "installed": True, "running": False,
                               "state": command_check.plugin_state(plugin_id)},
                    "suggestion": "Enable or restart the plugin, then retry",
                }

            # ── Check the call against the plugin's own Actions.xml ─────────
            declared = plugin_actions.read_plugin_actions(plugin.pluginFolderPath)
            validated = declared["available"]
            warnings: List[str] = []
            action_meta = None

            if validated:
                verdict = plugin_actions.check_call(
                    declared["actions"], action_type_id, dev_id, props
                )
                if not verdict["ok"]:
                    return {
                        "success": False,
                        "error": verdict["error"],
                        "plugin_id": plugin_id,
                        "available_actions": plugin_actions.summarise_actions(
                            declared["actions"]
                        ),
                    }
                warnings = verdict["warnings"]
                action_meta = verdict["action"]
                if device is not None and action_meta.get("device_action"):
                    fits = plugin_actions.device_filter_matches(
                        action_meta.get("device_filter", ""), plugin_id,
                        getattr(device, "pluginId", "") or "",
                        getattr(device, "deviceTypeId", "") or "")
                    if fits is False:
                        return {
                            "success": False,
                            "error": (f"'{action_type_id}' is declared for other devices "
                                      f"(deviceFilter '{action_meta.get('device_filter')}'), "
                                      f"not '{device.name}' ({dev_id}), so nothing was sent. "
                                      f"list_plugin_actions with this device shows the "
                                      f"actions that fit it."),
                            "plugin_id": plugin_id,
                            "device_filter": action_meta.get("device_filter"),
                        }
                    if fits is None:
                        warnings.append(
                            f"Could not tell whether '{device.name}' fits this action's "
                            f"deviceFilter ('{action_meta.get('device_filter')}'): it names an "
                            f"Indigo class or a props test. Re-read the device to see whether "
                            f"the action did anything.")
            else:
                warnings.append(
                    f"Could not check this call against the plugin's Actions.xml "
                    f"({declared['reason']}) — dispatching unguarded, so a wrong "
                    f"action id or a missing device would fail silently."
                )

            if device is not None and command_check.is_disabled(device):
                warnings.append(
                    f"Device '{device.name}' ({dev_id}) is disabled in Indigo. The action was "
                    f"sent, but the plugin may ignore it. enable_device switches it back on.")

            # ── Dispatch ───────────────────────────────────────────────────
            # Audit trail in the Indigo event log: an action fired by an AI
            # caller must be as visible afterwards as one fired from the UI.
            # The settings are named and their values left out: see _setting_names.
            target = f" on '{short_label(device.name)}' ({dev_id})" if device is not None else ""
            action_name = short_label(action_type_id)
            server_log(f"execute_device_action: '{action_name}'{target} via {plugin_id} "
                       f"[{_setting_names(props)}]")

            kwargs: Dict[str, Any] = {"waitUntilDone": bool(wait_until_done)}
            if dev_id is not None:
                kwargs["deviceId"] = dev_id
            if props:
                kwargs["props"] = props

            finished, returned, overrun = self._execute_with_deadline(
                plugin, action_type_id, kwargs, f"{plugin_id}:{action_name}{target}",
                plugin_id=plugin_id)
            if not finished:
                return overrun

            result: Dict[str, Any] = {
                "success": True,
                "plugin_id": plugin_id,
                "action_type_id": action_type_id,
                "device_id": dev_id,
                "device_name": device.name if device is not None else None,
                "props_sent": _props_echo(props, plugin_id),
                "wait_until_done": bool(wait_until_done),
                "validated_against_actions_xml": validated,
                # Most actions return nothing. A None here means "the plugin's
                # callback returned nothing", NOT "nothing happened" — read the
                # device's own state to confirm an effect.
                "plugin_returned": _shown_reply(self._plain(returned), plugin_id),
                "note": ("Dispatched. A plugin action reports success by changing "
                         "state, not by returning a value — re-read the device if "
                         "you need proof the effect landed."),
            }
            if returned is not None:
                # Some plugins answer: Majordomo's read-only actions return
                # their whole reply this way, and nothing else changes.
                result["note"] = ("Dispatched, and the plugin answered: its reply is in "
                                  "plugin_returned. Where the action should also change a "
                                  "device, re-read the device for proof the effect landed.")
            if not validated:
                # Nothing could check the id or the device need, and Indigo
                # drops a wrong one without a word.
                result["unverified"] = True
                result["note"] = ("Handed to the plugin unchecked: its Actions.xml could not "
                                  "be read, so a wrong action id or a device action sent "
                                  "without a device would have done nothing, with no error. "
                                  "Re-read the device or the plugin's state to see whether "
                                  "anything happened.")
                if returned is not None:
                    result["note"] += " The plugin did answer: its reply is in plugin_returned."
            if action_meta:
                result["action"] = {
                    "name": action_meta.get("name", ""),
                    "needs_device": action_meta.get("device_action", False),
                    "declared_props": action_meta.get("fields", []),
                }
            if warnings:
                result["warnings"] = warnings

            self.log_tool_outcome(
                "execute_device_action", True,
                f"{plugin_id}:{action_type_id}{target}",
            )
            return result

        except Exception as e:
            error_msg = f"Failed to execute '{action_type_id}' on '{plugin_id}': {e}"
            self.logger.error(error_msg, exc_info=True)
            self.log_tool_outcome("execute_device_action", False, error_msg)
            return {"success": False, "error": error_msg}

    def list_plugin_actions(
        self,
        plugin_id: Optional[str] = None,
        device_id: Optional[Any] = None,
        action_type_id: Optional[str] = None,
    ) -> Dict[str, Any]:
        """What execute_device_action can call, read from the plugin's Actions.xml.

        Indigo has no API that lists a plugin's actions, and executeAction does
        nothing, with no error, when the id is wrong or a device action gets no
        device. So the ids, whether each needs a device, and the fields each
        takes come from the bundle's own XML. Given a device, the list narrows
        to the actions whose deviceFilter fits it.
        """
        self.log_incoming_request(
            "list_plugin_actions",
            {"plugin_id": plugin_id, "device_id": device_id,
             "action_type_id": action_type_id},
        )
        if not indigo:
            return {"success": False, "error": "Indigo module not available"}

        device = None
        if device_id is not None:
            device, err = self._resolve_device(device_id)
            if err:
                return {"success": False, "error": err}
            if not device.pluginId and not plugin_id:
                return {"success": False,
                        "error": (f"Device {device.id} ('{device.name}') is not owned by a "
                                  f"plugin, so it has no plugin actions of its own. Pass "
                                  f"plugin_id to list the actions another plugin declares "
                                  f"for it, or use the built-in device tools.")}

        if not plugin_id and device is None:
            return {"success": False,
                    "error": "Pass plugin_id (bundle id or name) or device_id."}

        if plugin_id:
            entry, err = self._find_plugin(plugin_id)
            if err:
                return {"success": False, "error": err,
                        "suggestion": "Use list_plugins to see installed plugin ids"}
            # A device of another plugin, or of none, is fine: many actions
            # are declared for Indigo's own devices or another plugin's, and
            # each is judged below by its deviceFilter.
        else:
            try:
                plugins = self._scan_plugins(include_disabled=True)
            except Exception as exc:                               # noqa: BLE001
                return {"success": False,
                        "error": f"Could not list installed plugins: {exc}"}
            entry = next((p for p in plugins if p["id"] == device.pluginId), None)
            if entry is None:
                return {"success": False,
                        "error": (f"Device {device.id} ('{device.name}') belongs to "
                                  f"'{device.pluginId}', which is not installed, so "
                                  f"nothing can run its actions.")}

        pid = entry["id"]
        plugin = indigo.server.getPlugin(pid)
        state = self._run_state(plugin, entry)
        running = state["running"]
        try:
            enabled = bool(plugin.isEnabled())
        except Exception:                                          # noqa: BLE001
            enabled = entry.get("enabled")

        reply: Dict[str, Any] = {
            "success": True,
            "plugin_id": pid,
            "plugin_name": entry.get("name", ""),
            "version": entry.get("version", ""),
            "enabled": enabled,
            "running": running,
        }
        notes: List[str] = []
        if state["restart_needed"]:
            reply["running_version"] = state["running_version"]
            notes.append(self._restart_needed_note(state)
                         + " The actions below are read from the bundle on disk.")
        if running is False:
            notes.append("The plugin is not running, so execute_device_action will refuse "
                         "these until it is started.")
        if pid == _OWN_PLUGIN_ID:
            notes.append("These are Claude Bridge's own actions: execute_device_action "
                         "refuses them, because they would run inside the plugin answering "
                         "the request.")

        # The copy that runs is the one an action is sent to. A server that runs
        # a plugin from elsewhere may keep no Actions.xml there.
        declared = plugin_actions.read_plugin_actions(self._bundle_in_use(plugin, entry)["path"])
        if not declared["available"]:
            declared = plugin_actions.read_plugin_actions(entry.get("path", ""))
        if not declared["available"]:
            if declared["reason"] == "the plugin declares no Actions.xml":
                reply.update(count=0, actions=[], reason="The plugin declares no actions.")
                if notes:
                    reply["notes"] = notes
                return reply
            return {"success": False, "plugin_id": pid,
                    "error": f"Could not read this plugin's actions: {declared['reason']}"}

        actions = declared["actions"]
        if action_type_id:
            action_type_id = str(action_type_id).strip()
            if action_type_id not in actions:
                return {"success": False, "plugin_id": pid,
                        "error": f"'{action_type_id}' is not an action this plugin declares.",
                        "available_actions": sorted(actions)}

        listed: List[Dict[str, Any]] = []
        left_out = 0
        for aid in sorted(actions):
            if action_type_id and aid != action_type_id:
                continue
            meta = actions[aid]
            item: Dict[str, Any] = {
                "action_type_id": aid,
                "name": meta.get("name", ""),
                "needs_device": meta.get("device_action", False),
            }
            if meta.get("device_filter"):
                item["device_filter"] = meta["device_filter"]
            if meta.get("ui_path") == "hidden":
                # Not in the client's menus; meant to be called from code.
                item["hidden"] = True
            elif meta.get("ui_path"):
                item["menu"] = meta["ui_path"]
            item["props"] = meta.get("field_details", [])
            if meta.get("uses_template"):
                item["props_note"] = ("The dialog is pulled in from a template file, so some "
                                      "fields may be missing from this list.")
            elif not meta.get("has_config_ui") and meta.get("ui_path") == "hidden":
                # A visible action with no dialog takes nothing; a hidden one is
                # called from code and often reads props its XML never declares.
                item["props_note"] = ("Hidden action with no dialog: it may still read props "
                                      "that the XML does not declare. The plugin's own "
                                      "documentation says which.")
            if device is not None:
                if not meta.get("device_action"):
                    if action_type_id:
                        # Asked for by id: show it, and say it takes no device.
                        notes.append(f"'{action_type_id}' is a plugin-level action: call it "
                                     f"with plugin_id and no device_id.")
                        listed.append(item)
                    else:
                        left_out += 1
                    continue
                fits = plugin_actions.device_filter_matches(
                    meta["device_filter"], pid, device.pluginId,
                    getattr(device, "deviceTypeId", ""))
                if fits is False and not action_type_id:
                    left_out += 1
                    continue
                item["fits_device"] = fits
            listed.append(item)

        reply["count"] = len(listed)
        reply["actions"] = listed
        if device is not None:
            reply["device"] = {"id": device.id, "name": device.name,
                               "type": getattr(device, "deviceTypeId", "")}
            if left_out:
                notes.append(f"{left_out} action(s) left out: plugin-level ones, and device "
                             f"actions whose deviceFilter does not fit this device type.")
            if any(a.get("fits_device") is None for a in listed):
                notes.append("fits_device null means the deviceFilter names an Indigo "
                             "class or a props test, which this tool cannot judge.")
            if action_type_id and listed and listed[0].get("fits_device") is False:
                notes.append(f"'{action_type_id}' is declared for other device types "
                             f"({listed[0].get('device_filter')}), not this one.")
        notes.append("Call one with execute_device_action: device_id for an action that "
                     "needs a device, props as strings except a checkbox (true/false).")
        reply["notes"] = notes
        return reply

    # How long the request thread waits for a plugin action. It is Indigo's
    # web-server thread too, so the same cap as a plugin-provided tool's call
    # (external_tools/dispatch.py) and a long Python run (exec_lock).
    ACTION_DEADLINE_SECONDS = MAX_WAIT_SECONDS

    # A later action to a plugin busy with an overrun one waits this long for
    # it to finish before being refused (audit D9), and an overrun action
    # older than STUCK_EXPIRY_SECONDS no longer blocks the plugin: one that
    # never returns would otherwise shut that plugin off from Claude Bridge
    # until a restart. At most one abandoned thread per plugin per expiry.
    STUCK_GRACE_SECONDS  = 2.0
    STUCK_EXPIRY_SECONDS = 600.0

    def _stuck_action(self, plugin_id: str) -> Optional[Dict[str, Any]]:
        """The earlier overrun action to this plugin that is still running, if
        any. One past STUCK_EXPIRY_SECONDS is forgotten, with a warning."""
        with self._stuck_lock:
            entry = self._stuck_actions.get(plugin_id)
            if entry and time.monotonic() - entry["since"] > self.STUCK_EXPIRY_SECONDS:
                self._stuck_actions.pop(plugin_id, None)
                self.logger.warning(
                    f"execute_device_action {entry['label']} has not finished after "
                    f"{self.STUCK_EXPIRY_SECONDS / 60:g} minutes; no longer holding back "
                    f"later actions to {plugin_id}")
                entry = None
        if not entry:
            return None
        return {"label": entry["label"], "seconds_ago": time.monotonic() - entry["since"]}

    def _wait_for_stuck_action(self, plugin_id: str) -> Optional[Dict[str, Any]]:
        """As _stuck_action, after waiting up to STUCK_GRACE_SECONDS for an
        overrun action to finish. Never waits longer than that."""
        deadline = time.monotonic() + self.STUCK_GRACE_SECONDS
        stuck = self._stuck_action(plugin_id)
        while stuck and time.monotonic() < deadline:
            time.sleep(0.05)
            stuck = self._stuck_action(plugin_id)
        return stuck

    def _execute_with_deadline(self, plugin, action_type_id: str, kwargs: Dict[str, Any],
                               label: str, plugin_id: str = ""):
        """plugin.executeAction on a short-lived thread, waited on for at most
        ACTION_DEADLINE_SECONDS. executeAction has no timeout of its own, so a
        slow or hung action with waitUntilDone=True used to hold Indigo's web
        server for as long as it took. Returns (finished, returned, overrun
        reply). An action still going at the deadline cannot be cancelled: it
        is left to finish, and its outcome is logged when it lands."""
        slot: Dict[str, Any] = {}
        call_id = f"act-{uuid.uuid4().hex[:12]}"
        handoff = threading.Lock()
        started = time.monotonic()

        def _run():
            try:
                slot["value"] = plugin.executeAction(action_type_id, **kwargs)
            except Exception as exc:          # noqa: BLE001 — reported below
                slot["exception"] = exc
            with handoff:
                slot["done"] = True
                abandoned = slot.get("abandoned", False)
            if abandoned:
                with self._stuck_lock:
                    if self._stuck_actions.get(plugin_id, {}).get("token") is slot:
                        self._stuck_actions.pop(plugin_id, None)
                try:
                    elapsed = time.monotonic() - started
                    if "exception" in slot:
                        self.logger.warning(f"execute_device_action {label} finished after "
                                            f"{elapsed:.0f}s, after its reply had gone back, "
                                            f"and FAILED: {slot['exception']}")
                    else:
                        # Straight to the event log, whatever the plugin's log
                        # level: the overrun reply told the caller to look there.
                        server_log(f"execute_device_action {label} finished after "
                                   f"{elapsed:.0f}s, after its reply had gone back")
                except Exception:             # noqa: BLE001 — never kill the thread
                    pass
                # The change log has this call down as still running: give it
                # its end, and drop the cached reads the action may have changed.
                if self.late_outcome_listener is not None:
                    try:
                        failure = slot.get("exception")
                        self.late_outcome_listener(
                            tool="execute_device_action", call_id=call_id,
                            ok=failure is None,
                            error=None if failure is None else str(failure) or repr(failure),
                            seconds=time.monotonic() - started)
                    except Exception as exc:  # noqa: BLE001
                        self.logger.debug(f"Could not record the end of {label}: {exc}")

        worker = threading.Thread(target=_run, name=f"device-action-{action_type_id}",
                                  daemon=True)
        worker.start()
        worker.join(self.ACTION_DEADLINE_SECONDS)
        with handoff:
            finished = slot.get("done", False)
            if not finished:
                slot["abandoned"] = True
                with self._stuck_lock:
                    self._stuck_actions[plugin_id] = {"label": label, "since": started,
                                                 "token": slot}
        if not finished:
            deadline = self.ACTION_DEADLINE_SECONDS
            self.logger.warning(f"⏱ execute_device_action {label} still running after "
                                f"{deadline:g}s — replying now so the web server is not held")
            return False, None, {
                "success": False,
                "status": "running",
                "call_id": call_id,
                "timed_out": True,
                "still_running": True,
                "elapsed_seconds": round(time.monotonic() - started, 1),
                "error": (f"The action did not finish within {deadline:g}s, so Claude Bridge "
                          f"stopped waiting rather than hold Indigo's web server. It may "
                          f"still be running inside the plugin and cannot be cancelled, so "
                          f"its effect may yet land. Its outcome is written to the event "
                          f"log and to the change log (change_log) when it finishes; check "
                          f"that, or re-read the device, before trying again."),
            }
        if "exception" in slot:
            raise slot["exception"]
        return True, slot.get("value"), None

    def _resolve_device(self, device_id: Any):
        """A device by numeric id or name. Returns (device, error). The confirm
        step calls this too, so what it checks is what runs."""
        return names.resolve(indigo.devices, device_id, "device")

    @staticmethod
    def _plain(value):
        """Make a plugin's return value JSON-safe, at any depth.

        indigo.Dict and indigo.List are not dict or list subclasses. The old
        version here knew a dict by items() and a list by isinstance, so every
        indigo.List in a reply came back as Indigo's printed text
        ("automations : (list) / Item : (dict) ...") instead of a JSON list
        (measured 07-12-2026 with Majordomo's list action on Indigo 2025.2).
        to_plain knows each by behaviour, as raw_server_request already does.
        """
        return to_plain(value)

    def get_plugin_status(self, plugin_id: str, include_prefs: bool = False) -> Dict[str, Any]:
        """
        Get detailed plugin status.

        Args:
            plugin_id: The plugin's bundle id, name or folder name
            include_prefs: Also return the plugin's saved settings, with
                credential values hidden (common/plugin_prefs.py)

        Returns:
            Dictionary with plugin status information
        """
        try:
            if not indigo:
                return {
                    "success": False,
                    "error": "Indigo module not available",
                }

            # Confirm the plugin EXISTS before reporting on it. getPlugin() hands
            # back a live-looking PluginInfo for any string, so a typo'd or
            # uninstalled bundle id used to return success with enabled=False and
            # displayName "Unknown" — indistinguishable from a plugin that really
            # is installed and disabled. Same check the old get_plugin_by_id gained in
            # v2.10.1; this sibling was missed.
            installed, error = self._find_plugin(plugin_id)
            if error:
                return {
                    "success": False,
                    "error": error,
                    "suggestion": "Use list_plugins to see the installed bundle ids.",
                }
            plugin_id = installed["id"]

            # Get plugin from Indigo API
            plugin = indigo.server.getPlugin(plugin_id)
            state = self._run_state(plugin, installed)

            # Extract status information
            status = {
                "id": plugin_id,
                "enabled": plugin.isEnabled(),
                # enabled only says it SHOULD run, and running that its process
                # is up. A plugin whose startup() failed is still both (measured
                # on Indigo 2026.1): last_restart reads the log for that.
                "running": state["running"],
                "displayName": getattr(plugin, "pluginDisplayName", "Unknown"),
                # `version` is the bundle on disk, as it always was here; the
                # code that is running can be older until a restart.
                "version": installed.get("version", "Unknown"),
                "running_version": state["running_version"],
                "restart_needed": state["restart_needed"],
                "path": installed.get("path", "Unknown"),
            }
            status["name"] = installed.get("name", status["displayName"])
            notes = []
            if state["running_from"]:
                status["running_from"] = state["running_from"]
                notes.append("This server runs the plugin from another folder (running_from); "
                             "version and path are those of the copy in Plugins.")
            if state["restart_needed"]:
                notes.append(self._restart_needed_note(state))
            if notes:
                status["note"] = " ".join(notes)
            restart = self._last_restart(plugin_id, state["running"], status["enabled"])
            if restart:
                status["last_restart"] = restart

            reply: Dict[str, Any] = {"success": True, "status": status}
            if include_prefs:
                from ...common import plugin_prefs
                saved = plugin_prefs.read(plugin_id)
                if "error" in saved:
                    reply["prefs_error"] = saved["error"]
                else:
                    reply["prefs"] = saved["prefs"]
                    if saved["hidden"]:
                        reply["prefs_hidden"] = saved["hidden"]
                    reply["prefs_note"] = ("As last saved to disk. Values named like a "
                                           "credential, or marked secure in PluginConfig.xml, "
                                           "are hidden.")
                    if not saved["secure_fields_read"]:
                        reply["prefs_note"] = (
                            "As last saved to disk. Which settings the plugin marks secure "
                            "could not be read, so only values named like a credential are "
                            "hidden: another secret may be showing here.")
            return reply

        except AttributeError as e:
            error_msg = f"Plugin '{plugin_id}' not found: {e}"
            self.logger.error(error_msg)
            return {
                "success": False,
                "error": error_msg,
                "suggestion": "Use list_plugins to see available plugins",
            }
        except Exception as e:
            error_msg = f"Failed to get status for plugin '{plugin_id}': {e}"
            self.logger.error(error_msg, exc_info=True)
            return {"success": False, "error": error_msg}

    @staticmethod
    def _is_running(plugin) -> Any:
        """plugin.isRunning(), or None when this Indigo cannot say."""
        try:
            return bool(plugin.isRunning())
        except Exception:
            return None

    @staticmethod
    def _plugin_info(plugin_id: str) -> Any:
        """Indigo's answer about a plugin as it is now (the object is a
        snapshot, so ask each time), or None when it gives none."""
        try:
            return indigo.server.getPlugin(plugin_id)
        except Exception:                                          # noqa: BLE001
            return None

    @classmethod
    def _run_state(cls, plugin: Any, entry: Dict[str, Any]) -> Dict[str, Any]:
        """running (None when unknown), the version that is running, and
        whether the bundle a restart would load is a different one.
        restart_needed is None when either version is not known, and
        running_from is "" unless the plugin runs from another folder than the
        installed bundle's."""
        running = cls._is_running(plugin)
        in_use = cls._bundle_in_use(plugin, entry)
        try:
            loaded = _text(plugin.pluginVersion) if running else ""
        except Exception:                                          # noqa: BLE001
            loaded = ""
        disk = _text(in_use["version"])
        disk = "" if disk == "Unknown" else disk
        if running is False:
            needed: Optional[bool] = False
        else:
            needed = (loaded != disk) if loaded and disk else None
        return {"running": running, "running_version": loaded or None,
                "restart_needed": needed, "version_on_disk": disk,
                "running_from": in_use["path"] if in_use["elsewhere"] and running else ""}

    @staticmethod
    def _bundle_in_use(plugin: Any, entry: Dict[str, Any]) -> Dict[str, Any]:
        """The path and version of the bundle a restart loads: the installed
        one, unless the server says it runs the plugin from another folder.
        Comparing that running copy with the one in Plugins asked for a restart
        that would change nothing."""
        path = entry.get("path") or ""
        used = _text(getattr(plugin, "pluginFolderPath", ""))
        if not used or not path or os.path.realpath(used) == os.path.realpath(path):
            return {"path": path, "version": entry.get("version"), "elsewhere": False}
        try:
            version = read_bundle(used)["version"]
        except Exception:                                          # noqa: BLE001
            version = ""
        return {"path": used, "version": version, "elsewhere": True}

    @staticmethod
    def _restart_needed_note(state: Dict[str, Any]) -> str:
        return (f"Version {state['running_version']} is running and {state['version_on_disk']} is "
                f"on disk: it needs a restart to load it.")

    def _last_restart(self, plugin_id: str, running: Any,
                      enabled: Any) -> Optional[Dict[str, Any]]:
        """How the last restart asked for here has gone, while it is recent,
        with what the plugin has logged and how often it has died since."""
        watch = self._restarts.get(plugin_id)
        if watch is None:
            return None
        ago = time.monotonic() - watch["asked"]
        if ago > self.RESTART_REMEMBERED:
            self._restarts.pop(plugin_id, None)
            return None
        try:
            seen = self._read_restart(watch)
        except Exception:                                          # noqa: BLE001
            return {"asked_seconds_ago": round(ago),
                    "message": "The event log could not be read to see how it went."}
        stage = self._stage_now(seen, running, ago)
        out: Dict[str, Any] = {"asked_seconds_ago": round(ago), "stage": stage}
        if seen["ignored"]:
            out["restart_ignored"] = True
        else:
            out.update(errors=seen["errors"], warnings=seen["warnings"])
            if seen["not_read"]:
                out.update(errors=seen["errors"] or None, warnings=seen["warnings"] or None,
                           log_not_read=seen["not_read"])
            if seen["crashes"]:
                out["crashes_since_restart"] = seen["crashes"]
            if seen["startup_error"]:
                out["startup_error"] = seen["startup_error"]
        if not enabled:
            # Only an enabled plugin can be restarted, so this came after it.
            out["stage"] = "switched off"
            out["message"] = f"{watch['names'][-1]} has been switched off since this restart."
        elif stage != "started" or seen["ignored"] or seen["errors"] or seen["warnings"] \
                or seen["crashes"] or seen["not_read"]:
            out["message"] = self._restart_verdict(watch, seen, stage, running, round(ago),
                                                   waited=False)[1]
            if seen["errors"] or seen["warnings"]:
                out["message"] += (f" query_event_log with source '{watch['names'][-1]}' and level "
                                   f"'warnings' shows what it logged.")
        return out

    def installed_plugins(self) -> List[Dict]:
        """Every installed plugin, disabled ones included, for a caller that
        looks one up among them. Raises when they cannot be read."""
        plugins = self._scan_plugins(include_disabled=True)
        if not plugins:
            raise RuntimeError("no plugin was found in Indigo's folders")
        return plugins

    def _find_plugin(self, wanted: Any, partial: bool = True) -> Tuple[Optional[Dict], str]:
        """(the installed plugin meant, "") or (None, why): find_plugin over a
        fresh look at both plugin folders. When the folders cannot be read,
        Indigo is asked about the id instead, so that is never "not found"."""
        try:
            plugins = self._scan_plugins(include_disabled=True)
            why = "" if plugins else "no plugin was found in Indigo's folders"
        except Exception as exc:                                   # noqa: BLE001
            plugins, why = [], str(exc)
        if not why:
            return find_plugin(plugins, wanted, partial=partial)
        plugin = self._plugin_info(str(wanted).strip())
        path = _text(getattr(plugin, "pluginFolderPath", ""))
        if not path:
            return None, (f"Could not look '{wanted}' up, because the installed plugins could "
                          f"not be read ({why}).")
        return {"id": str(wanted).strip(), "name": _text(getattr(plugin, "pluginDisplayName", "")),
                "version": "Unknown", "path": path}, ""

    def _plugin_id_for_action(self, plugin_id: Any) -> Tuple[str, str]:
        """(bundle id, "") for execute_device_action's plugin_id, which may be a
        name. Exact names only, since this drives hardware. Something that
        fits no plugin goes back unchanged, for the caller's own check."""
        text = str(plugin_id).strip()
        if text.lower() == _OWN_PLUGIN_ID:
            return _OWN_PLUGIN_ID, ""
        if _text(getattr(self._plugin_info(text), "pluginFolderPath", "")):
            return text, ""
        entry, error = self._find_plugin(text, partial=False)
        if entry:
            return entry["id"], ""
        return text, error if "matches several" in error else ""

    def _scan_plugins(self, include_disabled: bool) -> List[Dict]:
        """
        Scan file system for plugins.

        Args:
            include_disabled: Whether to include disabled plugins

        Returns:
            List of plugin dictionaries
        """
        if not indigo:
            raise RuntimeError("Indigo module not available")

        install_path = indigo.server.getInstallFolderPath()
        return self.scanner.scan_plugins(install_path, include_disabled)
