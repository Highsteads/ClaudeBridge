"""
Plugin Control Handler

Provides MCP tools for managing Indigo plugins.
"""

import json
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import indigo
except ImportError:
    indigo = None

from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...common import command_check, names, plugin_actions
from ...common.exec_lock import MAX_WAIT_SECONDS
from ...common.indigo_plain import to_plain
from ...common.text_safety import server_log, short_label
from ...external_tools.discovery import runs_provider_tools
from ..base_handler import BaseToolHandler
from .plugin_scanner import PluginScanner

# Restarting ClaudeBridge from within its own MCP session tears down the very
# connection serving the request (IWS goes dark for several minutes). Refuse it.
_OWN_PLUGIN_ID = "com.clives.indigoplugin.claudebridge"

# How much of one prop value the reply echoes back and the event log line
# shows. The plugin always gets the whole value: this only stops a large one
# (a 250 KB automation spec, measured 07-12-2026 with Majordomo) coming back
# in full in the reply and landing in the event log as a 250,000-character line.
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


def _log_value(value: Any, secure: frozenset = frozenset()) -> str:
    """One prop value as the event log line shows it, never longer than the limit and a note.

    The prop's own name is checked by the caller (_is_secret_prop). A
    credential can also sit inside the value - {"cfg": {"password": ...}} or
    JSON text holding an apiKey - so the value goes through the same nested
    masker the device and settings tools use before it is printed. If that
    check fails, the value is not printed at all.
    """
    from ...common import device_props
    try:
        value = device_props.mask_tree(value, secure,
                                       is_secret=device_props.is_secret_action_name)
    except Exception:                                              # noqa: BLE001
        return "<not shown: it could not be checked for credentials>"
    text = repr(value)
    if len(text) <= _ECHO_LIMIT:
        return text
    return f"{text[:_ECHO_LIMIT]}... ({len(text)} characters)"


def _is_secret_prop(key: Any) -> bool:
    """A prop whose value must not be written to the event log: the shared rule
    for an action's fields, which knows the codes locks use."""
    from ...common.device_props import is_secret_action_name
    return is_secret_action_name(key)


def _shown_props(props: Any, plugin_id: str) -> Tuple[str, Dict[str, Any]]:
    """The props of an action as the event log line shows them, and as the
    reply echoes them, with credentials masked in both. If they cannot be
    checked, no value is shown."""
    from ...common import device_props
    props = props or {}
    secure = device_props._secure_fields(plugin_id, "Actions.xml")
    line = ", ".join(
        f"{short_label(k)}=" + ("***" if str(k) in secure or (
            _is_secret_prop(k) and not device_props.is_token_count(k, v))
            else _log_value(v, secure))
        for k, v in sorted(props.items()))
    try:
        echo = {k: _echo_value(v) for k, v in
                device_props.redact_action_props(props, plugin_id).items()}
    except Exception:                                              # noqa: BLE001
        echo = {k: "<not shown: it could not be checked for credentials>" for k in props}
    return line, echo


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

    # Bundle scan cache. Was 60 minutes, which left a freshly installed or
    # bumped plugin reading "not found" or its old version for up to an hour.
    # The scan is a directory walk plus one Info.plist per bundle.
    CACHE_DURATION = 30

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None,
        provider_tools: Optional[Callable[[str, str], List[str]]] = None
    ):
        """
        Initialize the plugin control handler.

        Args:
            data_provider: Data provider instance
            logger: Logger instance
            provider_tools: (plugin id, action id) -> the plugin-provided tools
                that run through that action
        """
        super().__init__(tool_name="plugin_control", logger=logger)
        self.data_provider = data_provider
        self.provider_tools = provider_tools or (lambda plugin_id, action_id: [])
        self.scanner = PluginScanner(logger or self.logger)
        self._plugin_cache = {}  # {cache_key: (timestamp, data)}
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
            # Check cache
            plugins = self._get_cached_plugins(include_disabled)

            return {
                "success": True,
                "plugins": plugins,
                "count": len(plugins),
                "include_disabled": include_disabled,
            }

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

    def restart_plugin(self, plugin_id: str, wait_seconds: Any = None) -> Dict[str, Any]:
        """
        Restart an Indigo plugin and, unless wait_seconds is 0, wait for it to
        come back and report what it logged on the way.

        Args:
            plugin_id: Plugin bundle identifier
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

            # Refuse to restart ourselves — it kills the in-flight MCP session
            # mid-response and blacks out IWS for minutes.
            if plugin_id == _OWN_PLUGIN_ID:
                return {
                    "success": False,
                    "error": ("Refusing to restart ClaudeBridge from within its own MCP "
                              "session — restart it from the Indigo Plugins menu instead."),
                }

            # getPlugin() returns a live-looking object for ANY string, so a
            # mistyped id used to be reported as "not enabled". Check the
            # installed bundles first, as get_plugin_status does.
            if not self._is_installed(plugin_id):
                return {
                    "success": False,
                    "error": f"Plugin '{plugin_id}' not found",
                    "suggestion": "Use list_plugins to see the installed bundle ids.",
                }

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
            from ...common import restart_watch
            from ..log_query.log_query_handler import _log_root
            log_root = _log_root()
            position = restart_watch.log_position(log_root)
            self.logger.info(f"Restarting plugin: {plugin_id}")
            plugin.restart(waitUntilDone=False)

            # Invalidate plugin cache
            self._invalidate_cache()

            reply: Dict[str, Any] = {
                "success": True,
                "message": f"Plugin '{plugin_id}' restart requested",
                "plugin_id": plugin_id,
            }
            if wait <= 0:
                return reply
            reply.update(self._watch_restart(
                log_root, position, getattr(plugin, "pluginDisplayName", "") or plugin_id,
                wait))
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
            error_msg = f"Failed to restart plugin '{plugin_id}': {e}"
            self.logger.error(error_msg, exc_info=True)
            return {"success": False, "error": error_msg}

    def _watch_restart(self, log_root: str, position, display_name: str,
                       wait: float) -> Dict[str, Any]:
        """Poll the log until the plugin has started (plus a short settle for
        startup errors) or the wait runs out, and summarise its lines."""
        from ...common import restart_watch
        began = time.monotonic()
        deadline = began + wait
        settle_until = None
        while True:
            summary = restart_watch.summarise(
                restart_watch.read_since(log_root, position), display_name)
            now = time.monotonic()
            if summary["started"] and settle_until is None:
                settle_until = min(deadline, now + self.RESTART_SETTLE)
            if (settle_until is not None and now >= settle_until) or now >= deadline:
                break
            time.sleep(0.25)
        elapsed = round(time.monotonic() - began, 1)
        out: Dict[str, Any] = {
            "started":         summary["started"],
            "running_version": summary["version"],
            "errors":          summary["errors"],
            "warnings":        summary["warnings"],
            "waited_seconds":  elapsed,
            "log":             summary["log"][-40:],
        }
        if summary["started"]:
            out["message"] = (f"{display_name} restarted"
                              + (f" as {summary['version']}" if summary["version"] else "")
                              + (f", logging {summary['errors']} error(s)"
                                 if summary["errors"] else ""))
        else:
            out["message"] = (f"{display_name} had not logged 'Started plugin' after "
                              f"{elapsed}s. It may still be starting — check "
                              f"get_plugin_status, or query_event_log with "
                              f"source='{display_name}'.")
        return out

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
            target = f" on '{device.name}' ({dev_id})" if device is not None else ""
            # Values of credential-shaped props are masked: Lock Manager's
            # Actions.xml has a userPin field, and this line lands in the event
            # log file on disk, where query_event_log and Log_Error_Watch read it.
            prop_desc, props_echo = _shown_props(props, plugin_id)
            server_log(
                f"execute_device_action: '{action_type_id}'{target} via {plugin_id}"
                + (f" [{prop_desc}]" if prop_desc else " [no props]")
            )

            kwargs: Dict[str, Any] = {"waitUntilDone": bool(wait_until_done)}
            if dev_id is not None:
                kwargs["deviceId"] = dev_id
            if props:
                kwargs["props"] = props

            finished, returned, overrun = self._execute_with_deadline(
                plugin, action_type_id, kwargs, f"{plugin_id}:{action_type_id}{target}",
                plugin_id=plugin_id)
            if not finished:
                return overrun

            result: Dict[str, Any] = {
                "success": True,
                "plugin_id": plugin_id,
                "action_type_id": action_type_id,
                "device_id": dev_id,
                "device_name": device.name if device is not None else None,
                "props_sent": props_echo,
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

        try:
            plugins = self._get_cached_plugins(include_disabled=True)
        except Exception as exc:                                   # noqa: BLE001
            return {"success": False, "error": f"Could not list installed plugins: {exc}"}

        if plugin_id:
            entry, err = self._match_plugin(plugins, str(plugin_id).strip())
            if err:
                return {"success": False, "error": err,
                        "suggestion": "Use list_plugins to see installed plugin ids"}
            # A device of another plugin, or of none, is fine: many actions
            # are declared for Indigo's own devices or another plugin's, and
            # each is judged below by its deviceFilter.
        else:
            entry = next((p for p in plugins if p["id"] == device.pluginId), None)
            if entry is None:
                return {"success": False,
                        "error": (f"Device {device.id} ('{device.name}') belongs to "
                                  f"'{device.pluginId}', which is not installed, so "
                                  f"nothing can run its actions.")}

        pid = entry["id"]
        plugin = indigo.server.getPlugin(pid)
        running = self._is_running(plugin)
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
        if running is False:
            notes.append("The plugin is not running, so execute_device_action will refuse "
                         "these until it is started.")
        if pid == _OWN_PLUGIN_ID:
            notes.append("These are Claude Bridge's own actions: execute_device_action "
                         "refuses them, because they would run inside the plugin answering "
                         "the request.")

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

    @staticmethod
    def _match_plugin(plugins: List[Dict], wanted: str):
        """Bundle id, or a display name: exact first, then one partial match.
        Returns (entry, error); two or more partial matches is a refusal."""
        for p in plugins:
            if p["id"] == wanted:
                return p, ""
        low = wanted.strip().lower()
        same = ([p for p in plugins if p["id"].lower() == low]
                or names.called(plugins, wanted))
        if len(same) == 1:
            return same[0], ""
        if same:
            return None, (f"{len(same)} plugins are called '{wanted}': "
                          f"{', '.join(sorted(p['id'] for p in same))}. Give the bundle id.")
        hits = [p for p in plugins if low in str(p.get("name", "")).lower()
                or low in p["id"].lower()]
        if len(hits) == 1:
            return hits[0], ""
        if hits:
            listed = ", ".join(sorted(f"{p.get('name')} ({p['id']})" for p in hits))
            return None, f"'{wanted}' matches several plugins: {listed}. Give the bundle id."
        return None, f"No installed plugin matches '{wanted}'."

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
                "timed_out": True,
                "still_running": True,
                "elapsed_seconds": round(time.monotonic() - started, 1),
                "error": (f"The action did not finish within {deadline:g}s, so Claude Bridge "
                          f"stopped waiting rather than hold Indigo's web server. It may "
                          f"still be running inside the plugin and cannot be cancelled, so "
                          f"its effect may yet land. Its outcome is written to the Claude "
                          f"Bridge event log when it finishes; check that, or re-read the "
                          f"device, before trying again."),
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
            plugin_id: Plugin bundle identifier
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
            installed = None
            try:
                for p in self._get_cached_plugins(include_disabled=True):
                    if p["id"] == plugin_id:
                        installed = p
                        break
            except Exception:
                installed = None

            if installed is None:
                return {
                    "success": False,
                    "error": f"Plugin '{plugin_id}' not found",
                    "suggestion": "Use list_plugins to see the installed bundle ids.",
                }

            # Get plugin from Indigo API
            plugin = indigo.server.getPlugin(plugin_id)

            # Extract status information
            status = {
                "id": plugin_id,
                "enabled": plugin.isEnabled(),
                # enabled only says it SHOULD run; a plugin that died in
                # startup() is still enabled. This is the field that answers
                # "did the restart work" (2.27.3).
                "running": self._is_running(plugin),
                "displayName": getattr(plugin, "pluginDisplayName", "Unknown"),
                "version": installed.get("version", "Unknown"),
                "path": installed.get("path", "Unknown"),
            }
            status["name"] = installed.get("name", status["displayName"])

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

    def _is_installed(self, plugin_id: str) -> bool:
        try:
            return any(p["id"] == plugin_id
                       for p in self._get_cached_plugins(include_disabled=True))
        except Exception:
            return True   # cannot tell: let Indigo's own call decide

    # Private methods for caching

    def _get_cached_plugins(self, include_disabled: bool) -> List[Dict]:
        """
        Get plugins from cache or scan file system.

        Args:
            include_disabled: Whether to include disabled plugins

        Returns:
            List of plugin dictionaries
        """
        cache_key = f"plugins_{include_disabled}"

        # Check cache
        if cache_key in self._plugin_cache:
            timestamp, data = self._plugin_cache[cache_key]
            age = time.time() - timestamp

            if age < self.CACHE_DURATION:
                self.logger.debug(f"Using cached plugin list (age: {age:.1f}s)")
                return data
            else:
                self.logger.debug("Plugin cache expired, rescanning file system")

        # Cache miss or expired - scan file system
        data = self._scan_plugins(include_disabled)

        # Store in cache
        self._plugin_cache[cache_key] = (time.time(), data)

        return data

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

    def _invalidate_cache(self):
        """Invalidate all plugin caches."""
        if self._plugin_cache:
            self.logger.debug("Plugin cache invalidated due to restart operation")
            self._plugin_cache.clear()
