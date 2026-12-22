#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    command_check.py
# Description: Would a command to this device go nowhere? Asked before every
#              device command, and before the confirm step holds one.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
Indigo takes a command for a disabled device, or for a device whose plugin is
stopped, and drops it without an error. The tools then read the device's old
state back, and a disabled lock that already read unlocked answered "unlocked,
confirmed". So every tool that sends something to a device asks here first.

Only a plain answer from Indigo refuses. A lookup that fails, or an answer
that is not a plain False, lets the command go, and the reply's `confirmed`
then says whether the device followed.
"""

from typing import Any, Dict, Optional

try:
    import indigo
except ImportError:          # the test suite installs a stub
    indigo = None

from .device_roles import lock_state
from .refusals import FIND_IT


# The answer to a client that still sends action_execute_group the delay it
# used to offer.
NO_GROUP_DELAY = ("Indigo cannot execute an action group after a delay, so nothing was run. Call "
                  "it again without delay to run it now. To have it run later, a schedule in "
                  "Indigo can run it. For one device, device_control takes a delay.")


def _read(obj: Any, attr: str) -> Any:
    """An attribute, or None when it is missing or cannot be read."""
    try:
        return getattr(obj, attr, None)
    except Exception:                                          # noqa: BLE001
        return None


def _ask(obj: Any, method: str) -> Any:
    """What obj.method() answers, or None when it cannot be asked."""
    call = _read(obj, method)
    if not callable(call):
        return None
    try:
        return call()
    except Exception:                                          # noqa: BLE001
        return None


def _named(dev: Any) -> str:
    return f"Device '{_read(dev, 'name')}' (ID {_read(dev, 'id')})"


def plugin_state(plugin_id: Any) -> Optional[str]:
    """Why this plugin would drop a command ("not installed", "not enabled",
    "enabled but not running"), or None when it is running or could not be
    asked. Asking for an unknown id does not raise: Indigo hands back an object
    with an empty folder path."""
    if not isinstance(plugin_id, str) or not plugin_id:
        return None
    try:
        plugin = indigo.server.getPlugin(plugin_id)
    except Exception:                                          # noqa: BLE001
        return None
    if plugin is None:
        return None
    enabled, running = _ask(plugin, "isEnabled"), _ask(plugin, "isRunning")
    if enabled is not False and running is not False:
        return None
    if _read(plugin, "pluginFolderPath") == "":
        return "not installed"
    return "not enabled" if enabled is False else "enabled but not running"


def plugin_refusal(plugin_id: Any) -> Optional[str]:
    """Why an action handed to this plugin would be dropped, or None."""
    state = plugin_state(plugin_id)
    if state is None:
        return None
    return (f"The plugin {plugin_id} is {state}, so Indigo would drop the action and say "
            f"nothing. Nothing was sent. {_cure(state)}")


def _cure(state: str) -> str:
    if state == "not installed":
        return "Check the plugin id with list_plugins."
    if state == "not enabled":
        return "Enable the plugin in Indigo's Plugins menu, then ask again."
    return "Restart the plugin (restart_plugin), then ask again."


def is_disabled(dev: Any) -> bool:
    return _read(dev, "enabled") is False


def is_zwave(dev: Any) -> bool:
    """False only when Indigo says the device is another kind: one that does
    not say is let through. The protocol may be an enum, its number or its name."""
    protocol = _read(dev, "protocol")
    zwave = getattr(getattr(indigo, "kProtocol", None), "ZWave", None)
    return (protocol is None or protocol == zwave
            or str(protocol).rsplit(".", 1)[-1].strip().lower() == "zwave")


def zwave_refusal(dev: Any) -> Optional[Dict[str, Any]]:
    """The reply for a Z-Wave command that would go nowhere, or None. Only the
    device's own switch is asked: Indigo's Z-Wave interface sends these itself,
    so a stopped plugin does not stand in the way."""
    why = None
    if not is_zwave(dev):
        why = (f"{_named(dev)} is not one of Indigo's own Z-Wave devices. Nothing was sent. If a "
               f"plugin made it for a Z-Wave module, use the Z-Wave device itself.")
    elif is_disabled(dev):
        why = (f"{_named(dev)} is disabled in Indigo. Nothing was sent. Enable it first "
               f"(enable_device), then ask again.")
    return {"success": False, "error": why} if why else None


def refusal(dev: Any) -> Optional[str]:
    """Why a command to this device would go nowhere, or None."""
    if is_disabled(dev):
        return (f"{_named(dev)} is disabled, so it would ignore the command. Nothing was "
                f"sent. Enable it first (enable_device).")
    plugin_id = _read(dev, "pluginId")
    state = plugin_state(plugin_id)
    if state:
        return (f"{_named(dev)} belongs to the plugin {plugin_id}, which is {state}, so the "
                f"command would be dropped. Nothing was sent. {_cure(state)}")
    return None


# Indigo's classes that take on and off. A sensor has an on/off state too, but
# it reports it; only one whose allowOnStateChange is true can be switched.
_SWITCHED_CLASSES = {"RelayDevice", "DimmerDevice", "SpeedControlDevice", "SprinklerDevice"}


def switch_refusal(dev: Any) -> Optional[str]:
    """Why this device takes no on or off command, or None. Going by the class
    and Indigo's own flags, and only a plain False refuses: a thermostat or a
    plugin's custom device that says it has no on/off state has nothing to
    switch."""
    classes = {c.__name__ for c in type(dev).__mro__}
    if classes & _SWITCHED_CLASSES:
        return None
    if "SensorDevice" in classes:
        if _read(dev, "allowOnStateChange") is not False:
            return None
        return (f"{_named(dev)} is a sensor: it reports a state and cannot be turned on or "
                f"off. Nothing was sent.")
    if _read(dev, "supportsOnState") is not False:
        return None
    return (f"{_named(dev)} has no on/off control, so it cannot be turned on or off. Nothing "
            f"was sent. If its plugin has actions of its own, list_plugin_actions shows them.")


# Indigo's lock and unlock are for relay devices alone.
_NEVER_A_LOCK = {"DimmerDevice", "SensorDevice", "SpeedControlDevice", "SprinklerDevice",
                 "ThermostatDevice", "MultiIODevice"}


def lock_refusal(dev: Any) -> Optional[str]:
    """Why this device takes no lock or unlock, or None. Only a class that
    cannot be a lock is refused, or a plugin's custom device that says it has
    no on/off state. A relay that does not say it is a lock is let through."""
    if lock_state(dev) is True:
        return None
    classes = {c.__name__ for c in type(dev).__mro__}
    if not classes & _NEVER_A_LOCK and ("RelayDevice" in classes
                                        or _read(dev, "supportsOnState") is not False):
        return None
    return (f"{_named(dev)} is not a lock, so it cannot be locked or unlocked. Nothing was "
            f"sent. {FIND_IT}")


def refused(dev: Any, switching: bool = False, locking: bool = False
            ) -> Optional[Dict[str, Any]]:
    """The reply for a command that must not be sent, or None to go ahead.
    `switching` adds the on/off check, `locking` the one for a lock."""
    why = (refusal(dev) or (switch_refusal(dev) if switching else None)
           or (lock_refusal(dev) if locking else None))
    return {"success": False, "error": why} if why else None
