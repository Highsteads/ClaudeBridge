#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    measured_indigo.py
# Description: A small house that deletes, groups and copies the way real
#              Indigo was measured to, for the tests of the deleting tools.
#              Not a test file. Every call has Indigo's own signature, so an
#              argument Indigo does not have is a TypeError here too.
#              Measured on 2026.1.0: a delete takes the whole group unless
#              autoDeleteSiblingDevices=False is given; a copy joins its
#              original's group.
#              Measured on 2025.2: whatever watches the deleted object, or has
#              no other step, goes with it; going through indigo.devices
#              leaves out a device that is not configured, while `in` and []
#              still find it.
#              From Indigo's own signature: getDependencies adds the group's
#              unless includeGroupedElems=False.
#              Not measured, and guessed the harmful way: a folder's delete
#              takes grouped devices outside the folder; an automation with
#              other steps stays.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import sys
from types import SimpleNamespace

from conftest import FakeIndigoDict, FakeIndigoList

_LISTS = {"action_group": "actionGroups", "control_page": "controlPages", "device": "devices",
          "schedule": "schedules", "trigger": "triggers", "variable": "variables"}


class ArgumentError(TypeError):
    """Boost.Python's, which is a TypeError."""


class Collection:
    """indigo.devices and its fellows: iterating gives objects, `in` and []
    take an id. Not a dict. A device that is not configured (`hidden`) is
    left out of the iteration only."""

    def __init__(self, house, kind, folders=()):
        self._house, self._kind, self.items = house, kind, {}
        self.folders = [SimpleNamespace(id=i, name=n) for i, n in folders]
        self.folder = SimpleNamespace(delete=self._delete_folder)
        self.broken = self.broken_by_id = False
        self.hidden = set()

    def __iter__(self):
        if self.broken:
            raise RuntimeError("the server did not answer")
        return iter([o for i, o in self.items.items() if i not in self.hidden])

    iter = __iter__

    def __contains__(self, oid):
        if self.broken_by_id:
            raise RuntimeError("the server did not answer")
        return oid in self.items

    def __getitem__(self, oid):
        if oid not in self.items:
            raise KeyError(f"key id {oid} not found in database")
        return self.items[oid]

    def _delete_folder(self, elem, deleteAllChildren=False):
        self._house.calls.append(("folder.delete", self._kind, elem.id, deleteAllChildren))
        for member in [o for o in self.items.values() if o.folderId == elem.id]:
            if deleteAllChildren:
                self._house.remove(self._kind, member.id, whole_group=True)
            else:
                member.folderId = 0
        self.folders = [f for f in self.folders if f.id != elem.id]


class _Commands:
    """indigo.trigger, indigo.variable and so on."""

    def __init__(self, house, kind):
        self._house, self._kind = house, kind

    def delete(self, elem):
        self._house.calls.append((f"{self._kind}.delete", elem))
        self._house.remove(self._kind, elem)

    def getDependencies(self, elem):
        return self._house.dependencies(self._kind, [elem])


class _DeviceCommands(_Commands):

    def delete(self, elem, autoDeleteSiblingDevices=True):
        self._house.calls.append(("device.delete", elem, autoDeleteSiblingDevices))
        self._house.remove("device", elem, whole_group=autoDeleteSiblingDevices)

    def getDependencies(self, elem, includeGroupedElems=True):
        return self._house.dependencies(
            "device", self._house.group(elem) if includeGroupedElems else [elem])

    def getGroupList(self, elem):
        if self._house.groups_broken:
            raise RuntimeError("the server did not answer")
        return FakeIndigoList(self._house.group(elem))

    def ungroupDevice(self, elem):
        self._house.calls.append(("device.ungroupDevice", elem))
        if self._house.ungroup_fails:
            raise RuntimeError("the server did not answer")
        for group in self._house.groups:
            group.discard(elem)

    def duplicate(self, elem, duplicateName=None):
        source = self._house.devices[elem]
        new_id = max(self._house.devices.items) + 1
        copy = self._house.add("device", new_id, duplicateName or f"Copy of {source.name}",
                               folderId=source.folderId)
        for group in self._house.groups:
            if elem in group:
                group.add(new_id)
        return copy


class _OldDeviceCommands(_DeviceCommands):
    """An Indigo from before autoDeleteSiblingDevices: the group always goes."""

    def delete(self, elem, **kwargs):
        if kwargs:
            raise ArgumentError("Python argument types in\n    DeviceCmds.delete(...)\n"
                                "did not match C++ signature")
        super().delete(elem)


class MeasuredHouse:
    """Objects, groups and who uses what. `uses` maps (kind, id) of a holder
    to the (kind, id) it uses; a holder named in `other_steps` has more steps
    and so survives a delete."""

    def __init__(self, folders=None):
        self.calls, self.groups, self.uses, self.other_steps = [], [], [], set()
        self.groups_broken = self.dependencies_broken = self.ungroup_fails = False
        folders = folders or {}
        self._by_kind = {kind: Collection(self, kind, folders.get(kind, ()))
                         for kind in _LISTS}
        self.devices, self.variables = self._by_kind["device"], self._by_kind["variable"]
        self.triggers, self.schedules = self._by_kind["trigger"], self._by_kind["schedule"]
        self.action_groups = self._by_kind["action_group"]
        self.device = _DeviceCommands(self, "device")

    def add(self, kind, oid, name, **attrs):
        obj = SimpleNamespace(id=oid, name=name, **{"folderId": 0, **attrs})
        self._by_kind[kind].items[oid] = obj
        for attr, watched in (("deviceId", "device"), ("variableId", "variable")):
            if attr in attrs:
                self.uses.append(((kind, oid), (watched, attrs[attr])))
        return obj

    def group(self, elem):
        for group in self.groups:
            if elem in group:
                return sorted(group)
        return [elem]

    def dependencies(self, kind, ids):
        if self.dependencies_broken:
            raise RuntimeError("the server did not answer")
        wanted = {(kind, i) for i in ids}
        found = {name: [] for name in _LISTS.values()}
        for (holder_kind, holder), used in self.uses:
            if used in wanted and holder in self._by_kind[holder_kind]:
                found[_LISTS[holder_kind]].append(FakeIndigoDict(
                    {"ID": holder, "Name": self._by_kind[holder_kind][holder].name}))
        return FakeIndigoDict({name: FakeIndigoList(rows) for name, rows in found.items()})

    def remove(self, kind, oid, whole_group=False):
        for gone in (self.group(oid) if kind == "device" and whole_group else [oid]):
            if self._by_kind[kind].items.pop(gone, None) is None:
                continue
            for group in self.groups:
                if kind == "device":
                    group.discard(gone)
            for holder, used in list(self.uses):
                if used == (kind, gone) and holder not in self.other_steps \
                        and holder[0] != "control_page":
                    self.remove(*holder)

    def names(self, kind):
        return sorted(o.name for o in self._by_kind[kind].items.values())

    def install(self, monkeypatch, old_indigo=False):
        if old_indigo:
            self.device = _OldDeviceCommands(self, "device")
        for name, value in (("devices", self.devices), ("variables", self.variables),
                            ("triggers", self.triggers), ("schedules", self.schedules),
                            ("actionGroups", self.action_groups), ("device", self.device),
                            ("variable", _Commands(self, "variable")),
                            ("trigger", _Commands(self, "trigger")),
                            ("schedule", _Commands(self, "schedule")),
                            ("actionGroup", _Commands(self, "action_group"))):
            monkeypatch.setattr(sys.modules["indigo"], name, value, raising=False)
        return self
