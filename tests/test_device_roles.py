#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_device_roles.py
# Description: The security and heating views judge a device by what Indigo
#              says it is, not by words in its name. Shapes copied from the live
#              devices that were misreported on 24-09-2026.
# Author:      CliveS & Claude Opus 5.5
# Date:        24-09-2026
# Version:     1.0

import pytest

from mcp_server.common import device_roles
from mcp_server.common.security_picture import security_picture
from mcp_server.tools.home_status import home_status_handler as hs


class SensorDevice:
    def __init__(self, name, on, subType="", enabled=True, i=1):
        self.id, self.name, self.onState, self.subType, self.enabled = i, name, on, subType, enabled
        self.ownerProps = {}


class RelayDevice(SensorDevice):
    def __init__(self, name, on, props=None, subType="", i=2):
        super().__init__(name, on, subType, i=i)
        self.ownerProps = props or {}


class ThermostatDevice:
    def __init__(self, name, states, i=3):
        self.id, self.name, self.states, self.enabled = i, name, states, True
        self.onState = None


def test_a_locked_lock_is_not_an_open_door():
    lock = RelayDevice("Front Door Lock", True, {"IsLockSubType": True})
    snap = security_picture([lock])
    assert snap["open_contacts"] == [] and snap["unlocked_locks"] == []


def test_an_unlocked_lock_is_reported():
    lock = RelayDevice("Front Door Lock", False, {"IsLockSubType": True})
    assert security_picture([lock])["unlocked_locks"] == [{"id": 2, "name": "Front Door Lock"}]


def test_relays_and_buttons_named_door_are_not_contacts():
    relay = RelayDevice("Hall Garage Door Opener", True)
    button = SensorDevice("Virtual Garage Door Opener", True, subType="Binary")
    snap = security_picture([relay, button])
    assert snap["open_contacts"] == []


def test_subtype_decides_before_the_name():
    motion = SensorDevice("Front Door Motion", True, subType="Motion")
    contact = SensorDevice("Bathroom Door Contact Sensor", True, subType="Door/Window")
    snap = security_picture([motion, contact])
    assert [e["name"] for e in snap["active_motion"]] == ["Front Door Motion"]
    assert [e["name"] for e in snap["open_contacts"]] == ["Bathroom Door Contact Sensor"]


def test_name_fallback_puts_motion_before_door_and_catches_leaks():
    assert device_roles.sensor_role(SensorDevice("Living Room Door Motion Sensor", True)) == "motion"
    assert device_roles.sensor_role(SensorDevice("Bathroom Boiler Leak Sensor", True)) == "alarm"
    assert device_roles.sensor_role(SensorDevice("Office Temperature", True, subType="Temperature")) is None


def test_idle_frost_setpoint_is_not_heating():
    idle = ThermostatDevice("Hall", {"setpointHeat": 8.0, "temperatureInput1": 19.5})
    warm = ThermostatDevice("Lounge", {"setpointHeat": 21.0, "temperatureInput1": 18.0})
    # Indigo's state is hvacHeaterIsOn; heatIsOn is only a property of the device.
    told = ThermostatDevice("Bed 1", {"hvacHeaterIsOn": True, "setpointHeat": 8,
                                      "temperatureInput1": 20})
    off = ThermostatDevice("Bath", {"hvacOperationMode": 0, "setpointHeat": 21,
                                    "temperatureInput1": 18})
    assert [device_roles.thermostat_is_heating(t) for t in (idle, warm, told, off)] == \
        [False, True, True, False]


def test_thermostats_selected_by_class_not_plugin():
    zwave = ThermostatDevice("En Suite Floor Heating Thermostat", {})
    zwave.pluginId = "com.perceptiveautomation.indigoplugin.zwave"
    lamp = SensorDevice("Thermostat Lamp", True)
    assert hs._thermostats([zwave, lamp]) == [zwave]


def test_a_button_named_door_is_not_a_contact():
    button = SensorDevice("Hall Garage Door Opener", True)
    button.deviceTypeId = "z2mButton"
    assert device_roles.sensor_role(button) is None


@pytest.mark.parametrize("name, role", [
    ("Kitchen Under Sink Water Sensor", "alarm"), ("Cellar Water Detector", "alarm"),
    ("Loft Water Alarm", "alarm"), ("Hot Water Sensor", None), ("Water Heater", None),
    ("Water Meter Sensor", None), ("Utility Water Sensors", "alarm"),
    ("Kitchen_Water-Sensor", "alarm"), ("Hot-Water Sensor", None), ("Rain Water Sensor", None),
    ("Pool Water Sensor", None), ("Plant Water Sensor", None), ("Cold Water Sensor", None),
    ("Tank Water Alarm", None), ("Boiler Room Water Sensor", "alarm"),
    ("Tank Room Water Sensor", "alarm"), ("Pond Water Sensor Level", None),
    ("Bathroom Water Sensor Level", None), ("Hot Water Sensor Leak", "alarm"),
    # An alarm's battery, and whether it is on, is not the alarm.
    ("Water Sensor Battery", None), ("Water Alarm Enabled", None), ("Smoke Alarm Battery", None),
    ("Leak Detector Muted", None), ("Smoke Alarm Hall", "alarm"),
    ("Smoke Alarm Battery Low", None), ("Leak Sensor Battery Room", "alarm"),
    ("Battery Cupboard Smoke Alarm", "alarm"), ("Muted Light Room Leak", "alarm"),
    ("Water Sensor Lower Level", "alarm"), ("Water Sensor Level", None),
    ("Water Sensor Battery Level", None)])
def test_a_water_sensor_is_there_for_a_leak(name, role):
    assert device_roles.sensor_role(SensorDevice(name, False)) == role
