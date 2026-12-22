#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    broadcast_reach.py
# Description: Which devices an 'all off', 'all lights on' or 'all lights off'
#              reaches. One rule for the confirm step, which holds a broadcast
#              that would switch a protected device, and for who_controls,
#              which lists a house-wide step beside the ones that name it.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

from typing import Any

# Indigo keeps its Z-Wave devices under a plugin of its own, and they answer
# the same commands as those with no plugin at all.
_INDIGOS_ZWAVE = "com.perceptiveautomation.indigoplugin.zwave"

# Device classes each broadcast reaches (Indigo's docs: allLightsOn/Off reach
# dimmable devices, allOff dimmable and relay devices, native ones only).
# A class not named in KNOWN_CLASSES is counted in, so an unfamiliar one
# fails closed.
_CLASSES = {"lights_on": {"DimmerDevice"}, "lights_off": {"DimmerDevice"},
            "all_off": {"DimmerDevice", "RelayDevice"}}
KNOWN_CLASSES = {"DimmerDevice", "RelayDevice", "SensorDevice", "ThermostatDevice",
                 "SpeedControlDevice", "SprinklerDevice", "MultiIODevice"}

# What the device itself says it answers.
_SUPPORTS = {"lights_on": "supportsAllLightsOnOff", "lights_off": "supportsAllLightsOnOff",
             "all_off": "supportsAllOff"}


def is_native(plugin_id: Any) -> bool:
    """Is a device with this pluginId one of Indigo's own, and no add-on's?"""
    return not plugin_id or str(plugin_id).startswith(_INDIGOS_ZWAVE)


def reaches(dev: Any, action: Any, holding: bool = False) -> bool:
    """Would this broadcast ("all_off", "lights_on", "lights_off") switch the
    device? Only one of Indigo's own, never an add-on plugin's. The device's
    own word is taken when it gives one, else its class is gone by. For the
    confirm step (`holding`) a "no" is not enough to let a device of the right class
    through: a server that does not fill the property in may say no to all."""
    if not is_native(getattr(dev, "pluginId", "")):
        return False
    try:
        says = getattr(dev, _SUPPORTS[action])
    except Exception:                                          # noqa: BLE001
        says = None                                            # it does not say
    if isinstance(says, bool) and (says or not holding):
        return says
    cls = type(dev).__name__
    return cls not in KNOWN_CLASSES or cls in _CLASSES.get(action, KNOWN_CLASSES)
