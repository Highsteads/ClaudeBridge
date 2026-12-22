#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    small_house.py
# Description: A small made-up Indigo for tests that need the whole MCP handler
#              with every real tool behind it: a few devices of each kind, two
#              variables, an action group, a trigger and a schedule. Commands
#              change the made-up device, and nothing leaves the test folder.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import datetime
import logging
import plistlib
import sqlite3
import subprocess
import sys
import types

RELAY, DIMMER, THERMOSTAT, FAN, SPRINKLER, SENSOR, LOCK = range(100000101, 100000108)
VARIABLE, OTHER_VARIABLE = 100000201, 100000202
ACTION, TRIGGER, SCHEDULE = 100000301, 100000401, 100000501
DEVICE_FOLDER, VARIABLE_FOLDER = 100000601, 100000602
PLUGIN = "com.example.plugin"
KEY = "small-house-admin-key-7712"
AUTH = {"authorization": f"Bearer {KEY}"}


class Item:
    """An Indigo object: attributes, and dict() of it like the real ones."""

    def __init__(self, **values):
        self.__dict__.update(values)

    def keys(self):
        return [k for k in self.__dict__ if not k.startswith("_")]

    def __getitem__(self, name):
        return self.__dict__[name]

    def refreshFromServer(self):
        pass

    def replaceOnServer(self):
        pass

    def replacePluginPropsOnServer(self, props):
        self.pluginProps = props


class Device(Item):
    pass


class RelayDevice(Device):
    pass


class DimmerDevice(RelayDevice):
    pass


class SensorDevice(Device):
    pass


class ThermostatDevice(Device):
    pass


class SpeedControlDevice(Device):
    pass


class SprinklerDevice(Device):
    pass


class MultiIODevice(Device):
    pass


class Variable(Item):
    pass


class ActionGroup(Item):
    pass


class Folders(list):
    def create(self, name, **_):
        self.append(Item(id=100000700 + len(self), name=name))
        return self[-1]

    def delete(self, *_, **__):
        pass


class Collection:
    """indigo.devices and the like: iterating gives the objects, and [] and
    `in` take an id or an object."""

    def __init__(self, items=(), folders=()):
        self.items = {i.id: i for i in items}
        self.folders = self.folder = Folders(folders)

    def __iter__(self):
        return iter(list(self.items.values()))

    def __len__(self):
        return len(self.items)

    def __contains__(self, key):
        return getattr(key, "id", key) in self.items

    def __getitem__(self, key):
        return self.items[getattr(key, "id", key)]

    def iter(self, *_):
        return iter(list(self.items.values()))

    def __call__(self, *_):         # indigo.devices.iter is also used as a list
        return self.iter()


class Unreadable(Item):
    """An object Indigo lists and then cannot give: every read of it fails."""

    def __init__(self, number):
        self.__dict__["id"] = number

    def __getattr__(self, name):
        raise RuntimeError("private detail of the fault")

    def keys(self):
        raise RuntimeError("private detail of the fault")


class Words:
    """An enum namespace: every member is its own name."""

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return name


class Commands:
    """indigo.device, indigo.dimmer and so on: records each command and, where
    one is given in `effects`, carries it out."""

    def __init__(self, calls, name, **effects):
        self._calls, self._name, self._effects = calls, name, effects

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)

        def run(*args, **kwargs):
            self._calls.append((f"{self._name}.{name}", args, kwargs))
            effect = self._effects.get(name)
            return effect(*args, **kwargs) if effect else None
        return run


class Plugin(Item):
    def isEnabled(self):
        return bool(self.pluginVersion)

    isInstalled = isRunning = isEnabled

    def restart(self, waitUntilDone=True):
        pass

    def executeAction(self, *args, **kwargs):
        self._calls.append(("executeAction", args, kwargs))


class Server:
    version, apiVersion = "2025.2.0", "3.8"

    def __init__(self, base, calls):
        self._base, self._calls = str(base), calls
        self._plugins = [Plugin(pluginId=i, pluginDisplayName=n, pluginVersion="1.0.0",
                                pluginFolderPath=f"{base}/Plugins/{n}.indigoPlugin", _calls=calls)
                         for i, n in ((PLUGIN, "Example"),
                                      ("io.thechad.indigoplugin.pushover", "Pushover"),
                                      ("com.indigodomo.email", "Email+"))]

    def getInstallFolderPath(self):
        return self._base

    def getLogsFolderPath(self, *_, **__):
        return self._base + "/Logs"

    def getDbFilePath(self):
        return self._base + "/Example.indiDb"

    def getDbName(self):
        return "Example"

    def getPlugin(self, plugin_id):
        # Indigo answers for a plugin it does not have, too.
        return next((p for p in self._plugins if p.pluginId == plugin_id),
                    Plugin(pluginId=plugin_id, pluginDisplayName="", pluginVersion="",
                           pluginFolderPath="", _calls=self._calls))

    def getPluginList(self, *_, **__):
        return list(self._plugins)

    def getEventLogList(self, returnAsList=True, showTimeStamp=True, lineCount=None):
        return [{"TimeStamp": datetime.datetime.now(), "TypeStr": "Example",
                 "Message": 'received "Example Relay" status update is on', "TypeVal": 0}]

    def getTime(self):
        return datetime.datetime.now()

    def calculateSunrise(self, *_):
        return datetime.datetime.now()

    calculateSunset = calculateSunrise

    def getLatitudeAndLongitude(self):
        return (0.0, 0.0)

    def getWebServerURL(self):
        return "http://192.0.2.10:8176"

    def getReflectorURL(self):
        return None

    def getReflectorStatus(self):
        return {"licenseStatus": 3}

    def getDeprecatedElems(self, **_):
        return []

    def __getattr__(self, name):
        if name.startswith("__"):
            raise AttributeError(name)
        return lambda *a, **k: self._calls.append((f"server.{name}", a, k))


def _device(cls, number, name, **values):
    now = datetime.datetime.now()
    states = values.pop("states", {})
    if "onState" in values:
        states.setdefault("onOffState", values["onState"])
    base = {"folderId": DEVICE_FOLDER, "enabled": True, "configured": True, "errorState": "",
            "pluginId": PLUGIN, "deviceTypeId": "example", "subType": "", "model": "Example",
            "address": "A1", "description": "", "protocol": "Plugin", "pluginProps": {},
            "ownerProps": {}, "globalProps": {PLUGIN: {}}, "sharedProps": {},
            "batteryLevel": None, "lastChanged": now, "lastSuccessfulComm": now,
            "displayStateId": "onOffState", "displayStateValRaw": None,
            "displayStateValUi": "", "remoteDisplay": True, "supportsStatusRequest": True}
    return cls(id=number, name=name, states=states, **{**base, **values})


def _plugin_bundle(bundle):
    """An installed plugin with one action and one menu item."""
    server = bundle / "Contents" / "Server Plugin"
    server.mkdir(parents=True)
    with open(bundle / "Contents" / "Info.plist", "wb") as f:
        plistlib.dump({"CFBundleIdentifier": PLUGIN, "CFBundleDisplayName": "Example",
                       "PluginVersion": "1.0.0", "ServerApiVersion": "3.0"}, f)
    (server / "plugin.py").write_text(
        "import indigo\n\n\nclass Plugin(indigo.PluginBase):\n"
        "    def example(self, action, dev=None, wait=None):\n        pass\n", encoding="utf-8")
    (server / "Actions.xml").write_text(
        '<?xml version="1.0"?>\n<Actions><Action id="example"><Name>Example</Name>'
        '<CallbackMethod>example</CallbackMethod></Action></Actions>\n', encoding="utf-8")
    (server / "MenuItems.xml").write_text(
        '<?xml version="1.0"?>\n<MenuItems><MenuItem id="example"><Name>Example</Name>'
        '<CallbackMethod>example</CallbackMethod></MenuItem></MenuItems>\n', encoding="utf-8")


def _history(path):
    """The SQL Logger's database: a few rows for one device and one variable."""
    now = datetime.datetime.now(datetime.timezone.utc).replace(tzinfo=None)
    rows = [(n, (now - datetime.timedelta(hours=5 - n)).isoformat(sep=" ", timespec="seconds"),
             str(n)) for n in range(1, 5)]
    conn = sqlite3.connect(path)
    conn.execute(f"CREATE TABLE device_history_{RELAY} "
                 "(id INTEGER PRIMARY KEY, ts TIMESTAMP, onoffstate BOOL, watts REAL)")
    conn.executemany(f"INSERT INTO device_history_{RELAY} VALUES (?,?,1,?)", rows)
    conn.execute(f"CREATE TABLE variable_history_{VARIABLE} "
                 "(id INTEGER PRIMARY KEY, ts TIMESTAMP, value TEXT)")
    conn.executemany(f"INSERT INTO variable_history_{VARIABLE} VALUES (?,?,?)", rows)
    conn.commit()
    conn.close()


def install(monkeypatch, tmp_path):
    """Put the small house in place of the stub `indigo`; returns (indigo, calls)."""
    ind = sys.modules["indigo"]
    base = tmp_path / "root" / "Indigo 2025.2"
    for folder in ("Logs", "Plugins", "Preferences/Plugins", "../Python Scripts", "../Scripts"):
        (base / folder).mkdir(parents=True, exist_ok=True)
    (base / "Preferences/Plugins").parent.joinpath("..", "..", "Python Scripts").resolve() \
        .joinpath("example.py").write_text("print('hello')\n", encoding="utf-8")
    now = datetime.datetime.now()
    (base / "Logs" / f"{now:%Y-%m-%d} Events.txt").write_text(
        f'{now:%Y-%m-%d %H:%M:%S}.000\tExample\treceived "Example Relay" status update is on\n',
        encoding="utf-8")
    _plugin_bundle(base / "Plugins" / "Example.indigoPlugin")
    _history(base / "Logs" / "indigo_history.sqlite")
    calls = []
    devices = Collection([
        _device(RelayDevice, RELAY, "Example Relay", onState=True),
        _device(DimmerDevice, DIMMER, "Example Dimmer", onState=True, brightness=40,
                supportsColor=True, supportsRGB=True, supportsWhite=True,
                supportsWhiteTemperature=True, states={"brightnessLevel": 40}),
        _device(ThermostatDevice, THERMOSTAT, "Example Thermostat", heatSetpoint=20.0,
                coolSetpoint=25.0, temperatures=[19.0], humidities=[], hvacMode="Heat",
                fanMode="Auto", supportsHeatSetpoint=True, supportsCoolSetpoint=True,
                supportsHvacOperationMode=True, supportsHvacFanMode=True),
        _device(SpeedControlDevice, FAN, "Example Fan", onState=True, speedLevel=33,
                speedIndex=1, speedIndexCount=4),
        _device(SprinklerDevice, SPRINKLER, "Example Sprinkler", zoneCount=3,
                zoneNames=["A", "B", "C"], activeZone=0),
        _device(SensorDevice, SENSOR, "Example Sensor", onState=False, sensorValue=None),
        _device(RelayDevice, LOCK, "Example Lock", onState=True, subType="Lock"),
    ], [Item(id=DEVICE_FOLDER, name="Example Room")])
    variables = Collection([
        Variable(id=number, name=name, value=value, folderId=VARIABLE_FOLDER, readOnly=False,
                 remoteDisplay=True, description="")
        for number, name, value in ((VARIABLE, "example_one", "1"),
                                    (OTHER_VARIABLE, "example_two", "two"))
    ], [Item(id=VARIABLE_FOLDER, name="Example Folder")])
    common = {"folderId": 0, "description": "", "remoteDisplay": True, "pluginProps": {},
              "globalProps": {}, "sharedProps": {}, "enabled": True}
    groups = Collection([ActionGroup(id=ACTION, name="Example Group", **common)])
    triggers = Collection([Item(id=TRIGGER, name="Example Trigger", pluginId="",
                                pluginTypeId="", **common)])
    schedules = Collection([Item(id=SCHEDULE, name="Example Schedule", nextExecution=None,
                                 lastExecution=None, **common)])

    def change(**values):
        def run(device, **kwargs):
            target = devices.items[getattr(device, "id", device)]
            for name, value in values.items():
                setattr(target, name, kwargs.get("value") if value is None else value)
        return run

    def update(variable, value=""):
        number = getattr(variable, "id", variable)
        old = variables.items[number]
        variables.items[number] = Variable(**{**old.__dict__, "value": value})

    def create(name, value="", folder=0):
        made = Variable(id=100000800 + len(variables), name=name, value=value, folderId=folder,
                        readOnly=False, remoteDisplay=True, description="")
        variables.items[made.id] = made
        return made

    def copier(collection):
        def run(item, duplicateName=None, **_):
            old = collection.items[getattr(item, "id", item)]
            made = type(old)(**{**old.__dict__, "id": 100000900 + len(collection),
                                "name": duplicateName or old.name + " copy"})
            collection.items[made.id] = made
            return made
        return run

    def switch(item, value=True, **_):
        item.enabled = value
    parts = {
        "devices": devices, "variables": variables, "actionGroups": groups,
        "triggers": triggers, "schedules": schedules, "controlPages": Collection(),
        "server": Server(base, calls), "activePlugin": None,
        "device": Commands(calls, "device", turnOn=change(onState=True),
                           turnOff=change(onState=False), lock=change(onState=True),
                           unlock=change(onState=False), enable=change(enabled=None),
                           getGroupList=lambda device: [getattr(device, "id", device)],
                           getDependencies=lambda device: {}, duplicate=copier(devices)),
        "dimmer": Commands(calls, "dimmer", setBrightness=change(brightness=None)),
        "thermostat": Commands(calls, "thermostat", setHeatSetpoint=change(heatSetpoint=None),
                               setCoolSetpoint=change(coolSetpoint=None),
                               setHvacMode=change(hvacMode=None),
                               setFanMode=change(fanMode=None)),
        "speedcontrol": Commands(calls, "speedcontrol", setSpeedIndex=change(speedIndex=None),
                                 setSpeedLevel=change(speedLevel=None)),
        "variable": Commands(calls, "variable", updateValue=update, create=create,
                             getDependencies=lambda variable: {}),
        "trigger": Commands(calls, "trigger", enable=switch, duplicate=copier(triggers)),
        "schedule": Commands(calls, "schedule", enable=switch, duplicate=copier(schedules)),
        "actionGroup": Commands(calls, "actionGroup", duplicate=copier(groups)),
        "rawServerRequest": lambda *a, **k: {},
        "ControlPage": Item, "Dict": dict, "List": list,
    }
    for name in ("relay", "sprinkler", "zwave", "utils"):
        parts[name] = Commands(calls, name)
    for name in ("kHvacMode", "kFanMode", "kStateImageSel", "kDeviceAction", "kStateChange",
                 "kUniversalAction", "kThermostatAction", "kSensorDeviceSubType"):
        parts[name] = Words()
    for cls in (Device, RelayDevice, DimmerDevice, SensorDevice, ThermostatDevice,
                SpeedControlDevice, SprinklerDevice, MultiIODevice, Variable, ActionGroup):
        parts[cls.__name__] = cls
    for name, value in parts.items():
        monkeypatch.setattr(ind, name, value, raising=False)

    def no_program(command, *_, **__):
        calls.append(("subprocess", command))
        return subprocess.CompletedProcess(command, 1, stdout="", stderr="not in a test")
    monkeypatch.setattr(subprocess, "run", no_program)
    return ind, calls


def handler(tmp_path, logger=None, **options):
    """A whole MCPHandler over the real provider. Stop it with h.stop()."""
    import json
    from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
    from mcp_server.mcp_handler import MCPHandler
    scopes = tmp_path / "scopes.json"
    scopes.write_text(json.dumps({"tokens": {KEY: {
        "name": "desk", "scopes": ["read", "write", "admin"]}}}), encoding="utf-8")
    scopes.chmod(0o600)
    logger = logger or logging.getLogger("small-house")
    return MCPHandler(data_provider=IndigoDataProvider(logger=logger), logger=logger,
                      scopes_file=str(scopes), rate_limit_per_minute=100_000,
                      rate_limit_per_day=1_000_000, **options)


def whole(monkeypatch, tmp_path, **options):
    """A generator for a fixture: the made-up house with a whole MCPHandler in
    front of it, stopped afterwards. What it yields has
      h, indigo, calls     the handler, the stub, the commands sent to it
      lines                every log line as (level name, text)
      call(tool, args)     the dispatcher's reply to one tools/call
      post(message, **h)   (status, reply) through the plugin's own HTTP door"""
    import json
    from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
    from mcp_server.common import output_clip
    before = output_clip._failure_redactor
    from mcp_server.common import delete_effects
    from mcp_server.tools.plugin_control.plugin_control_handler import PluginControlHandler
    # Nothing here changes by itself, so nothing is worth waiting for.
    for place, wait in ((delete_effects, "_GONE_WAIT"), (delete_effects, "_SETTLE"),
                        (PluginControlHandler, "RESTART_WAIT_MAX"),
                        (PluginControlHandler, "RESTART_WAIT_DEFAULT")):
        monkeypatch.setattr(place, wait, 0)
    monkeypatch.setattr(IndigoDataProvider, "CONFIRM_TIMEOUT_S", 0)
    monkeypatch.setattr(IndigoDataProvider, "ONOFF_CONFIRM_TIMEOUT_S", 0)
    indigo, calls = install(monkeypatch, tmp_path)
    lines = []

    class Keep(logging.Handler):
        def emit(self, record):
            lines.append((record.levelname, record.getMessage()))
    logger = logging.Logger("small-house")
    logger.addHandler(Keep(logging.DEBUG))
    h = handler(tmp_path, logger, **options)
    h.entity_index_manager._warmup_thread.join(10)

    def call(tool, args):
        return h._handle_tools_call(1, {"name": tool, "arguments": args}, headers=AUTH)

    def post(message, **headers):
        sent = {**AUTH, "Accept": "application/json, text/event-stream",
                "Content-Type": "application/json", **headers}
        body = message if isinstance(message, str) else json.dumps(message)
        reply = h.handle_request("POST", sent, body)
        text = reply.get("content") or ""
        return reply["status"], json.loads(text) if text.strip() else None

    yield types.SimpleNamespace(h=h, indigo=indigo, calls=calls, lines=lines, call=call,
                                post=post)
    h.stop()
    output_clip.set_failure_redactor(before)
