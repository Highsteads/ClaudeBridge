#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugins.py
# Description: Plugin tools — listing, status, update checks, development
#              checks, restarts and running a plugin's own actions.
# Author:      CliveS & Claude Opus 5.5
# Date:        23-09-2026
# Version:     1.0

from typing import Any, Dict

from ..common.exec_lock import MAX_WAIT_SECONDS
from ..common.outcome import succeeded
from ..registry import tool
from ._schema import boolean, coerce_bool, id_or_name, number, refuse, string

_PLUGIN_NAME = string("Plugin name, bundle id or .indigoPlugin folder name")


# Not cacheable: nothing tells Claude Bridge when a plugin is installed, updated,
# switched on or off, or crashes.
@tool("list_plugins", scope="read",
      description=("Installed plugins: version (the bundle on disk), enabled and running (null "
                   "when not known). not_running names those that are enabled and yet not "
                   "running; restart_needed those running an older or newer version than the "
                   "one on disk."),
      properties={"include_disabled": boolean("Whether to include disabled plugins "
                                              "(default: False)")})
def list_plugins(ctx, include_disabled=False):
    return ctx.plugin_control_handler.list_plugins(include_disabled)


@tool("get_plugin_status", scope="read", redact_output=True,
      description=("One installed plugin: enabled, running (enabled only says it SHOULD run, "
                   "and running that its process is up: a plugin whose startup() failed is still "
                   "both, so read its errors in the event log), version (the bundle on "
                   "disk), running_version, restart_needed when the two differ, and how a "
                   "restart asked for in the last ten minutes went (last_restart, with the "
                   "errors, warnings and crashes since). A plugin that is not "
                   "installed is an error, not a disabled plugin. "
                   "include_prefs=true adds the plugin's saved settings (its Configure "
                   "dialog values, as last saved to disk) with passwords, keys and tokens "
                   "hidden. Never cached."),
      properties={"plugin_id": string("Plugin bundle id (e.g. "
                                      "'com.clives.indigoplugin.claudebridge'), name or "
                                      "folder name"),
                  "include_prefs": boolean("Also return the plugin's saved settings, "
                                           "credentials hidden (default false)")},
      required=["plugin_id"])
def get_plugin_status(ctx, plugin_id, include_prefs=False):
    return ctx.plugin_control_handler.get_plugin_status(
        plugin_id, include_prefs=coerce_bool(include_prefs))


@tool("check_plugin_updates", scope="read",
      description=("Which installed plugins, disabled ones included, have a compatible update in "
                   "the Plugin Store. not_checked names those Indigo gives no latest version "
                   "for; updates_available is null when nothing could be checked. "
                   "incompatible_updates need another version of Indigo."))
def check_plugin_updates(ctx):
    return ctx.extended_tools_handler.check_plugin_updates()


_CHECKS = {
    "xml":      "plugin_validate_xml",
    "html":     "plugin_node_check_html",
    "lint":     "plugin_lint",
    "diff":     "plugin_diff_source_vs_installed",
    "packages": "plugin_show_packages_versions",
}


@tool("plugin_check", scope="read", redact_output=True,
      description=(
          "Development checks on one plugin, keyed by check in the reply. A failing check does "
          "not stop the others. xml: Devices/Actions/Events/MenuItems/PluginConfig.xml for a "
          "repeated item, state or dialog field id, a state id Indigo cannot use, a "
          "visibleBindingId with no such field, a space in a uiPath, and a named method not "
          "found in the plugin's own files. html: `node --check` on inline scripts under "
          "Contents/Resources, with the error and its page line. lint: plugin.py for a text "
          "file opened without an encoding, print(), a hardcoded Indigo version path, a global in a "
          "callback, time.sleep() or an except hiding StopThread in runConcurrentThread, "
          "a deviceUpdated with no loop guard, and gaps in the header. diff: the source "
          "repo bundle against the installed one (stale assets, version mismatch); it skips "
          "Contents/Packages. packages: every bundled library with its version, and what is "
          "missing, part-gutted or the wrong version against requirements.txt and each "
          "library's own list of files. Default: all five."),
      properties={
          "plugin_name": _PLUGIN_NAME,
          "checks": {"type": "array", "items": {"type": "string", "enum": list(_CHECKS)},
                     "description": "Which checks to run (default all)"},
      },
      required=["plugin_name"])
def plugin_check(ctx, plugin_name, checks=None):
    if isinstance(checks, str):
        checks = [checks]
    wanted = list(checks) if checks else list(_CHECKS)
    unknown = [c for c in wanted if c not in _CHECKS]
    if unknown:
        return refuse(f"plugin_check: unknown check(s) {unknown} — valid: {', '.join(_CHECKS)}")
    handler = ctx.plugin_dev_tools_handler
    results: Dict[str, Any] = {}
    failed = []
    for check in dict.fromkeys(wanted):          # keep order, drop repeats
        try:
            outcome = getattr(handler, _CHECKS[check])(plugin_name)
        except Exception as exc:                 # one check must not sink the rest
            outcome = {"success": False, "error": f"{type(exc).__name__}: {exc}"}
        results[check] = outcome
        if not isinstance(outcome, dict) or not succeeded(outcome):
            failed.append(check)
    reply = {"success": len(failed) < len(results),
             "plugin_name": plugin_name, "checks": results}
    if failed:
        reply["failed_checks"] = failed
    if failed and len(failed) == len(results):
        reply["error"] = f"every check failed: {', '.join(failed)}"
    return reply


@tool("plugin_refresh_deps", scope="admin", invalidates={"plugin"},
      description=("Delete the pip-install success marker so Indigo re-runs requirements.txt "
                   "on next plugin restart. restart=true also restarts an enabled plugin and "
                   "says how it went, as restart_plugin does (restarted null: still on its way). "
                   "It does not restart Claude Bridge itself, a plugin that is not enabled, or "
                   "one with a part-gutted or wrong library, which an install does not replace: "
                   "the reply names the folder to delete first. When the whole Packages folder "
                   "has gone, the next start puts it back by itself."),
      properties={"plugin_name": _PLUGIN_NAME,
                  "restart": boolean("Restart plugin after (default false)")},
      required=["plugin_name"])
def plugin_refresh_deps(ctx, plugin_name, restart=False):
    return ctx.plugin_dev_tools_handler.plugin_refresh_deps(plugin_name, restart=restart)


@tool("restart_plugin", scope="admin", invalidates={"plugin"},
      description=("Restart an Indigo plugin, wait (default 10 s, at most 20) for it to start, "
                   "and say how it went: the version now running, its devices and any in error. "
                   "Log lines come back only when there was an error or a warning, or it is not "
                   "up. success is false when it died or Indigo ignored the request. One still "
                   "shutting down is reported as that: do not restart it again, ask "
                   "get_plugin_status. The wait holds Indigo's web server, so it ends as soon as "
                   "the plugin is up; wait_seconds=0 returns at once. A fault more than a second "
                   "after starting shows only in get_plugin_status. Refuses Claude Bridge itself, which would "
                   "kill the session asking: restart that from the Indigo Plugins menu."),
      properties={"plugin_id": string("Plugin bundle id, name or folder name"),
                  "wait_seconds": number("Seconds to wait for the plugin to start "
                                         "(default 10, max 20, 0 = do not wait)")},
      required=["plugin_id"])
def restart_plugin(ctx, plugin_id, wait_seconds=None):
    return ctx.plugin_control_handler.restart_plugin(plugin_id, wait_seconds=wait_seconds)


@tool("list_plugin_actions", scope="read",
      description=(
          "List what execute_device_action can call on a plugin, read from its own "
          "Actions.xml: each action's id, name, whether it needs a device (and which device "
          "types, from deviceFilter), whether it is hidden from the client's menus, and the "
          "fields it takes, with type, label, default and a fixed menu's choices. Indigo has "
          "no API that lists these, and a wrong id or a device action sent without its "
          "device does nothing with no error, so look here first. Give device_id to see only "
          "the actions that fit that device; action_type_id to see one. Also reports whether "
          "the plugin is running. Plugin ids or names both work."),
      properties={
          "plugin_id": string("Plugin bundle id or name (e.g. 'Timers and Pesters'). "
                              "Taken from the device when only device_id is given."),
          "device_id": id_or_name("A device id or exact name: list only the actions "
                                  "that can run on it"),
          "action_type_id": string("Show just this action"),
      })
def list_plugin_actions(ctx, plugin_id=None, device_id=None, action_type_id=None):
    return ctx.plugin_control_handler.list_plugin_actions(
        plugin_id=plugin_id, device_id=device_id, action_type_id=action_type_id)


@tool("execute_device_action", scope="admin", invalidates={"device"}, actuates="device",
      description=(
          "Run a plugin's own custom action from its Actions.xml — the actions that appear "
          "under Device -> Actions in the Indigo client, which no built-in tool can reach. Give "
          "device_id for a device action (Indigo marks those with deviceFilter) or plugin_id "
          "alone for a plugin-level action. props carries the action's ConfigUI fields; "
          "list_plugin_actions shows the ids, which need a device, and the fields. The "
          "call is checked against the plugin's Actions.xml first, so an unknown action id, a "
          "device action with no device, a device the action's deviceFilter does not fit, or "
          "a stopped owning plugin come back as errors before anything is sent. Indigo itself "
          "does nothing in the first two cases and the last, and says nothing. When the "
          "Actions.xml cannot be read, the call is sent unchecked and the reply carries "
          "unverified true. While an earlier action to the same plugin is still running past "
          "its deadline, nothing more is sent to that plugin. A plugin action "
          "reports success by changing state, not by returning a value, so re-read the device "
          f"to confirm the effect. The call waits at most {MAX_WAIT_SECONDS} seconds: an action "
          "still going "
          "then comes back as timed out with status running, may still finish inside the "
          "plugin, and change_log shows its end. Refuses "
          "Claude Bridge's own actions. ADMIN scope: these actuate real hardware (valves, "
          "locks, doors, sprinklers)."),
      properties={
          "action_type_id": string("The <Action id=...> from the plugin's Actions.xml"),
          "device_id": id_or_name("Device id or exact name. REQUIRED for any action declared "
                                  "with deviceFilter; omit only for a plugin-level action."),
          "props": {"type": "object",
                    "description": ("The action's ConfigUI field values, e.g. {'amount': '43', "
                                    "'amountType': 'seconds'}. Indigo stores ConfigUI values as "
                                    "strings, so prefer strings unless the field is a checkbox.")},
          "plugin_id": string("Owning plugin's bundle id or exact name. Derived from the device when omitted; "
                              "required for a plugin-level action."),
          "wait_until_done": boolean("Wait for the plugin's callback to return (default true), "
                                     f"for at most {MAX_WAIT_SECONDS} seconds."),
      },
      required=["action_type_id"])
def execute_device_action(ctx, action_type_id, device_id=None, props=None, plugin_id=None,
                          wait_until_done=True):
    return ctx.plugin_control_handler.execute_device_action(
        action_type_id=action_type_id, device_id=device_id, props=props,
        plugin_id=plugin_id, wait_until_done=wait_until_done)
