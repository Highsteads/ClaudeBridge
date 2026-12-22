#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_home_report_kinds.py
# Description: What home_status takes for a house door, an alarm or a presence
#              sensor, and what it does not: a washing machine's door, a phone
#              that is away, a temperature sensor with "Smoke Alarm" in its
#              name. Also the smaller rules no other test held in place.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

from datetime import datetime, timedelta, timezone
from unittest.mock import MagicMock

import pytest

from conftest import load_plugin_module
from mcp_server import runtime_config
from mcp_server.common import device_roles
import test_home_report_truth as truth
from test_home_report_truth import (Device, DimmerDevice, RelayDevice, SensorDevice, _contact,
                                    _inverter, _lock, _manager, _report, _zone)

home = truth.home                    # the fixture that asks through the dispatcher


def _names(entries):
    return [e["name"] for e in entries]


# ── A door that is not a house door ──────────────────────────────────────────

def _washer(name="Washing Machine", word="", **kw):
    """The published Appliance Monitor's device: every one has a doorState, and
    it is left blank until the owner fits a door sensor."""
    return Device(name, type_id="applianceMonitor",
                  states={"cycleState": "idle", "doorState": word}, **kw)


@pytest.mark.parametrize("word", ["", None, "unknown", "open", "closed"])
def test_an_appliances_door_is_no_part_of_the_houses_security(home, word):
    devices = [_contact("Hall Window", False), _contact("Back Door", False),
               _lock("Front Lock", True), _washer(word=word), _washer("Dishwasher", word=word)]
    reply = home(devices, section="security")
    assert reply["looked_at"]["doors"]["total"] == 0
    assert reply["unread"] == [] and reply["open_doors"] == [] and reply["unclassified"] == []
    text = _report(home, devices, "security")
    assert "All 2 door and window sensors read shut." in text
    assert "Washing" not in text and "Dishwasher" not in text
    assert home(devices)["security"]["open"] == []


def test_a_sensor_an_appliance_uses_is_still_a_sensor(home):
    door = _contact("Dishwasher Contact", True, i=731600950)
    reply = home([door, _washer("Dishwasher", "open", props={"doorSensorDeviceId": "731600950"})],
                 section="security")
    assert _names(reply["open_contacts"]) == ["Dishwasher Contact"]
    assert reply["left_to_a_door"] == [] and reply["open_doors"] == []


@pytest.mark.parametrize("change", [{"type_id": "smartDryer"}, {"states": {"cycleState": "on"}}])
def test_an_appliance_that_uses_a_contact_is_no_house_door(home, change):
    contact = _contact("Reed", False, i=731600951)
    states = {"doorState": "open", **change.get("states", {})}
    machine = Device("Main", type_id=change.get("type_id", ""), states=states,
                     props={"uses": "731600951"})
    reply = home([contact, machine], section="security")
    assert reply["open_doors"] == [] and reply["left_to_a_door"] == []
    assert reply["unclassified"] == [] and reply["looked_at"]["contacts"]["shut"] == 1


@pytest.mark.parametrize("type_id,name", [
    ("smartDryer", "Garage Dryer"), ("fridgeFreezer", "Garage Fridge"),
    ("cloudDevice", "Dishwasher Door")])
def test_another_makers_appliance_is_not_a_house_door(home, type_id, name):
    reply = home([Device(name, type_id=type_id, states={"doorState": "open"})],
                 section="security")
    assert reply["open_doors"] == [] and reply["looked_at"]["doors"]["total"] == 0


@pytest.mark.parametrize("device", [
    lambda w: Device("Main", states={"garageDoorState": w}),
    lambda w: Device("Main", states={"barrierState": w}),
    lambda w: Device("Main", states={"gateStatus": w}),
    lambda w: Device("Front Door", states={"doorState": w}),
    lambda w: Device("Main", type_id="garageDoor", states={"doorState": w}),
    lambda w: SensorDevice("Main", False, states={"doorState": w}, sub="Door/Window")
    if w else Device("Main", states={"garageState": w}),
    lambda w: RelayDevice("Main", False, sub="Garage Controller", states={"doorState": w}),
    lambda w: RelayDevice("Main", False, sub="Door Controller", states={"doorState": w}),
])
def test_what_makes_a_device_a_house_door(home, device):
    assert _names(home([device("ajar")], section="security")["open_doors"]) == [device("x").name]
    blank = home([device("")], section="security")
    assert [e["why"] for e in blank["unread"]] == ["its state reads 'blank'"]
    assert blank["looked_at"]["doors"] == {"total": 1, "open": 0, "shut": 0, "not_known": 1}


def test_a_door_is_known_by_the_sensor_or_opener_in_its_settings(home):
    contact = _contact("Reed", False, i=731600960)
    opener = RelayDevice("Motor", False, sub="Garage Controller", i=731600961)
    lamp = DimmerDevice("Lamp", True, i=731600962)
    for other, kind in ((contact, "open_doors"), (opener, "open_doors"), (lamp, "unclassified")):
        main = Device("Main", states={"doorState": "open"}, props={"uses": str(other.id)})
        reply = home([other, main], section="security")
        assert _names(reply[kind]) == ["Main"], kind


def test_a_door_reading_with_nothing_to_say_whose_door_is_named_not_counted(home):
    devices = [Device("Hatch 7", states={"doorState": "open"}),
               Device("Hatch 8", states={"doorState": "moved"}),
               Device("Hatch 9", states={"doorState": ""}),
               Device("Hatch 10", states={"doorState": "open"}, enabled=False)]
    reply = home(devices, section="security")
    assert reply["looked_at"]["doors"]["total"] == 0 and reply["unread"] == []
    assert [(e["name"], e["on"], e["state"]) for e in reply["unclassified"]] == [
        ("Hatch 7", True, "open"), ("Hatch 8", None, "moved")]
    text = _report(home, devices, "security")
    assert "2 other on/off or door sensors do not say what they watch" in text
    assert "Hatch 7 (open) and Hatch 8 (moved)" in text


# ── A lock that reads its own door ───────────────────────────────────────────

@pytest.mark.parametrize("states,door", [
    ({"doorOpen": "open", "doorSensor": "fitted"}, "open"),
    ({"doorOpen": "closed", "doorSensor": "fitted"}, "shut"),
    ({"doorOpen": "not known", "doorSensor": "fitted"}, "not_known"),
    ({"doorOpen": "not known", "doorSensor": "not known yet"}, None),
    ({"doorOpen": "no sensor", "doorSensor": "not fitted"}, None),
    ({"doorOpen": "no sensor"}, None),
    ({"doorOpen": "not known", "doorSensor": "not fitted"}, None),
    ({"doorOpen": ""}, None),
    ({"doorOpen": "", "doorState": "unknown"}, "not_known"),
    ({"doorState": ""}, None),
    ({"doorOpen": True}, "open"),
    ({"doorOpen": "False"}, "shut"),
    ({"doorOpen": "", "doorState": "open"}, "open"),
])
def test_the_door_a_lock_reads_for_itself(home, states, door):
    lock = _lock("Bolt", True, i=731600970)
    beside = Device("Bolt codes", states=states, props={"lockDeviceId": "731600970"})
    itself = _lock("Bolt", True, states=states)
    for devices in ([lock, beside], [itself]):
        reply = home(devices, section="security")
        looked = reply["looked_at"]
        assert looked["locks"] == {"total": 1, "unlocked": 0, "locked": 1, "not_known": 0}
        assert looked["doors"]["total"] == (1 if door else 0)
        if door:
            assert looked["doors"][door] == 1


# ── Away is not "could not be read" ──────────────────────────────────────────

@pytest.mark.parametrize("states", [{"online": False}, {"connected": "False"},
                                    {"reachable": "no"}, {"available": False},
                                    {"isOnline": False}])
def test_a_phone_that_is_away_is_absent(home, states):
    reply = home([SensorDevice("Phone A", False, sub="Presence", states=states)],
                 section="security")
    assert reply["looked_at"]["presence"] == {"total": 1, "present": 0, "absent": 1,
                                              "not_known": 0}


@pytest.mark.parametrize("change,why", [
    ({"states": {"deviceOnline": False}}, "not answering"),
    ({"states": {"availability": "offline"}}, "not answering"),
    ({"error": "lost"}, "in error"), ({"enabled": False}, "disabled"), ({"on": None}, "no state")])
def test_a_presence_sensor_that_has_failed_is_not_known(home, change, why):
    reply = home([SensorDevice("Phone A", **{"on": False, "sub": "Presence", **change})],
                 section="security")
    assert [e["why"] for e in reply["unread"]] == [why]


@pytest.mark.parametrize("states", [{"online": False}, {"connected": "False"},
                                    {"reachable": "no"}, {"available": False},
                                    {"isOnline": False}])
def test_any_other_sensor_that_is_not_answering_is_not_known(home, states):
    reply = home([_contact("Side Door", False, states=states)], section="security")
    assert [e["why"] for e in reply["unread"]] == ["not answering"]


# ── A number is not an alarm ─────────────────────────────────────────────────

def _supports(device, supports):
    device.supportsOnState = supports
    return device


@pytest.mark.parametrize("name", ["Kitchen Smoke Alarm Temperature", "Window Blind Lux",
                                  "Motion Sensor Battery"])
def test_a_sensor_that_only_gives_a_number_has_no_part(home, name):
    for device in (SensorDevice(name, None), _supports(SensorDevice(name, None), False),
                   _supports(SensorDevice(name, None, error="lost"), False)):
        devices = [device, SensorDevice("Kitchen", False, sub="Smoke"), _contact("Hall", False)]
        if device.errorState == "":
            assert "No alerts." in _report(home, devices, "alerts")
        reply = home(devices, section="security")
        assert reply["unread"] == [] and reply["looked_at"]["contacts"]["total"] == 1
        assert reply["looked_at"]["alarms"]["total"] == 1


@pytest.mark.parametrize("device", [
    SensorDevice("Kitchen", None, sub="Smoke"),
    _supports(SensorDevice("Kitchen", None, sub="Smoke"), False),
    _supports(SensorDevice("Cellar", None, sub="Water Leak"), False),
    _supports(SensorDevice("Cellar", None, sub="Gas Leak"), False),
    _supports(SensorDevice("Hall", None, sub="CO"), False),
    _supports(SensorDevice("Hall", None, sub="kSensorDeviceSubType.GlassBreak"), False),
    _supports(SensorDevice("Kitchen Smoke", None), True),
    SensorDevice("Kitchen Smoke", None, error="lost"),
    _supports(SensorDevice("Kitchen", None, sub="Smoke Detector"), True),
])
def test_an_alarm_with_no_reading_is_still_an_alarm(home, device):
    assert home([device], section="security")["looked_at"]["alarms"]["not_known"] == 1


# ── Sub-types that are a plugin's own words ──────────────────────────────────

@pytest.mark.parametrize("name,sub,found", [
    ("W", "Contact", "open_contacts"), ("W", "Door", "open_contacts"),
    ("W", "Window", "open_contacts"), ("W", "Leak", "active_alerts"),
    ("W", "CO Alarm", "active_alerts"), ("W", "COAlarm", "active_alerts"),
    ("W", "SmokeDetector", "active_alerts"), ("W", "PIR Motion", "active_motion"),
    ("W", "Room Occupancy", "presence"), ("W", "People Presence", "presence"),
    ("Cellar Leak", "Detector", "active_alerts"), ("Hall Motion", "Detector", "active_motion"),
    ("Cellar Leak", "Zone", "active_alerts"), ("Hall Motion", "Binary", "active_motion"),
    # On at a door may mean a person or a press there, not an open door.
    ("Front Door", "Detection", "unclassified"), ("W", "Opening", "unclassified"),
    ("Front", "Doorbell", "unclassified"), ("Front", "Door Lock", "unclassified"),
])
def test_a_sub_type_indigo_does_not_have_is_read_as_words(home, name, sub, found):
    reply = home([SensorDevice(name, True, sub=sub)], section="security")
    where = [k for k in ("open_contacts", "active_alerts", "active_motion", "presence",
                         "unclassified", "unread") if reply[k]]
    assert where == [found]


@pytest.mark.parametrize("sub", ["Button", "Scene Controller", "Remote"])
def test_a_press_is_not_a_reading(home, sub):
    assert home([SensorDevice("Front Door", True, sub=sub)],
                section="security")["unclassified"] == []


@pytest.mark.parametrize("sub", [
    "Analog", "Humidity", "Illuminance", "Pressure", "Temperature", "UV", "Vibration", "Voltage",
    "kSensorDeviceSubType.Vibration, ui=Door Shaker"])
def test_indigos_other_sub_types_have_no_part(home, sub):
    reply = home([SensorDevice("Front Door", True, sub=sub)], section="security")
    assert reply["unclassified"] == [] and reply["open_contacts"] == []


@pytest.mark.parametrize("sub", ["", "Binary", "Zone"])
def test_an_input_that_could_be_a_door_is_named(home, sub):
    assert _names(home([SensorDevice("Keller", True, sub=sub)],
                       section="security")["unclassified"]) == ["Keller"]
    assert home([SensorDevice("Keller", None, sub=sub)],
                section="security")["unclassified"] == []
    assert home([SensorDevice("Keller", True, sub=sub, enabled=False)],
                section="security")["unclassified"] == []


@pytest.mark.parametrize("name", ["Phone Presence", "Study Occupancy"])
def test_presence_is_known_by_name(home, name):
    assert _names(home([SensorDevice(name, True)], section="security")["presence"]) == [name]


# ── The picture's smaller rules ──────────────────────────────────────────────

def test_a_disabled_alarm_that_last_read_on_is_not_going_off(home):
    reply = home([SensorDevice("Cellar", True, sub="Water Leak", enabled=False)],
                 section="security")
    assert reply["active_alerts"] == []
    assert [(e["why"], e["last_read"]) for e in reply["unread"]] == [("disabled", "going off")]


def test_a_contact_with_an_unreadable_door_word_goes_by_its_own_on_or_off(home):
    reply = home([_contact("Side Door", False, states={"doorState": "unknown"})],
                 section="security")
    assert reply["unread"] == [] and reply["looked_at"]["contacts"]["shut"] == 1


def test_only_the_state_itself_is_read_not_its_parts(home):
    """Indigo adds doorState.open and doorState.ui beside a listed state."""
    door = Device("Garage Door", states={"doorState.open": "open", "doorState.ui": "Open",
                                         "doorState": "closed"})
    assert home([door], section="security")["looked_at"]["doors"]["shut"] == 1
    assert device_roles.door_state(Device("X", states={"garage.state": "open"})) is None


def test_ticked_boxes_in_a_doors_settings_are_not_device_ids():
    assert device_roles.ids_in_settings(
        Device("Garage Door", props={"notify": True, "quiet": False, "relayId": "42"})) == {42}


@pytest.mark.parametrize("kind", [SensorDevice, Device])
def test_a_device_that_cannot_be_looked_at_is_named_in_the_sentences(home, kind):
    class Broken(kind):
        @property
        def states(self):
            raise RuntimeError("gone")

        @states.setter
        def states(self, value):
            pass
    Broken.__name__ = kind.__name__
    text = _report(home, [Broken("Attic Door", False), _contact("Hall", False)], "security")
    assert "**1 could not be read**" in text and "Attic Door (could not be looked at" in text


def test_every_alarm_going_off_is_named(home):
    alarms = [SensorDevice(f"Cellar {n}", True, sub="Smoke") for n in range(30)]
    for section in ("alerts", "security"):
        text = _report(home, alarms, section)
        assert "**30 alarms going off**" in text and "Cellar 29" in text and "more" not in text


# ── Settings that must reach the report ──────────────────────────────────────

def test_the_saved_list_is_read_when_the_plugin_starts(monkeypatch):
    mod = load_plugin_module()
    seen = {}

    def stop_here(**values):
        seen.update(values)
        raise KeyboardInterrupt          # the rest of the start-up is not needed

    monkeypatch.setattr(mod.indigo.PluginBase, "__init__", lambda self, *a, **k: None,
                        raising=False)
    for name in ("logger", "indigo_log_handler", "plugin_file_handler"):
        monkeypatch.setattr(mod.Plugin, name, MagicMock(), raising=False)
    try:
        plugin = mod.Plugin("id", "Claude Bridge", "0", {"contacts_on_when_shut": "731600901",
                                                         "notification_sound": "bike"})
        assert plugin.contacts_on_when_shut == "731600901"
        monkeypatch.setattr(plugin, "_purge_orphan_prefs", lambda: None)
        monkeypatch.setattr(plugin, "_migrate_confirm_devices", lambda: None)
        monkeypatch.setattr(mod.runtime_config, "configure", stop_here)
        with pytest.raises(KeyboardInterrupt):
            plugin.startup()
        assert seen["contacts_on_when_shut"] == "731600901"
        assert seen["notification_sound"] == "bike"
    finally:
        monkeypatch.undo()
        runtime_config.configure(contacts_on_when_shut="", confirm_devices="",
                                 confirm_step_enabled=True, allow_destructive_delete=False)


def test_a_setting_kept_only_in_plugin_props_is_read(home):
    lock = RelayDevice("Front", False)
    del lock.ownerProps
    lock.pluginProps = {"IsLockSubType": True}
    assert _names(home([lock], section="security")["unlocked_locks"]) == ["Front"]


# ── Heating ──────────────────────────────────────────────────────────────────

def test_the_count_not_judged_is_of_heating_not_cooling(home):
    # Heating cannot be told; with no cooling setpoint, cooling can (it is not).
    reply = home([_zone(setpointHeat=20)], section="heating")
    assert (reply["not_judged_count"], reply["heating_count"], reply["cooling_count"]) == (1, 0, 0)


def test_a_zone_says_why_it_is_not_known_and_zones_come_by_name(home):
    zones = home([_zone("loft", error="no reply"), _zone("Hall"), _zone("attic")],
                 section="heating")["zones"]
    assert _names(zones) == ["attic", "Hall", "loft"]
    assert zones[2]["why_not_known"] == "in error" and "why_not_known" not in zones[1]


def test_the_mode_comes_from_the_property_when_no_state_holds_it(home):
    zone = _zone(setpointHeat=21, temperatureInput1=18)
    zone.hvacMode = "kHvacMode.Cool"
    assert [(z["mode"], z["heating"]) for z in home([zone], section="heating")["zones"]] == [
        ("cool", False)]


@pytest.mark.parametrize("states,mode,heating,cooling", [
    ({"hvacOperationMode": "Auto"}, "heat and cool", None, False),
    ({"hvacOperationMode": 1, "setpointCool": 20, "temperatureInput1": 25}, "heat", None, False),
    ({"hvacOperationMode": 4, "setpointCool": 20, "temperatureInput1": 25},
     "heating programme", None, False),
    ({"hvacOperationMode": 1, "setpointHeat": 20, "temperatureInput1": 20}, "heat", False, False),
    ({"hvacOperationMode": 2, "setpointCool": 20, "temperatureInput1": 20}, "cool", False, False),
])
def test_modes_and_a_room_at_its_setpoint(home, states, mode, heating, cooling):
    zone = home([_zone(**states)], section="heating")["zones"][0]
    assert (zone["mode"], zone["heating"], zone["cooling"]) == (mode, heating, cooling)


# ── Energy and the summary ───────────────────────────────────────────────────

@pytest.mark.parametrize("minutes,live", [(3, True), (10, True), (25, False)])
def test_how_old_is_old(home, minutes, live):
    inverter = _inverter(changed=datetime.now() - timedelta(minutes=minutes))
    figures = home([inverter], section="energy")["Inverter"]["figures"]
    assert figures == ("live" if live else "last known")


@pytest.mark.parametrize("change", [{"pluginId": "com.example.other"}, {"enabled": False}])
def test_only_the_plugins_own_enabled_devices_give_energy_figures(home, change):
    inverter = _inverter()
    for key, value in change.items():
        setattr(inverter, key, value)
    assert "No energy device was recognised." in _report(home, [inverter], "energy")


def test_an_old_tariff_and_decision_say_so(home):
    manager = _manager(tariffActive="flux", currentAction="Hold")
    manager.lastChanged = datetime.now() - timedelta(hours=1)
    when = device_time = manager.lastChanged.strftime("%H:%M")
    if manager.lastChanged.date() != datetime.now().date():      # run just after midnight
        when = f"{device_time} on {manager.lastChanged.day} {manager.lastChanged:%B}"
    text = _report(home, [manager], "energy")
    assert f"The tariff is flux (as it was at {when})." in text
    assert f"decision is *Hold* (as it was at {when})." in text


def test_a_tariff_not_yet_worked_out_is_not_shown(home):
    assert "tariff is" not in _report(home, [_manager(tariffActive="Initialising")], "energy")


def test_a_time_with_a_zone_is_turned_into_this_macs(home):
    elsewhere = timezone(timedelta(hours=9))
    fresh = _inverter(changed=datetime.now(elsewhere))
    old = _inverter(changed=datetime.now(elsewhere) - timedelta(hours=2))
    assert home([fresh], section="energy")["Inverter"]["figures"] == "live"
    assert home([old], section="energy")["Inverter"]["figures"] == "last known"


def test_the_reports_low_battery_limit_is_the_one_it_states(home):
    text = _report(home, [DimmerDevice("Lamp", False, states={"batteryLevel": 19}),
                          DimmerDevice("Bulb", False, states={"batteryLevel": 21})], "alerts")
    assert "**1 low battery** (20% or below): Lamp (19%)." in text


def test_the_summary_counts_disabled_devices(home):
    reply = home([DimmerDevice("Lamp", True), DimmerDevice("Bulb", True, enabled=False)])
    assert reply["device_counts"]["disabled"] == 1 and reply["device_counts"]["lights"] == 1


def test_the_example_filter_for_a_running_heater_finds_one():
    """The list_devices text gives this filter as its example."""
    from mcp_server.common.state_filter import StateFilter
    from mcp_server.registry import spec_for
    assert '{"hvacHeaterIsOn": true}' in spec_for("list_devices").description
    rows = [{"name": "Hall", "states": {"hvacHeaterIsOn": True}},
            {"name": "Loft", "states": {"hvacHeaterIsOn": False}}]
    assert _names(StateFilter.filter_by_state(rows, {"hvacHeaterIsOn": True})) == ["Hall"]
