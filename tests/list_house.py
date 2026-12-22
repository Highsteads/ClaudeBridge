#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    list_house.py
# Description: A small house behind the real data provider, search index and
#              tools, for the tests of lists and searches. Not a test file.
#              Its collections hand out objects when iterated, as Indigo's do,
#              count every fetch by id, and can hold an object that raises.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import sys
from datetime import datetime, timedelta
from types import SimpleNamespace

from conftest import dispatch_tool
from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
from mcp_server.common.entity_index import EntityIndexManager
from mcp_server.common.entity_index.main import EntityIndex
from mcp_server.handlers.list_handlers import ListHandlers
from mcp_server.tools.get_devices_by_type.main import GetDevicesByTypeHandler
from mcp_server.tools.search_entities.main import SearchEntitiesHandler

LOG = logging.getLogger("list-house")
NOW = datetime.now().replace(microsecond=0)


class Thing:
    """An Indigo object: attributes, and dict(thing) gives the same facts."""

    kind = ""

    def __init__(self, oid, name, **attrs):
        self.__dict__.update({"id": oid, "name": name, "folderId": 0, "description": "",
                              **attrs})

    def keys(self):
        return [*self.__dict__, *(["class"] if self.kind else [])]

    def __getitem__(self, key):
        return f"indigo.{self.kind}" if key == "class" else self.__dict__[key]


class Device(Thing):

    def __init__(self, oid, name, **attrs):
        super().__init__(oid, name, **{
            "enabled": True, "pluginId": "com.example.lamps", "deviceTypeId": "thing",
            "states": {}, "errorState": "", "model": "", "address": "", "batteryLevel": None,
            "pluginProps": {}, "ownerProps": {}, "globalProps": {}, "displayStateId": "",
            "lastChanged": NOW - timedelta(hours=3), **attrs})


class DimmerDevice(Device):
    kind = "DimmerDevice"


class RelayDevice(Device):
    kind = "RelayDevice"


class SensorDevice(Device):
    kind = "SensorDevice"


class ThermostatDevice(Device):
    kind = "ThermostatDevice"


class SpeedControlDevice(Device):
    kind = "SpeedControlDevice"


class SprinklerDevice(Device):
    kind = "SprinklerDevice"


class Broken(Device):
    """A device whose facts raise, as one deleted half-way through a read."""

    kind = "RelayDevice"

    def keys(self):
        raise KeyError("key id not found in database")

    def __getattribute__(self, name):
        if name in ("name", "enabled", "states"):
            raise KeyError("key id not found in database")
        return object.__getattribute__(self, name)


class Collection:
    """indigo.devices and its fellows. `fetches` lists every lookup by id."""

    def __init__(self, things=(), folders=()):
        self.items = {t.__dict__["id"]: t for t in things}
        self.folders = [SimpleNamespace(id=i, name=n, description="") for i, n in folders]
        self.fetches, self.down = [], False

    def _up(self):
        if self.down:
            raise RuntimeError("the server did not answer")

    def __iter__(self):
        self._up()
        return iter(list(self.items.values()))

    iter = __iter__

    def __len__(self):
        return len(self.items)

    def __contains__(self, oid):
        self._up()
        return oid in self.items

    def __getitem__(self, oid):
        self._up()
        self.fetches.append(oid)
        return self.items[oid]


class House:
    """The collections, the handlers over them, and ask(tool, **args)."""

    def __init__(self, monkeypatch, tmp_path, devices=(), variables=(), triggers=(),
                 schedules=(), groups=(), folders=(), variable_folders=(), plugins=()):
        self.tmp_path = tmp_path
        self.devices = Collection(devices, folders)
        self.variables = Collection(variables, variable_folders)
        self.triggers, self.schedules = Collection(triggers), Collection(schedules)
        self.groups = Collection(groups)
        self.plugins = [{"id": i, "name": n, "path": f"/Plugins/{n}.indigoPlugin",
                         "enabled": True, "version": "1.0"} for i, n in plugins]
        self.provider = IndigoDataProvider(LOG)
        for module in (sys.modules["indigo"],):
            for name, value in (("devices", self.devices), ("variables", self.variables),
                                ("triggers", self.triggers), ("schedules", self.schedules),
                                ("actionGroups", self.groups), ("controlPages", Collection())):
                monkeypatch.setattr(module, name, value, raising=False)
        self.index = EntityIndexManager(data_provider=self.provider, logger=LOG,
                                        update_interval=0)
        self.index.entity_index = EntityIndex(LOG)

    def handlers(self):
        if not self.index._loaded_at:
            self.index.update_now()
        return {
            "logger": LOG, "data_provider": self.provider,
            "list_handlers": ListHandlers(self.provider, LOG),
            "get_devices_by_type_handler": GetDevicesByTypeHandler(self.provider, LOG),
            "plugin_control_handler": SimpleNamespace(installed_plugins=lambda: self.plugins),
            "search_handler": SearchEntitiesHandler(
                self.provider, self.index.entity_index, logger=LOG,
                missing=lambda: self.index.unreadable),
        }

    def ask(self, tool, **args):
        return dispatch_tool(self.tmp_path, tool, args, **self.handlers())


def names_in(reply, key="devices"):
    rows = reply.get(key) if key in reply else reply["results"][key]
    return [row["name"] for row in rows]
