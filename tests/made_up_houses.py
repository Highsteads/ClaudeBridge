#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    made_up_houses.py
# Description: A small library of made-up houses for "what switched that
#              light?". Each house is an event log, stored history, automations
#              and, where it matters, Claude Bridge's own change log, with the
#              true cause known. ask() puts the question to the real tools
#              through the dispatcher, over the wiring the plugin itself uses;
#              score() counts right causes, wrong causes and honest "cannot
#              tell". Set CB_SP to another copy of the plugin to score that.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import base64
import datetime
import json
import logging
import sqlite3
import threading
from types import SimpleNamespace
from xml.sax.saxutils import escape

LAMP, SENSOR, DOOR, STAT, GATE = 111222333, 444555666, 222333444, 333444555, 555666777
PLUG, TIMER = 666777888, 888999111
VARIABLE = 999111222
OWN_PLUGIN = "com.example.lamps"
DOOR_PLUGIN = "com.example.doors"
PLUGIN_NAMES = {OWN_PLUGIN: "Example Lamps", DOOR_PLUGIN: "Barn Doors",
                "com.example.watcher": "House Watcher",
                "com.perceptiveautomation.indigoplugin.zwave": "Z-Wave"}
ZWAVE = "com.perceptiveautomation.indigoplugin.zwave"
NAMES = {LAMP: "Reading Lamp", SENSOR: "Porch Sensor", DOOR: "Barn Door", STAT: "Study Stat",
         GATE: "Side Gate Lock", PLUG: "Reading Lamp Plug", TIMER: "Porch Timer"}
GROUP = 777888999
_LOG = logging.getLogger("made-up-houses")


# ── Automations as Indigo stores them ────────────────────────────────────────

def _tag(name, value):
    kind = {bool: "bool", int: "integer"}.get(type(value), "string")
    text = str(value).lower() if isinstance(value, bool) else escape(str(value))
    return f'<{name} type="{kind}">{text}</{name}>'


def _step(step, device):
    words, extra = step[0], dict(step[1]) if len(step) > 1 else {}
    device = extra.pop("device", device)
    out = ""
    if "delay" in extra:
        out += _tag("DelayAction", True) + _tag("DelayAmount", extra["delay"])
    if "for_" in extra:
        out += _tag("AutoComplement", True) + _tag("ComplementCountdown", extra["for_"])
    codes = {"on": 4, "off": 5, "toggle": 6, "status": 11, "lock": 28, "unlock": 29,
             "open": 30, "close": 31}
    if words in codes:
        out += _tag("Class", 1) + _tag("DeviceID", device) + _tag("DeviceAction", codes[words])
    elif words == "level":
        out += (_tag("Class", 1) + _tag("DeviceID", device) + _tag("DeviceAction", 7)
                + _tag("DeviceActionValue", extra["percent"] * 10))
    elif words == "setpoint":
        out += (_tag("Class", 3) + _tag("DeviceID", device) + _tag("HVACAction", 0)
                + _tag("HVACActionValue", str(extra["degrees"])))
    elif words == "thermostat":
        out += _tag("Class", 3) + _tag("DeviceID", device) + _tag("HVACAction", extra["code"])
    elif words == "utility":
        out += _tag("Class", 9) + _tag("DeviceID", device) + _tag("DeviceAction", extra["code"])
    elif words == "plugin":         # a plugin's own action, aimed at the device
        out += (_tag("Class", 999) + _tag("DeviceID", device) + _tag("PluginID", OWN_PLUGIN)
                + _tag("TypeLabelPlugin", extra["label"]))
    elif words == "group":
        out += _tag("Class", 100) + _tag("ActionGroupID", GROUP)
    elif words == "file":
        blob = (b"\x00\x01book\x00/x/" + extra.get("folder", "python scripts").encode() + b"/"
                + extra["name"].lower().encode() + b"\x00")
        out += (_tag("Class", 101) + _tag("ScriptUseLink", True)
                + _tag("ScriptLink2", base64.b64encode(blob).decode()))
    elif words == "code":
        out += (_tag("Class", 101) + _tag("ScriptUseLink", False)
                + _tag("ScriptSource", extra["source"]) + _tag("ScriptType", 0))
    return f'<Action type="dict">{out}</Action>'


def auto(kind, name, *steps, hidden=False, enabled=True, watches=None, change=110, at=None,
         only_if_dark=False, device=LAMP, value=None, spread=0, variable=False, event=False, days=None):
    """One automation: kind 'trigger', 'schedule' or 'action_group'. A trigger
    watches a device's on/off state, the VARIABLE, or (event) a plugin's
    event about the device it watches. A schedule runs every day unless days
    gives other fields for its day pattern."""
    return SimpleNamespace(kind=kind, name=name, steps=steps, hidden=hidden, enabled=enabled,
                           watches=watches, change=change, at=at, dark=only_if_dark,
                           device=device, value=value, spread=spread, variable=variable,
                           event=event, days=days or {})


def _database(house):
    parts = {"trigger": "", "schedule": "", "action_group": ""}
    for n, a in enumerate(house.automations):
        ident = GROUP if a.kind == "action_group" else 910000000 + n
        steps = "".join(_step(s, a.device) for s in a.steps)
        steps = f'<ActionSteps type="vector">{steps}</ActionSteps>'
        head = _tag("ID", ident) + _tag("Name", a.name) + _tag("Stealth", a.hidden)
        if a.kind == "action_group":
            parts[a.kind] += f'<ActionGroup type="dict">{head}{steps}</ActionGroup>'
            continue
        condition = (_tag("Type", 5) + _tag("StartTimeDate", 72000) + _tag("EndTimeDate", 21600)
                     if a.dark else _tag("Type", 0))
        head += (_tag("Enabled", a.enabled) + f'<Condition type="dict">{condition}</Condition>'
                 + f'<ActionGroup type="dict">{steps}</ActionGroup>')
        if a.kind == "trigger" and a.variable:
            head += (_tag("Class", 502) + _tag("VarID", VARIABLE) + _tag("VarChange", a.change)
                     + _tag("VarValue", a.value if a.value is not None else ""))
            parts[a.kind] += f'<Trigger type="dict">{head}</Trigger>'
        elif a.kind == "trigger" and a.event:
            head += (_tag("Class", 598) + _tag("PluginID", OWN_PLUGIN)
                     + f'<MetaProps type="dict"><{OWN_PLUGIN} type="dict">'
                     + _tag("watched", str(a.watches or SENSOR))
                     + f'</{OWN_PLUGIN}></MetaProps>')
            parts[a.kind] += f'<Trigger type="dict">{head}</Trigger>'
        elif a.kind == "trigger":
            head += (_tag("Class", 501) + _tag("DeviceID", a.watches or SENSOR)
                     + _tag("DeviceStateSelector", "onOffState")
                     + _tag("DeviceStateChange", a.change)
                     + (_tag("DeviceStateValue", a.value) if a.value is not None else ""))
            parts[a.kind] += f'<Trigger type="dict">{head}</Trigger>'
        else:
            seconds = house.clock_seconds + (a.at or 0) if a.at is not None else 3600
            head += (_tag("Class", 100) + _tag("TimeType", 0) + _tag("Time", seconds % 86400)
                     + _tag("RandomizeAmount", a.spread) + "".join(
                         _tag(k, v) for k, v in {"DateType": 0, "RepeatInterval": 1,
                                                 **a.days}.items()))
            parts[a.kind] += f'<TDTrigger type="dict">{head}</TDTrigger>'
    devices = "".join(f'<Device type="dict">{_tag("ID", i)}{_tag("Name", n)}</Device>'
                      for i, n in NAMES.items())
    return (f'<?xml version="1.0" encoding="UTF-8"?><Database type="dict">'
            f'<DeviceList type="vector">{devices}</DeviceList>'
            f'<VariableList type="vector"><Variable type="dict">'
            f'{_tag("ID", VARIABLE)}{_tag("Name", "Evening")}</Variable></VariableList>'
            f'<TriggerList type="vector">{parts["trigger"]}</TriggerList>'
            f'<TDTriggerList type="vector">{parts["schedule"]}</TDTriggerList>'
            f'<ActionGroupList type="vector">{parts["action_group"]}</ActionGroupList>'
            f'</Database>')


# ── A house ──────────────────────────────────────────────────────────────────

class House:
    """truth is the name of what made the change, or None when a person or
    something nothing records did it, so that only "cannot tell" is right.
    could_be names a hidden automation that made it without leaving proof:
    naming it as a possible cause is the honest answer. Times are seconds from
    the change asked about. claude holds Claude Bridge's own calls as (when
    it ended, tool, arguments, and any more of the entry's fields)."""

    def __init__(self, name, truth, log=(), automations=(), history=None, claude=(),
                 scripts=None, device=LAMP, could_be=None, prefs=None, changes=None,
                 plugin=OWN_PLUGIN):
        self.name, self.truth, self.log = name, truth, list(log)
        self.automations, self.history = list(automations), history or {}
        self.claude, self.scripts, self.device = list(claude), scripts or {}, device
        self.could_be, self.prefs, self.changes = could_be, prefs or {}, changes
        self.plugin = plugin
        # Two hours ago, on a whole second as stored history has it.
        self.when = (datetime.datetime.now() - datetime.timedelta(hours=2)).replace(microsecond=0)
        self.clock_seconds = (self.when.hour * 3600 + self.when.minute * 60 + self.when.second)

    def at(self, seconds):
        return self.when + datetime.timedelta(seconds=seconds)


def lamp(words, source="Example Lamps"):
    return (0, source, f'sent "Reading Lamp" {words}')


GATE_COLUMNS = {"device": GATE, "plugin": DOOR_PLUGIN, "changes": 1}
EITHER_WAY = (f"import indigo\nif indigo.devices[{SENSOR}].onState:\n"
              f"    indigo.device.turnOn({LAMP})\nelse:\n    indigo.device.turnOff({LAMP})\n")
ONLY_OFF = f"import indigo\nindigo.device.turnOff({LAMP})\n"
ON_FILE = {"Reading_Lamp_On.py": f"import indigo\nindigo.device.turnOn({LAMP})\n"}
OFF_FILE = {"Reading_Lamp_Off.py": f"import indigo\nindigo.device.turnOff({LAMP})\n"}


# Three scripts that name the lamp: one turns it off and says so, one turns it
# on, and one only looks at it. Two hidden triggers and a schedule run the first.
SAID_OFF = (-0.1, "Script", "[12:00:00.000] Reading Lamp turned off: the hall is quiet")
HALL_FILES = {
    "Hall_Off.py": f"LAMP = {LAMP}\n\ndef log(message):\n    indigo.server.log(f'[{{now()}}] "
                   f"{{message}}')\n\ndef main():\n    lamp = indigo.devices[LAMP]\n"
                   f"    indigo.device.turnOff(lamp.id)\n"
                   f"    log(f'{{lamp.name}} turned off: the hall is quiet')\n\nmain()\n",
    "Hall_On.py": f"indigo.device.turnOn({LAMP})\nindigo.server.log('Reading Lamp turned on')\n",
    "Hall_Look.py": f"lamp = indigo.devices[{LAMP}]\n"
                    f"indigo.server.log(f'{{lamp.name}} turned off: the hall is quiet')\n"}
HALL_AUTOS = [
    auto("trigger", "Hall Quiet", ("file", {"name": "Hall_Off.py"}), hidden=True, change=111),
    auto("trigger", "Hall Busy", ("file", {"name": "Hall_On.py"}), hidden=True),
    auto("trigger", "Hall Report", ("file", {"name": "Hall_Look.py"}), hidden=True, change=111),
    auto("schedule", "Hall Night", ("file", {"name": "Hall_Off.py"}), hidden=True)]


def houses():
    """Every made-up house. A new one each call: the times are from now."""
    return [
        # The plain ones: a logged automation that acts on the lamp.
        House("a trigger turns it on", "Porch Lamp On",
              [(-0.4, "Trigger", "Porch Lamp On"), lamp("on")],
              [auto("trigger", "Porch Lamp On", ("on",))], changes=1),
        House("a delayed step is the trigger's own", "Lamp Out Later",
              [(-0.2, "Schedule", 'trigger "Lamp Out Later" (delayed action)'), lamp("off")],
              [auto("trigger", "Lamp Out Later", ("off", {"delay": 600}), watches=LAMP)]),
        House("through an action group", "Evening Scene",
              [(-0.3, "Schedule", "Evening Scene"), lamp("on")],
              [auto("schedule", "Evening Scene", ("group",)),
               auto("action_group", "Lamp Group", ("on",))]),
        House("a toggle fits either way", "Lamp Button",
              [(-0.3, "Trigger", "Lamp Button"), lamp("off")],
              [auto("trigger", "Lamp Button", ("toggle",))]),
        House("off and then on is not dropped for its first step", "Lamp Blink",
              [(-0.5, "Trigger", "Lamp Blink"), lamp("on")],
              [auto("trigger", "Lamp Blink", ("off",), ("on",))]),
        # Direction, and what ran after.
        House("the off schedule ran, then a person switched it on", None,
              [(-40, "Schedule", "Nightly Lamp Off"), lamp("on")],
              [auto("schedule", "Nightly Lamp Off", ("off",))]),
        House("the auto-off reacts to the lamp coming on", None,
              [lamp("on"), (0.1, "Trigger", "Lamp Auto Off")],
              [auto("trigger", "Lamp Auto Off", ("off", {"delay": 600}), watches=LAMP)]),
        House("an on trigger that ran after the change", None,
              [lamp("on"), (1.5, "Trigger", "Porch Lamp On")],
              [auto("trigger", "Porch Lamp On", ("on",))]),
        House("a trigger watching the lamp that logged before it", "Lamp Keeper",
              [(-0.3, "Trigger", "Lamp Keeper"), lamp("on")],
              [auto("trigger", "Lamp Keeper", ("on",), watches=LAMP, change=111)]),
        House("dimmed to nothing is off, not on", None,
              [(-5, "Trigger", "Porch Lamp On"), lamp("set brightness to 0")],
              [auto("trigger", "Porch Lamp On", ("on",))]),
        # Linked scripts.
        House("a visible schedule runs a script file", "Evening Lamp Script",
              [(-1, "Schedule", "Evening Lamp Script"), lamp("on")],
              [auto("schedule", "Evening Lamp Script", ("file", {"name": "Reading_Lamp_On.py"}))],
              scripts=ON_FILE),
        House("the same second in stored history", "Evening Lamp Script",
              [(-28.8, "Trigger", "Boiler Check"), (0.749, "Schedule", "Evening Lamp Script")],
              [auto("schedule", "Evening Lamp Script", ("file", {"name": "Reading_Lamp_On.py"}))],
              history={LAMP: [(-7200, {"onoffstate": 0}), (0, {"onoffstate": 1})]},
              scripts=ON_FILE),
        House("a decoded step beats a script that only might", "Porch Lamp On",
              [(-0.6, "Trigger", "Porch Lamp On"), (-0.2, "Schedule", "Lamp Report"),
               lamp("on")],
              [auto("trigger", "Porch Lamp On", ("on",)),
               auto("schedule", "Lamp Report", ("file", {"name": "Lamp_Report.py"}))],
              scripts={"Lamp_Report.py": f"print(indigo.devices[{LAMP}].onState)\n"}),
        # Script lines.
        House("a script line with one hidden runner", "script",
              [(-0.5, "Script", "Reading Lamp turned ON"), lamp("on")],
              [auto("trigger", "Hidden Lamp On", ("file", {"name": "Reading_Lamp_On.py"}),
                    hidden=True)], scripts=ON_FILE),
        House("a script line that says the opposite", None,
              [(-43.7, "Script", "Reading Lamp turned OFF"), lamp("on")],
              [auto("trigger", "Hidden Lamp Off", ("file", {"name": "Reading_Lamp_Off.py"}),
                    hidden=True)], scripts=OFF_FILE),
        House("one script line is not used twice", None,
              [(-30, "Script", "Reading Lamp turned ON"),
               (-29.8, "Example Lamps", 'sent "Reading Lamp" on'),
               (-15, "Example Lamps", 'sent "Reading Lamp" off'), lamp("on")],
              [auto("trigger", "Hidden Lamp On", ("file", {"name": "Reading_Lamp_On.py"}),
                    hidden=True)], scripts=ON_FILE, could_be="Hidden Lamp On"),
        House("the only hidden automation is switched off", None,
              [(-0.5, "Script", "Reading Lamp checked"), lamp("on")],
              [auto("schedule", "Old Lamp Script", ("file", {"name": "Reading_Lamp_On.py"}),
                    hidden=True, enabled=False)], scripts=ON_FILE),
        # Hidden, disabled and visible triggers, through what they watch.
        House("a hidden trigger, seen through its sensor", "Hidden Lamp On", [lamp("on")],
              [auto("trigger", "Hidden Lamp On", ("on",), hidden=True)],
              history={SENSOR: [(-3600, {"onoffstate": 0}), (0, {"onoffstate": 1})]}),
        House("a disabled trigger whose sensor fired", None, [lamp("on")],
              [auto("trigger", "Old Lamp On", ("on",), enabled=False, hidden=True)],
              history={SENSOR: [(-3600, {"onoffstate": 0}), (-5, {"onoffstate": 1})]}),
        House("a visible trigger, kept back by its condition, left no line", None, [lamp("on")],
              [auto("trigger", "Porch Lamp On", ("on",), only_if_dark=True)],
              history={SENSOR: [(-3600, {"onoffstate": 0}), (-5, {"onoffstate": 1})]}),
        House("a hidden automation and nothing else to go on", None, [lamp("on")],
              [auto("trigger", "Hidden Lamp On", ("on",), hidden=True)],
              could_be="Hidden Lamp On"),
        House("a hidden schedule at its set time", "Hidden Bedtime", [lamp("off")],
              [auto("schedule", "Hidden Bedtime", ("off",), hidden=True, at=0)]),
        # Claude Bridge itself.
        House("Claude Bridge switched it", "Claude Bridge", [lamp("on")],
              claude=[(0.3, "device_control", {"device": LAMP, "action": "on"})]),
        House("Claude Bridge switched it on for a while", "Claude Bridge", [lamp("off")],
              claude=[(-600, "device_control", {"device": LAMP, "action": "on",
                                                "duration": 600})]),
        House("Claude Bridge only asked for its status", None, [lamp("on")],
              claude=[(-1, "device_control", {"device": LAMP, "action": "status_request"})]),
        House("Claude Bridge switched it the other way", None, [lamp("on")],
              claude=[(-4, "device_control", {"device": LAMP, "action": "off"})]),
        # What is a change.
        House("battery and raw lines hide the real change", "Porch Lamp On",
              [(-900, "Example Lamps", 'received "Reading Lamp" status update battery level 84%'),
               (-300, "Example Lamps", 'sent "Reading Lamp" raw command [2B 01 01 EA 5C]'),
               (-0.5, "Trigger", "Porch Lamp On")],
              [auto("trigger", "Porch Lamp On", ("on",))],
              history={LAMP: [(-90000, {"onoffstate": 0}), (0, {"onoffstate": 1})]}, changes=1),
        House("one change, and it is the first row in the window", "Porch Lamp On",
              [(-0.5, "Trigger", "Porch Lamp On")],
              [auto("trigger", "Porch Lamp On", ("on",))],
              history={LAMP: [(-90000, {"onoffstate": 0}), (0, {"onoffstate": 1})]}, changes=1),
        House("a table that starts with the change", "Porch Lamp On",
              [(-0.5, "Trigger", "Porch Lamp On")],
              [auto("trigger", "Porch Lamp On", ("on",))],
              history={LAMP: [(0, {"onoffstate": 1})]}, changes=1),
        House("a newer status request is not the change", "Porch Lamp On",
              [(-0.4, "Trigger", "Porch Lamp On"), lamp("on"),
               (300, "Example Lamps", 'sent "Reading Lamp" status request')],
              [auto("trigger", "Porch Lamp On", ("on",))], changes=1),
        House("another plugin's notice is not the change", "Porch Lamp On",
              [(-0.4, "Trigger", "Porch Lamp On"), lamp("on"),
               (400, "House Watcher", 'told everybody "Reading Lamp" is on')],
              [auto("trigger", "Porch Lamp On", ("on",))], changes=1),
        # Devices with no on/off state.
        House("a door, by its own plugin's line", "Open The Barn",
              [(-0.3, "Schedule", "Open The Barn"), (0, "Barn Doors", "Barn door is opening")],
              [auto("schedule", "Open The Barn", ("code", {"source": f"open_it({DOOR})"}))],
              device=DOOR, plugin=DOOR_PLUGIN, changes=1),
        House("a door, by its stored state", "Open The Barn",
              [(-0.3, "Schedule", "Open The Barn")],
              [auto("schedule", "Open The Barn", ("code", {"source": f"open_it({DOOR})"}))],
              history={DOOR: [(-90000, {"doorstate": "closed", "doorstate_open": 0,
                                       "temperature": 4.0}),
                              (0, {"doorstate": "open", "doorstate_open": 1}),
                              (60, {"temperature": 4.5})]},
              device=DOOR, plugin=DOOR_PLUGIN, changes=1),
        House("a thermostat's set point", "Study Warm",
              [(-0.3, "Schedule", "Study Warm")],
              [auto("schedule", "Study Warm", ("setpoint", {"degrees": 21}), device=STAT)],
              history={STAT: [(-90000, {"setpointheat": 17.0, "temperatureinput1": 16.0}),
                              (0, {"setpointheat": 21.0}),
                              (90, {"temperatureinput1": 16.5})]},
              device=STAT, plugin=ZWAVE, changes=1),
        House("locking is not unlocking", "the device itself",
              [(-6, "Schedule", "Lock Up"), (0, "Z-Wave", 'received "Side Gate Lock" unlocked')],
              [auto("schedule", "Lock Up", ("lock",), device=GATE)],
              device=GATE, plugin=ZWAVE, changes=1),
        # Timing alone.
        House("something unrelated ran just before", None,
              [(-3, "Trigger", "Boiler Check"), lamp("off")], []),
        House("another plugin whose settings hold the lamp", None,
              [(-0.5, "Barn Doors", "Barn door is moving"), lamp("on")],
              prefs={DOOR_PLUGIN: f"<courtesyLamp type=\"string\">{LAMP}</courtesyLamp>"}),
        House("a longer name is another device", None,
              [(-0.5, "Script", "Reading Lamp Plug turned ON"), lamp("on")],
              [auto("trigger", "Hidden Lamp On", ("file", {"name": "Reading_Lamp_On.py"}),
                    hidden=True)], scripts=ON_FILE, could_be="Hidden Lamp On"),
        House("one automation line is not used twice", None,
              [(-50, "Trigger", "Porch Lamp On"),
               (-49.8, "Example Lamps", 'sent "Reading Lamp" on'),
               (-20, "Example Lamps", 'sent "Reading Lamp" off'), lamp("on")],
              [auto("trigger", "Porch Lamp On", ("on",))]),
        House("a step that waits ten minutes did not act at once", None,
              [(-3, "Trigger", "Lamp Out Later"), lamp("off")],
              [auto("trigger", "Lamp Out Later", ("off", {"delay": 600}))]),
        # A plugin's own action, aimed at the lamp: what it does is not known.
        House("a plugin's own fade", "Porch Fade",
              [(-0.4, "Trigger", "Porch Fade"), lamp("on")],
              [auto("trigger", "Porch Fade", ("plugin", {"label": "Fade To Level"}))]),
        House("a hidden plugin's own fade, seen through its sensor", "Porch Fade", [lamp("on")],
              [auto("trigger", "Porch Fade", ("plugin", {"label": "Fade To Level"}),
                    hidden=True)],
              history={SENSOR: [(-3600, {"onoffstate": 0}), (0, {"onoffstate": 1})]}),
        House("a plugin's own fade in an action group", "Evening",
              [(-0.4, "Schedule", "Evening"), lamp("on")],
              [auto("schedule", "Evening", ("group",)),
               auto("action_group", "Lamp Group", ("plugin", {"label": "Fade To Level"}))]),
        House("a hidden plugin's own fade and nothing else to go on", None, [lamp("on")],
              [auto("trigger", "Porch Fade", ("plugin", {"label": "Fade To Level"}),
                    hidden=True)], could_be="Porch Fade"),
        House("a fade that lit it did not put it out again", None,
              [(-20, "Trigger", "Porch Fade"),
               (-19.6, "Example Lamps", 'sent "Reading Lamp" on'), lamp("off")],
              [auto("trigger", "Porch Fade", ("plugin", {"label": "Fade To Level"}))]),
        House("a decoded step beats a plugin's own", "Porch Lamp On",
              [(-2, "Trigger", "Porch Lamp On"), (-0.2, "Trigger", "Porch Fade"), lamp("on")],
              [auto("trigger", "Porch Lamp On", ("on",)),
               auto("trigger", "Porch Fade", ("plugin", {"label": "Fade To Level"}))]),
        # A name is not what a script does.
        House("a script that goes both ways, under a one-way name", "Lamp On Motion Control",
              [(-0.4, "Trigger", "Lamp On Motion Control"), lamp("off")],
              [auto("trigger", "Lamp On Motion Control", ("code", {"source": EITHER_WAY}))]),
        House("a script file that goes both ways, under a one-way name", "Lamp On Motion Control",
              [(-0.4, "Trigger", "Lamp On Motion Control"), lamp("off")],
              [auto("trigger", "Lamp On Motion Control", ("file", {"name": "Lamp_On_Motion.py"}))],
              scripts={"Lamp_On_Motion.py": EITHER_WAY}),
        House("a script file that only switches off, run by TV On", "TV On",
              [(-0.4, "Trigger", "TV On"), lamp("off")],
              [auto("trigger", "TV On", ("file", {"name": "Lamp_Follow.py"}))],
              scripts={"Lamp_Follow.py": ONLY_OFF}),
        House("the same, hidden from the log", None, [lamp("off")],
              [auto("trigger", "TV On", ("file", {"name": "Lamp_Follow.py"}), hidden=True)],
              scripts={"Lamp_Follow.py": ONLY_OFF}, could_be="TV On"),
        House("a script file that only switches off did not switch it on", None,
              [(-0.4, "Trigger", "TV On"), lamp("on")],
              [auto("trigger", "TV On", ("file", {"name": "Lamp_Follow.py"}))],
              scripts={"Lamp_Follow.py": ONLY_OFF}),
        House("a script file that waits ten minutes did not act at once", None,
              [(-3, "Trigger", "Lamp Later"), lamp("off")],
              [auto("trigger", "Lamp Later", ("file", {"name": "Lamp_Follow.py", "delay": 600}))],
              scripts={"Lamp_Follow.py": ONLY_OFF}),
        # States that are true or false.
        House("a lock column gone false is an unlocking, and a lock step did not do it", None,
              [(-0.4, "Schedule", "Lock Up")],
              [auto("schedule", "Lock Up", ("lock",), device=GATE)],
              history={GATE: [(-90000, {"locked": 1}), (0, {"locked": 0})]}, **GATE_COLUMNS),
        House("a lock column gone false, by the schedule that unlocks", "Let In",
              [(-0.4, "Schedule", "Let In")],
              [auto("schedule", "Let In", ("unlock",), device=GATE)],
              history={GATE: [(-90000, {"locked": "true"}), (0, {"locked": "false"})]},
              **GATE_COLUMNS),
        House("an open column gone false is a closing, and an open step did not do it", None,
              [(-0.4, "Schedule", "Open It")],
              [auto("schedule", "Open It", ("open",), device=GATE)],
              history={GATE: [(-90000, {"open": 1}), (0, {"open": 0})]}, **GATE_COLUMNS),
        House("was unlocked is the news", "Let In",
              [(-0.2, "Schedule", "Let In"),
               (0, "Barn Doors", '"Side Gate Lock" was unlocked by code 2')],
              [auto("schedule", "Let In", ("unlock",), device=GATE)], **GATE_COLUMNS),
        House("a bare percentage is a level", "Porch Lamp Half",
              [(-0.2, "Trigger", "Porch Lamp Half"), lamp("set to 50%")],
              [auto("trigger", "Porch Lamp Half", ("level", {"percent": 50}))], changes=1),
        # Claude Bridge, before and after.
        House("Claude Bridge's command came after it", None, [lamp("on")],
              claude=[(1, "device_control", {"device": LAMP, "action": "on"})]),
        House("Claude Bridge's command came after it, and a trigger before", "Porch Lamp On",
              [(-0.2, "Trigger", "Porch Lamp On"), lamp("on")],
              [auto("trigger", "Porch Lamp On", ("on",))],
              claude=[(1, "device_control", {"device": LAMP, "action": "on"})]),
        House("Claude Bridge ran a plugin action on it", "Claude Bridge", [lamp("on")],
              claude=[(-3, "execute_device_action", {"device_id": LAMP,
                                                     "action_type_id": "fadeUp"})]),
        House("Claude Bridge ran a plugin action, and then a trigger lit it", "Porch Lamp On",
              [(-0.2, "Trigger", "Porch Lamp On"), lamp("on")],
              [auto("trigger", "Porch Lamp On", ("on",))],
              claude=[(0, "execute_device_action", {"device_id": LAMP,
                                                    "action_type_id": "setLedColour"})]),
        # A device no plugin owns.
        House("a notice about a device no plugin owns", "Porch Lamp On",
              [(-0.4, "Trigger", "Porch Lamp On"),
               (300, "House Watcher", 'told everybody "Reading Lamp" is on')],
              [auto("trigger", "Porch Lamp On", ("on",))],
              history={LAMP: [(-90000, {"onoffstate": 0}), (0, {"onoffstate": 1})]},
              plugin="", changes=1),
        House("a device no plugin owns, by its own interface's line", "Porch Lamp On",
              [(-0.4, "Trigger", "Porch Lamp On"), lamp("on", "INSTEON"),
               (300, "House Watcher", 'told everybody "Reading Lamp" is on')],
              [auto("trigger", "Porch Lamp On", ("on",))], plugin="", changes=1),
        # A script's own line, and who ran the script.
        House("one file can have written the line, and one trigger was due", "Hall Quiet",
              [SAID_OFF, lamp("off")], HALL_AUTOS, scripts=HALL_FILES,
              history={SENSOR: [(-900, {"onoffstate": 1}), (-2, {"onoffstate": 0})]}),
        House("one file can have written the line, and nothing says who ran it", "Hall_Off.py",
              [SAID_OFF, lamp("off")], HALL_AUTOS + [
                  auto("trigger", "Hall Empty", ("file", {"name": "Hall_Off.py"}), hidden=True)],
              scripts=HALL_FILES),
        House("the only one left that can have run it", "Hall Quiet",
              [SAID_OFF, lamp("off")], HALL_AUTOS, scripts=HALL_FILES),
        House("a trigger on a variable was due", "Evening Ends",
              [SAID_OFF, lamp("off")], HALL_AUTOS + [
                  auto("trigger", "Evening Ends", ("file", {"name": "Hall_Off.py"}), hidden=True,
                       variable=True, change=2, value="done")], scripts=HALL_FILES,
              history={VARIABLE: [(-900, {"value": "dusk"}), (-1, {"value": "done"})],
                       SENSOR: [(-900, {"onoffstate": 1})]}),
        House("a plugin's event about a timer was due", "Timer Out",
              [SAID_OFF, lamp("off")], HALL_AUTOS + [
                  auto("trigger", "Timer Out", ("file", {"name": "Hall_Off.py"}), hidden=True,
                       watches=TIMER, event=True)], scripts=HALL_FILES,
              history={TIMER: [(-900, {"status": "set"}), (-1, {"status": "out"})],
                       SENSOR: [(-900, {"onoffstate": 1})]}),
        House("a plugin's event alone is no cause", None, [lamp("off")],
              [auto("trigger", "Timer Out", ("off",), hidden=True, watches=TIMER, event=True)],
              history={TIMER: [(-900, {"status": "set"}), (-20, {"status": "out"})]},
              could_be="Timer Out"),
        # Another plugin that says it did it.
        House("another plugin says what it set each device to", "House Watcher",
              [lamp("off"), (3, "House Watcher",
                             "Day state applied: Hall Light -> on, Reading Lamp -> off")]),
        House("another plugin says why it switched it", "House Watcher",
              [(-0.2, "House Watcher", "Reading Lamp turned off: the room had been empty for 60 "
                                       "seconds"), lamp("off")]),
        House("another plugin only tells how it is", None,
              [(-0.2, "House Watcher", "Reading Lamp is off"), lamp("off")]),
        House("another plugin says the opposite", None,
              [(-0.2, "House Watcher", "Day state applied: Hall Light -> off, Reading Lamp -> on"),
               lamp("off")]),
        House("a decoded step goes before another plugin's word", "Porch Lamp Off",
              [(-0.4, "Trigger", "Porch Lamp Off"), lamp("off"),
               (1, "House Watcher", "Reading Lamp turned off")],
              [auto("trigger", "Porch Lamp Off", ("off",))]),
    ]


# ── Asking ───────────────────────────────────────────────────────────────────

def open_house(house, tmp_path, monkeypatch):
    """The plugin's own handlers, wired by its own code, over this house."""
    from mcp_server.mcp_handler import MCPHandler
    from mcp_server.tools.log_query import log_query_handler as lq
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as history

    logs, scripts, other, prefs = (
        tmp_path / d for d in ("Logs", "Python Scripts", "Scripts", "Prefs"))
    for folder in (logs, scripts, other, prefs):
        folder.mkdir(exist_ok=True)
    # Indigo writes a file every day it runs, so a day when nothing was said of
    # the lamp has one as well.
    today = datetime.date.today()
    by_day = {day: [f"{day} 00:00:00.001\tApplication\ta new day"]
              for day in (today - datetime.timedelta(days=n) for n in range(16))}
    for offset, source, message in sorted(house.log):
        ts = house.at(offset)
        by_day.setdefault(ts.date(), []).append(
            f"{ts.strftime('%Y-%m-%d %H:%M:%S.%f')[:-3]}\t{source}\t{message}")
    for old in [*logs.iterdir(), tmp_path / "history.sqlite"]:      # another house's
        old.unlink(missing_ok=True)
    for day, lines in by_day.items():
        (logs / f"{day.isoformat()} Events.txt").write_text("\n".join(lines) + "\n",
                                                            encoding="utf-8")
    for name, source in house.scripts.items():
        (scripts / name).write_text(source, encoding="utf-8")
    for plugin_id, body in house.prefs.items():
        (prefs / f"{plugin_id}.indiPref").write_text(
            f'<?xml version="1.0"?><Prefs type="dict">{body}</Prefs>', encoding="utf-8")
    db = tmp_path / "House.indiDb"
    db.write_text(_database(house), encoding="utf-8")
    stored = tmp_path / "history.sqlite"
    _write_history(house, stored)

    monkeypatch.setattr(lq, "_LOG_ROOT", str(logs))
    monkeypatch.setattr(history, "_sql_logger_db", lambda: str(stored))
    monkeypatch.setattr(history, "_sql_logger_type", lambda: "sqlite")
    monkeypatch.setattr(MCPHandler, "_get_db_file_path", staticmethod(lambda: str(db)))

    h = object.__new__(MCPHandler)
    h.data_provider = SimpleNamespace(device_folder_names=dict)
    h.logger, h.plugin = _LOG, None
    h.entity_index_manager = SimpleNamespace(
        get_entity_index=lambda: None, refresh_if_dirty=lambda: None, is_ready=lambda: True)
    h._sessions, h._sessions_lock = {}, threading.Lock()
    h.change_log = _change_log(house, tmp_path / "change-log")
    h._init_handlers()
    cmap = h.device_control_map
    cmap.devices_provider = lambda: [
        SimpleNamespace(id=i, name=n, pluginId=house.plugin if i == house.device else OWN_PLUGIN,
                        displayStateId={DOOR: "doorState", STAT: "temperatureInput1"}.get(
                            i, "onOffState"),
                        states={DOOR: {"doorState": "closed"}, SENSOR: {"onOffState": False},
                                TIMER: {"status": ""}}.get(i, {}), globalProps={})
        for i, n in NAMES.items()]
    cmap.script_dirs_provider = lambda: [str(scripts), str(other)]
    h.automation_detail_handler.script_dirs_provider = lambda: [str(scripts), str(other)]
    cmap.prefs_dir_provider = lambda: str(prefs)
    cmap.control_pages_provider = lambda: []
    cmap.plugin_name_provider = PLUGIN_NAMES.get
    return h


def _write_history(house, path):
    conn = sqlite3.connect(path)
    for did, rows in house.history.items():
        columns = sorted({c for _, values in rows for c in values})
        kinds = {c: "TEXT" if any(isinstance(v.get(c), str) for _, v in rows) else
                 "BOOL" if c in ("onoffstate", "doorstate_open") else "REAL" for c in columns}
        table = f"{'variable' if did == VARIABLE else 'device'}_history_{did}"
        conn.execute(f"CREATE TABLE {table} (id INTEGER PRIMARY KEY, ts TIMESTAMP, "
                     + ", ".join(f'"{c}" {kinds[c]}' for c in columns) + ")")
        for offset, values in sorted(rows, key=lambda r: r[0]):
            ts = house.at(offset).astimezone(datetime.timezone.utc).replace(tzinfo=None)
            conn.execute(f"INSERT INTO {table} (ts, {', '.join(columns)}) VALUES "
                         f"(?{', ?' * len(columns)})",
                         [ts.isoformat(sep=" ")] + [values.get(c) for c in columns])
    conn.commit()
    conn.close()


def _change_log(house, folder):
    """Claude Bridge's real change log over files as it writes them: oldest
    first, a file per month, whole seconds, an offset on the time."""
    from mcp_server.security.change_log import ChangeLog
    folder.mkdir(exist_ok=True)
    for old in folder.iterdir():
        old.unlink()
    lines = {}
    for offset, tool, args, *more in sorted(house.claude, key=lambda c: c[0]):
        when = house.at(offset).astimezone()
        entry = {"time": when.isoformat(timespec="seconds"), "key": "desk", "tool": tool,
                 "outcome": "ok", "args": args, "duration_ms": 200, **(more[0] if more else {})}
        lines.setdefault(f"changes-{when:%Y-%m}.jsonl", []).append(json.dumps(entry))
    for name, found in lines.items():
        (folder / name).write_text("\n".join(found) + "\n", encoding="utf-8")
    log = ChangeLog(str(folder), dict)
    log.stop()          # only its reader is wanted
    return log


ONE = "one change in depth"


def ask(house, tool, tmp_path, monkeypatch, setup=None, hidden=None, **extra):
    """The reply of explain_device_changes, or with ONE of the same tool about
    one change in depth. `setup` is
    given the plugin's handlers before the question is put; an extra argument
    of None takes that argument out. `hidden` ({value: its name}) asks with a
    key that has no admin, from which those secret values are kept."""
    from conftest import DISPATCH_KEY, dispatch_tool
    from mcp_server.security import ScopeManager
    h = open_house(house, tmp_path, monkeypatch)
    args = ({"device": house.device, "days": 1} if tool == "explain_device_changes" else
            {"device": house.device,
             "around_time": house.when.strftime("%Y-%m-%d %H:%M:%S")})
    if setup is not None:
        setup(h)
    args = {k: v for k, v in {**args, **extra}.items() if v is not None}
    caller = {}
    if hidden is not None:
        keys = tmp_path / "read-only-scopes.json"
        keys.write_text(json.dumps({"tokens": {DISPATCH_KEY: {
            "name": "phone", "scopes": ["read"]}}}), encoding="utf-8")
        keys.chmod(0o600)
        caller = {"scope_manager": ScopeManager(scopes_file=str(keys), logger=_LOG),
                  "_secret_redactor": SimpleNamespace(load=lambda: dict(hidden))}
    return dispatch_tool(tmp_path, "explain_device_changes" if tool == ONE else tool, args,
                         device_control_map=h.device_control_map,
                         automation_detail_handler=h.automation_detail_handler, **caller)


def answer(house, tool, reply):
    """(cause named or None, possible causes, was the change found)."""
    if tool == "explain_device_changes":
        wanted = house.when.strftime("%Y-%m-%d %H:%M:%S")
        event = next((e for e in reply.get("events", [])
                      if str(e.get("time"))[:19] == wanted), None)
        if event is None:
            return None, [], False
        return _cause(event.get("likely_cause")), _possible(event), True
    target = reply.get("target_event") or {}
    if not str(target.get("timestamp")).startswith(house.when.strftime("%Y-%m-%d %H:%M:%S")):
        return None, [], False
    if "likely_cause" in reply:
        cause = _cause(reply["likely_cause"])
    else:       # before the two tools shared an engine, the top linked candidate
        top = (reply.get("candidates") or [{}])[0]
        cause = top.get("name") if top.get("relationship") else None
    return cause, _possible(reply), True


def _cause(cause):
    if not cause:
        return None
    return cause.get("name") or cause.get("entity_type")


def _possible(event):
    return [p["name"] if isinstance(p, dict) else p for p in event.get("possible_causes") or []]


def judge(house, tool, reply):
    """'right', 'wrong', 'cannot tell' (the honest answer, where the evidence
    cannot say), or 'missed' (there was a cause to find, or a change)."""
    cause, _possible_causes, found = answer(house, tool, reply)
    if not found:
        return "missed"
    if cause is None:
        return "cannot tell" if house.truth is None else "missed"
    if cause == house.truth:
        return "right"
    return "wrong"


def score(tool, tmp_path_factory, monkeypatch):
    """{verdict: [house names]} over the whole library."""
    out = {"right": [], "cannot tell": [], "missed": [], "wrong": []}
    for n, house in enumerate(houses()):
        folder = tmp_path_factory(n)
        out[judge(house, tool, ask(house, tool, folder, monkeypatch))].append(house.name)
    return out
