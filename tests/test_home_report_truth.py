#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_home_report_truth.py
# Description: home_status can be trusted: every "all shut" is built from what
#              was looked at, alarms come first, heating goes by Indigo's own
#              flags, temperatures keep the unit Indigo shows, no energy figure
#              is guessed, and a cut list says so.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0
#
# Every test goes through MCPHandler's dispatcher unless it says otherwise.
# Thermostat states use Indigo's own names (hvacHeaterIsOn, hvacOperationMode
# 0 to 6, setpointHeat.ui), as measured on real Indigo in December 2026.

import json
import logging
from datetime import datetime, timedelta
from types import SimpleNamespace

import pytest

from conftest import FakeIndigoList, dispatch_tool, load_plugin_module
from mcp_server import runtime_config
from mcp_server.tools.home_status import home_status_handler as hs

_LOG = logging.getLogger("test-home-report")
SIGEN = "com.clives.indigoplugin.sigenergy-energy-manager"


class _Coll:
    """indigo.devices: iterating yields the objects; [] takes an id or one."""

    def __init__(self, items):
        self._items = {i.id: i for i in items}

    def __iter__(self):
        return iter(list(self._items.values()))

    def __len__(self):
        return len(self._items)

    def __contains__(self, key):
        return getattr(key, "id", key) in self._items

    def __getitem__(self, key):
        return self._items[getattr(key, "id", key)]


class _Dev:
    _next = 731600000

    def __init__(self, name, on=None, sub="", enabled=True, states=None, error="", props=None,
                 type_id="", plugin="com.example.plugin", i=None, changed=None):
        _Dev._next += 1
        self.id = i or _Dev._next
        self.name, self.onState, self.subType, self.enabled = name, on, sub, enabled
        self.states, self.errorState, self.ownerProps = states or {}, error, props or {}
        self.deviceTypeId, self.pluginId = type_id, plugin
        self.lastChanged = changed or datetime.now()


class SensorDevice(_Dev):
    pass


class RelayDevice(_Dev):
    pass


class DimmerDevice(_Dev):
    pass


class ThermostatDevice(_Dev):
    pass


class Device(_Dev):
    """What Indigo calls a plugin's custom device."""


def _contact(name, on, **kw):
    return SensorDevice(name, on, sub="Door/Window", **kw)


def _lock(name, on, **kw):
    return RelayDevice(name, on, props={"IsLockSubType": True}, **kw)


def _var(i, name, value):
    return SimpleNamespace(id=i, name=name, value=value)


@pytest.fixture
def home(tmp_path, monkeypatch):
    runtime_config.configure(contacts_on_when_shut="")

    def ask(devices=(), variables=(), **args):
        fake = SimpleNamespace(devices=_Coll(devices), variables=_Coll(variables),
                               triggers=_Coll([]), schedules=_Coll([]), actionGroups=_Coll([]))
        monkeypatch.setattr(hs, "indigo", fake)
        handler = hs.HomeStatusHandler(data_provider=None, logger=_LOG)
        return dispatch_tool(tmp_path, "home_status", args, home_status_handler=handler)

    yield ask
    runtime_config.configure(contacts_on_when_shut="")


def _report(home, devices, section, variables=()):
    reply = home(devices, variables, section="report", report_sections=[section])
    assert reply["success"], reply
    return reply["report"].split("\n## ", 1)[1]


# ── Doors, windows and locks ─────────────────────────────────────────────────

def test_an_empty_house_is_not_told_that_all_is_shut(home):
    text = _report(home, [], "security")
    assert "No door or window sensor was recognised." in text
    assert "No lock was found." in text
    assert "No smoke, leak or other alarm sensor was recognised." in text
    assert " shut" not in text and "locked" not in text


def test_the_all_clear_says_how_many_were_looked_at(home):
    text = _report(home, [_contact(f"Window {n}", False) for n in range(6)], "security")
    assert "All 6 door and window sensors read shut." in text
    assert "No lock was found." in text


@pytest.mark.parametrize("change,why", [
    ({"error": "Not responding"}, "in error"),
    ({"enabled": False}, "disabled"),
    ({"states": {"deviceOnline": False}}, "not answering"),
    ({"states": {"availability": "offline"}}, "not answering"),
])
def test_a_sensor_that_cannot_be_trusted_is_not_counted_as_shut(home, change, why):
    devices = [_contact("Hall Window", False), _contact("Back Door", False, **change)]
    text = _report(home, devices, "security")
    assert "1 could not be read" in text and f"Back Door ({why}, last read shut)" in text
    assert "1 of 2 door and window sensors reads shut." in text
    reply = home(devices, section="security")
    assert reply["looked_at"]["contacts"] == {"total": 2, "open": 0, "shut": 1, "not_known": 1}
    assert [(e["name"], e["why"]) for e in reply["unread"]] == [("Back Door", why)]
    assert home(devices)["security"]["not_known"][0]["name"] == "Back Door"


def test_an_open_door_and_an_unlocked_lock_in_error_keep_their_last_reading(home):
    text = _report(home, [_contact("Back Door", True, error="timeout"),
                          _lock("Front Lock", False, error="timeout")], "security")
    assert "Back Door (in error, last read open)" in text
    assert "Front Lock (in error, last read unlocked)" in text


@pytest.mark.parametrize("on,sentence", [(True, "The one lock reads locked."),
                                         (False, "**Unlocked**: Front Lock.")])
def test_one_lock(home, on, sentence):
    assert sentence in _report(home, [_lock("Front Lock", on)], "security")


def test_a_relay_whose_settings_cannot_be_read_may_be_a_lock(home):
    class Broken:
        def get(self, *a):
            raise RuntimeError("no")
        keys = get
    relay = RelayDevice("Porch", True)
    relay.ownerProps = Broken()
    reply = home([relay], section="security")
    assert reply["looked_at"]["locks"]["not_known"] == 1
    assert "may be a lock" in reply["unread"][0]["why"]


def test_one_device_that_raises_does_not_hide_the_rest_or_itself(home):
    class SensorDevice(_Dev):
        @property
        def states(self):
            raise RuntimeError("gone")

        @states.setter
        def states(self, value):
            pass
    reply = home([SensorDevice("Attic Door", False, sub="Door/Window"),
                  _contact("Patio Door", True)], section="security")
    assert [e["name"] for e in reply["open_contacts"]] == ["Patio Door"]
    assert [e["name"] for e in reply["unread"]] == ["Attic Door"]


def test_unnamed_on_off_sensors_are_mentioned_on_first(home):
    devices = [SensorDevice("Keller", False), SensorDevice("Haustür", True),
               SensorDevice("Zone 3", True, sub="Zone"), SensorDevice("Lux", True, sub="Illuminance"),
               SensorDevice("Doorbell Button", True, type_id="z2mButton")]
    text = _report(home, devices, "security")
    assert "3 other on/off sensors do not say what they watch" in text
    assert "Haustür (on), Zone 3 (on) and Keller (off)" in text
    reply = home(devices, section="security")
    assert [e["name"] for e in reply["unclassified"]] == ["Haustür", "Zone 3", "Keller"]


@pytest.mark.parametrize("name", ["Outdoor Sensor", "Indoor Sensor"])
def test_outdoor_is_not_a_door(home, name):
    assert home([SensorDevice(name, True)], section="security")["open_contacts"] == []


@pytest.mark.parametrize("sub", ["kSensorDeviceSubType.DoorWindow, ui=Patio Contact",
                                 "Door/Window, ui=Patio Contact"])
def test_a_sub_type_with_its_own_label_is_still_a_door(home, sub):
    reply = home([SensorDevice("Patio", True, sub=sub)], section="security")
    assert [e["name"] for e in reply["open_contacts"]] == ["Patio"]


# ── Doors that keep their own state ──────────────────────────────────────────

def _garage(word, top_on, bottom_on, **kw):
    top = _contact("Garage Top", top_on, i=731600901)
    bottom = _contact("Garage Bottom", bottom_on, i=731600902)
    door = Device("Garage Door", states={"doorState": word}, **{
        "props": {"topContactId": "731600901", "bottomContactId": "731600902",
                  "relayId": "731600903", "firstAlertMinutes": "15"}, **kw})
    opener = RelayDevice("Garage Opener", True, sub="Garage Controller", i=731600903)
    return [top, bottom, door, opener]


def test_a_shut_garage_door_speaks_for_its_own_sensors(home):
    reply = home(_garage("closed", True, False), section="security")
    assert reply["open_contacts"] == [] and reply["open_doors"] == []
    assert reply["unread"] == []
    assert {e["name"] for e in reply["left_to_a_door"]} == {"Garage Top", "Garage Bottom"}
    assert reply["looked_at"]["doors"] == {"total": 1, "open": 0, "shut": 1, "not_known": 0}
    assert reply["looked_at"]["contacts"]["total"] == 0


def test_sensors_named_in_a_list_setting_are_left_to_the_door(home):
    devices = _garage("closed", True, False, props={
        "contacts": FakeIndigoList(["731600901", 731600902]), "relayId": 731600903.0})
    reply = home(devices, section="security")
    assert reply["open_contacts"] == [] and reply["unread"] == []


@pytest.mark.parametrize("word", ["open", "Opening", "closing", "stopped", "stuck"])
def test_a_garage_door_that_is_not_shut_is_open_in_every_view(home, word):
    devices = _garage(word, False, False)
    assert [e["state"] for e in home(devices, section="security")["open_doors"]] == [word]
    assert [e["name"] for e in home(devices)["security"]["open"]] == ["Garage Door"]
    assert "**1 open**: Garage Door" in _report(home, devices, "security")


@pytest.mark.parametrize("word", ["unknown", "", "3", None])
def test_a_door_state_nobody_can_read_is_not_known(home, word):
    reply = home(_garage(word, False, True), section="security")
    assert [e["name"] for e in reply["unread"]] == ["Garage Door"]
    assert reply["looked_at"]["doors"]["shut"] == 0


def test_a_door_in_error_is_not_shut(home):
    reply = home(_garage("closed", True, False, error="sensor lost"), section="security")
    assert reply["unread"][0]["why"] == "in error" and reply["unread"][0]["last_read"] == "shut"


def test_an_opener_on_its_own_says_nothing_about_the_door(home):
    text = _report(home, [RelayDevice("Garage", False, sub="Garage Controller")], "security")
    assert "Garage (a door opener" in text and "reads shut" not in text


def test_a_lock_that_also_reports_its_door_gives_both(home):
    lock = _lock("Front Lock", False, states={"doorState": "open"})
    reply = home([lock], section="security")
    assert reply["unlocked_locks"] and reply["open_doors"]


# ── Contacts that read "on" when shut ────────────────────────────────────────

def test_the_owners_list_turns_a_contact_round_everywhere(home):
    shut, opened = _contact("Side Door", True), _contact("Loft Hatch Door", False)
    unnamed = SensorDevice("Keller", False)
    runtime_config.configure(
        contacts_on_when_shut=f"{shut.id}, {opened.id}, {unnamed.id}")
    devices = [shut, opened, unnamed]
    reply = home(devices, section="security")
    assert [e["name"] for e in reply["open_contacts"]] == ["Loft Hatch Door", "Keller"]
    assert reply["looked_at"]["contacts"]["shut"] == 1 and reply["unclassified"] == []
    assert [e["name"] for e in home(devices)["security"]["open"]] == ["Loft Hatch Door", "Keller"]
    assert "**2 open**: Loft Hatch Door and Keller." in _report(home, devices, "security")


def test_the_list_never_turns_an_alarm_round(home):
    smoke = SensorDevice("Kitchen", True, sub="Smoke")
    runtime_config.configure(contacts_on_when_shut=str(smoke.id))
    assert home([smoke], section="security")["active_alerts"]


def test_configure_checks_the_list_and_applies_it(monkeypatch):
    mod = load_plugin_module()
    door, smoke = _contact("Side Door", True), SensorDevice("Kitchen", False, sub="Smoke")
    lamp = DimmerDevice("Lamp", True)
    monkeypatch.setattr(mod.indigo, "devices", _Coll([door, smoke, lamp]), raising=False)
    monkeypatch.setattr(mod.indigo, "Dict", dict, raising=False)
    p = object.__new__(mod.Plugin)

    def check(text):
        return p.validatePrefsConfigUi({"contacts_on_when_shut": text})

    assert check("")[0] and check(f" {door.id} ")[0]
    ok, _, errors = check(f"{door.id}, 42, back door")
    assert not ok and "42, back, door" in errors["contacts_on_when_shut"]
    for wrong in (smoke, lamp):
        ok, _, errors = check(str(wrong.id))
        assert not ok and "Not a door or window sensor" in errors["contacts_on_when_shut"]


def test_a_save_reaches_the_running_plugin_and_clears_the_cache(monkeypatch):
    from unittest.mock import MagicMock
    mod = load_plugin_module()
    p = object.__new__(mod.Plugin)
    for name in ("logger", "indigo_log_handler", "plugin_file_handler", "mcp_handler",
                 "_reconfigure_webhooks", "_configure_claude_code", "_claude_code_setting"):
        monkeypatch.setattr(p, name, MagicMock(), raising=False)
    try:
        p._apply_prefs({"contacts_on_when_shut": "731600901", "notification_sound": " bike "})
        assert runtime_config.get("contacts_on_when_shut") == "731600901"
        assert runtime_config.get("notification_sound") == "bike"
        p.mcp_handler.tool_cache.clear.assert_called()
    finally:
        runtime_config.configure(contacts_on_when_shut="", notification_sound="", confirm_devices="",
                                 confirm_step_enabled=True, allow_destructive_delete=False)


# ── Presence is not motion ───────────────────────────────────────────────────

def test_presence_has_its_own_list(home):
    devices = [SensorDevice("Phone A", True, sub="Presence"),
               SensorDevice("Study Occupancy", False), SensorDevice("Hall", True, sub="Motion")]
    reply = home(devices, section="security")
    assert [e["name"] for e in reply["active_motion"]] == ["Hall"]
    assert [e["name"] for e in reply["presence"]] == ["Phone A"]
    text = _report(home, devices, "security")
    assert "Motion at 1 of 1 motion sensor: Hall." in text
    assert "1 of 2 presence sensors (people, phones or rooms) reads present: Phone A." in text


# ── Alarms first ─────────────────────────────────────────────────────────────

def test_an_alarm_going_off_leads_the_alerts_in_both_views(home):
    devices = [RelayDevice("Plug", False, error="offline"),
               SensorDevice("Kitchen", True, sub="Smoke")]
    text = _report(home, devices, "alerts")
    assert text.index("Kitchen") < text.index("Plug")
    assert "Alarm going off" in text and "No alerts" not in text
    alerts = home(devices)["alerts"]
    assert list(alerts)[0] == "alarms_going_off"
    assert alerts["alarms_going_off"][0]["name"] == "Kitchen"


@pytest.mark.parametrize("sub", ["Carbon Monoxide", "CO", "kSensorDeviceSubType.CO", "Tamper",
                                 "Water Leak", "Gas Leak", "Glass Break", "Smoke"])
def test_every_kind_of_alarm_is_known(home, sub):
    assert home([SensorDevice("Unit 4", True, sub=sub)])["alerts"]["alarms_going_off_total"] == 1


@pytest.mark.parametrize("name", ["Garden Floodlight", "Carbon Dioxide Level", "Spirit Level"])
def test_names_that_only_look_like_an_alarm_or_motion(home, name):
    reply = home([SensorDevice(name, True)], section="security")
    assert reply["active_alerts"] == [] and reply["active_motion"] == []


def test_an_alarm_that_last_read_on_shows_even_when_its_sensor_has_failed(home):
    text = _report(home, [SensorDevice("Cellar", True, sub="Water Leak", error="lost")], "alerts")
    assert "Alarm going off**: Cellar (in error, so this may be old)" in text


def test_the_all_clear_says_only_what_was_checked(home):
    lamp = DimmerDevice("Lamp", False, states={"batteryLevel": 80})
    text = _report(home, [lamp, SensorDevice("Kitchen", False, sub="Smoke")], "alerts")
    assert ("No alerts. Looked at 2 enabled devices for errors, 1 battery level for 20% or below "
            "and 1 smoke, leak or other alarm sensor.") in text
    assert "healthy" not in text


def test_an_alarm_that_cannot_be_read_is_no_all_clear(home):
    text = _report(home, [SensorDevice("Kitchen", False, sub="Smoke", enabled=False)], "alerts")
    assert "No alerts" not in text and "Kitchen (disabled, last read off)" not in text
    assert "Kitchen (disabled, last read quiet)" in text


# ── Heating ──────────────────────────────────────────────────────────────────

def _zone(name="Hall", **states):
    error = states.pop("error", "")
    return ThermostatDevice(name, states=states, error=error)


@pytest.mark.parametrize("states,heating,cooling", [
    # Indigo's own flags win over setpoint against room.
    ({"hvacHeaterIsOn": True, "setpointHeat": 20.0, "temperatureInput1": 20.3}, True, False),
    ({"hvacHeaterIsOn": False, "setpointHeat": 21.0, "temperatureInput1": 20.8}, False, False),
    ({"hvacHeaterIsOn": "False", "setpointHeat": 21.0, "temperatureInput1": 20.8}, False, False),
    ({"hvacHeaterIsOn": False, "hvacCoolerIsOn": True, "hvacOperationMode": 2,
      "setpointHeat": 70, "temperatureInput1": 68}, False, True),
    ({"hvacCoolerIsOn": True, "hvacOperationMode": 3, "setpointHeat": 70,
      "temperatureInput1": 68}, False, True),
    # Then the mode, as a number, a name or Indigo's enum.
    ({"hvacOperationMode": 2, "setpointHeat": 70, "temperatureInput1": 68}, False, False),
    ({"hvacOperationMode": 5, "setpointHeat": 70, "temperatureInput1": 68}, False, False),
    ({"hvacOperationMode": "Cool", "setpointHeat": 70, "temperatureInput1": 68}, False, False),
    ({"hvacOperationMode": "kHvacMode.Off", "setpointHeat": 70, "temperatureInput1": 68},
     False, False),
    # Then the setpoint against the room.
    ({"hvacOperationMode": 1, "setpointHeat": 21, "temperatureInput1": 18}, True, False),
    ({"setpointHeat": 8, "temperatureInput1": 19}, False, False),
    ({"setpointHeat": 21}, None, False),
    ({"setpointHeat": 21, "temperatureInput1": 18, "error": "no reply"}, None, None),
    ({"hvacOperationMode": 2, "setpointCool": 70, "temperatureInput1": 75}, False, True),
])
def test_what_a_zone_is_doing(home, states, heating, cooling):
    zone = home([_zone(**states)], section="heating")["zones"][0]
    assert (zone["heating"], zone["cooling"]) == (heating, cooling)


@pytest.mark.parametrize("value,words", [
    (0, "off"), (1, "heat"), ("2", "cool"), (3, "heat and cool"), (4, "heating programme"),
    (5, "cooling programme"), (6, "heating and cooling programme"), ("kHvacMode.Heat", "heat"),
    ("HeatCool", "heat and cool"), (9, "9"), ("Eco", "Eco"),
])
def test_the_mode_is_in_plain_words(home, value, words):
    zone = home([_zone(hvacOperationMode=value)], section="heating")["zones"][0]
    assert zone["mode"] == words


def test_temperatures_keep_the_unit_indigo_shows_or_none(home):
    fahrenheit = _zone("Den", **{"hvacHeaterIsOn": True, "setpointHeat": 70.0,
                                 "setpointHeat.ui": "70.0 °F", "temperatureInput1": 66.0,
                                 "temperatureInput1.ui": "66.0 °F"})
    bare = _zone("Loft", hvacHeaterIsOn=True, setpointHeat=70.0, temperatureInput1=66.0)
    text = _report(home, [fahrenheit, bare], "heating")
    assert "Den (room 66 °F, set to 70 °F)" in text
    assert "Loft (room 66, set to 70)" in text
    assert "°C" not in text
    zone = home([fahrenheit], section="heating")["zones"][0]
    assert zone["temperature_text"] == "66.0 °F" and zone["setpoint_heat_text"] == "70.0 °F"


def test_a_temperature_is_said_to_a_tenth(home):
    zone = _zone("Den", **{"hvacHeaterIsOn": True, "setpointHeat": 16.0,
                           "setpointHeat.ui": "16.00 degC", "temperatureInput1": 16.06,
                           "temperatureInput1.ui": "16.06 degC"})
    assert "Den (room 16.1 degC, set to 16 degC)" in _report(home, [zone], "heating")
    below = _zone("Loft", **{"hvacHeaterIsOn": True, "temperatureInput1": -0.21,
                            "temperatureInput1.ui": "-0.21 degC"})
    assert "Loft (room -0.2 degC)" in _report(home, [below], "heating")


def test_the_report_says_how_many_zones_could_not_be_judged(home):
    zones = [_zone("Hall", hvacHeaterIsOn=True), _zone("Loft", setpointHeat=20),
             _zone("Bath", hvacOperationMode=0, setpointHeat=14, temperatureInput1=8)]
    text = _report(home, zones, "heating")
    assert "There are **3 zones**: **1 heating**, 1 that could not be judged." in text
    assert "Could not be judged: Loft." in text and "Switched off: Bath." in text
    assert "There is **1 zone**: **1 heating**." in _report(home, zones[:1], "heating")


# ── Energy ───────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("name,value", [
    ("Kitchen_Socket_Count", "3"), ("Social_Mode", "on"), ("Moderate_Rain", "false"),
    ("Grid_Power_Cut", "false"), ("battery_soc", "87")])
def test_nothing_is_guessed_without_an_energy_device(home, name, value):
    variables = [_var(5, name, value)]
    text = _report(home, [], "energy", variables)
    assert "No energy device was recognised." in text
    assert "battery is at" not in text and "tariff is" not in text and "Currently" not in text
    reply = home([], variables, section="energy")
    assert "variables" not in reply and "recognised" in reply["note"]


def _inverter(changed=None, error="", **states):
    return Device("Inverter", type_id="sigenergyInverter", plugin=SIGEN, error=error,
                  changed=changed, states={"batterySoc": 64, "pvPowerWatts": 4000, **states})


def _manager(**states):
    return Device("Manager", type_id="batteryManager", plugin=SIGEN, states=states)


def test_the_tariff_and_decision_come_from_the_manager(home):
    text = _report(home, [_inverter(), _manager(
        tariffActive="flux", currentAction="Self Consumption", currentReason="Nothing to do.")],
        "energy", [_var(5, "elec_rate_now", "25.6271"), _var(6, "old_decision", "sell")])
    assert "Currently the battery is at **64%**, solar is generating **4.00 kW**." in text
    assert "The tariff is flux." in text
    assert "decision is *Self Consumption*: Nothing to do." in text
    assert "25.6271" not in text and "sell" not in text


def _at(hour, minute, days_ago=0):
    day = datetime.now() - timedelta(days=days_ago)
    return day.replace(hour=hour, minute=minute, second=0, microsecond=0)


@pytest.mark.parametrize("make", [
    lambda: _inverter(modbusConnected="False"),
    lambda: _inverter(error="offline"),
    lambda: _inverter(changed=datetime.now() - timedelta(hours=2), modbusConnected="True"),
])
def test_old_figures_are_not_called_current(home, make):
    inverter = make()
    text = _report(home, [inverter], "energy")
    assert text.count("Last known figures, from ") == 1 and "Currently" not in text
    assert inverter.lastChanged.strftime("%H:%M") in text
    assert "Inverter is " in _report(home, [inverter], "alerts")
    summary = home([inverter])
    assert "Inverter" in summary["alerts"]["energy_figures"]
    assert home([inverter], section="energy")["Inverter"]["figures"] == "last known"


def test_the_time_is_when_the_figures_were_read_and_carries_its_day(home):
    late = _inverter(changed=_at(0, 2, days_ago=1), modbusConnected="False",
                     lastUpdate="23:58:10")
    day = datetime.now() - timedelta(days=2)
    assert f"from 23:58 on {day.day} {day.strftime('%B')}:" in _report(home, [late], "energy")


def test_live_figures_are_current(home):
    inverter = _inverter(modbusConnected="True", lastUpdate="10:00:00")
    assert "Currently " in _report(home, [inverter], "energy")
    reply = home([inverter], [_var(5, "battery_soc", "64"), _var(6, "Kitchen_Socket", "on")],
                 section="energy")
    assert reply["Inverter"]["figures"] == "live" and reply["Inverter"]["states"]["batterySoc"] == 64
    assert reply["variables"] == {"battery_soc": "64"}
    assert not any(k.startswith("_") for k in reply["Inverter"])


# ── Size and cut lists ───────────────────────────────────────────────────────

def _big_house():
    """250 devices with real-length names, and a great deal wrong at once."""
    devices = []
    for n in range(50):
        devices += [
            _contact(f"Upstairs Landing Window Contact Sensor {n}", True,
                     states={"batteryLevel": 5}),
            _contact(f"Downstairs Hall Window Contact Sensor {n}", False, error="No reply " * 20),
            DimmerDevice(f"Living Room Feature Wall Lamp {n}", True),
            SensorDevice(f"Utility Room Water Leak Sensor {n}", True, sub="Water Leak"),
            _lock(f"Conservatory Sliding Door Lock {n}", False)]
    devices += [_inverter(**{f"state{n}": n for n in range(60)}), _manager(
        tariffActive="flux", currentAction="Self Consumption", currentReason="Because " * 60)]
    return devices, [_var(n, f"battery_mode_{n:03d}", "x" * 500) for n in range(100)]


def test_a_key_variable_named_as_a_credential_is_hidden(home):
    reply = home([], [_var(1, "octopus_api_key", "Made-Up-19"), _var(2, "battery_soc", "71")])
    assert {v["name"]: v["value"] for v in reply["key_variables"]} \
        == {"octopus_api_key": "********", "battery_soc": "71"}


def test_the_default_reply_stays_short_and_says_what_it_cut(home):
    reply = home(*_big_house())
    assert reply["success"], reply
    assert len(json.dumps(reply)) < 6000
    alerts = reply["alerts"]
    assert alerts["devices_in_error_total"] == 50 and alerts["low_battery_total"] == 50
    assert alerts["alarms_going_off_total"] == 50 and reply["key_variables_total"] == 100
    assert reply["lights_on_total"] == 50
    assert reply["security"]["looked_at"]["contacts"]["open"] == 50
    for name, tool in {"alarms_going_off": "section='security'", "devices_in_error": "audit",
                       "low_battery": "audit", "security.open": "section='security'",
                       "security.unlocked": "section='security'",
                       "security.not_known": "section='security'",
                       "lights_on": "list_devices", "key_variables": "list_variables"}.items():
        assert " of " in reply["cut_lists"][name] and tool in reply["cut_lists"][name], name
    assert "devices" not in reply and "include_devices" in reply["devices_note"]


def test_every_device_is_listed_when_asked(home):
    devices, _ = _big_house()
    reply = home(devices, include_devices=True)
    assert sum(len(v) for v in reply["devices"].values()) == 252
    assert "include_devices" in home([], section="energy", include_devices=True)["error"]


def test_nothing_is_marked_cut_in_a_small_house(home):
    reply = home([DimmerDevice("Lamp", True)])
    assert "cut_lists" not in reply and reply["lights_on_total"] == 1


def test_the_security_section_gives_the_whole_list(home):
    devices, _ = _big_house()
    reply = home(devices, section="security")
    assert len(reply["open_contacts"]) == 50 and len(reply["unlocked_locks"]) == 50


def test_a_long_sentence_in_the_report_counts_the_rest(home):
    devices, _ = _big_house()
    reply = home(devices, section="report", report_sections=["security"])
    assert "**50 open**" in reply["report"] and "and 38 more" in reply["report"]
    assert "section='security'" in reply["full_lists"]
    assert "full_lists" not in home([], section="report", report_sections=["security"])


# ── Report sections ──────────────────────────────────────────────────────────

@pytest.mark.parametrize("sections,named", [
    (["lights"], "'lights'"), (["Energy", "lock"], "'lock'"), ("garden", "'garden'"),
    ([1], "1")])
def test_an_unknown_section_is_refused_with_the_real_ones(home, sections, named):
    reply = home([], section="report", report_sections=sections)
    said = json.dumps(reply)
    assert reply.get("success") is not True and named in said
    assert "energy" in said and "automation" in said


@pytest.mark.parametrize("sections", ["energy", ["energy"], ["Energy", "energy"]])
def test_a_bare_word_is_one_section(home, sections):
    assert home([], section="report", report_sections=sections)["sections"] == ["energy"]


def test_no_sections_means_all(home):
    assert len(home([], section="report")["sections"]) == 6


# ── Lights that are switches ─────────────────────────────────────────────────

def test_a_switch_that_is_called_a_light_is_one(home):
    on = [RelayDevice(n, True) for n in ("Kitchen Light", "Hall_Lamp", "Porch LEDs", "AtticLight")]
    reply = home([*on, DimmerDevice("Study", True), RelayDevice("Loft Light", False)])
    assert {e["name"] for e in reply["lights_on"]} == {d.name for d in on} | {"Study"}
    assert reply["lights_on_total"] == 5 and "switches_on_total" not in reply
    assert reply["device_counts"]["lights"] == 6 and reply["device_counts"]["switches"] == 0


def test_other_switches_that_are_on_are_counted_and_said_not_to_be_lights(home):
    devices = [RelayDevice("Socket 3", True), RelayDevice("Kettle", True),
               RelayDevice("Heater", False), RelayDevice("Slight Fault", True),
               _lock("Front Door Light Lock", True),
               RelayDevice("Garage Light Door", True, sub="Garage Controller")]
    reply = home(devices)
    assert reply["lights_on"] == [] and reply["switches_on_total"] == 3
    note = reply["switches_note"]
    assert note.startswith("3 other switches and plugs are on and not in lights_on")
    assert "list_devices device_type='relay'" in note
    assert home(devices[:1])["switches_note"].startswith("1 other switch or plug is on and not")


def test_the_plug_of_a_lamp_with_a_device_of_its_own_is_not_a_light(home):
    reply = home([DimmerDevice("Hall Lamp", False), RelayDevice("Hall Lamp Plug", True),
                  DimmerDevice("Lamp", False), RelayDevice("Study Lamp", True),
                  RelayDevice("Hall_Lamp", True)])
    assert [e["name"] for e in reply["lights_on"]] == ["Study Lamp", "Hall_Lamp"]
    assert reply["switches_on_total"] == 1 and reply["device_counts"]["switches"] == 1


# ── Is the heat on? ──────────────────────────────────────────────────────────

def test_heat_taken_from_the_set_point_is_said_to_be(home):
    says = _zone("Study", hvacHeaterIsOn=True, setpointHeat=21.0, temperatureInput1=20.0)
    warm = _zone("Bedroom", setpointHeat=21.0, temperatureInput1=20.9)
    cool = _zone("Hall", setpointHeat=17.0, temperatureInput1=20.9)
    text = _report(home, [says], "heating")
    assert "**1 heating**" in text and "does not say" not in text and "do not say" not in text
    assert "It does not say whether the heat is on: that is taken from the set point" in _report(
        home, [warm, cool], "heating")
    assert "1 of those does not say" in _report(home, [says, warm], "heating")
    assert "They do not say" in _report(home, [warm, _zone(
        "Loft", setpointHeat=22.0, temperatureInput1=12.0)], "heating")
    reply = home([says, warm, cool], section="heating")
    assert [z.get("heating_from_setpoint") for z in sorted(
        reply["zones"], key=lambda z: z["name"])] == [True, True, None]
    assert reply["heating_note"].startswith("2 of the 3 do not say whether they call for heat")
    assert "heating_note" not in home([says], section="heating")
    assert "heating_from_setpoint" not in home([_zone("Attic")], section="heating")["zones"][0]


def test_a_thermostat_that_is_off_needs_no_working_out(home):
    off = _zone("Study", hvacOperationMode="Off", setpointHeat=21.0, temperatureInput1=20.0)
    [zone] = home([off], section="heating")["zones"]
    assert zone["heating"] is False and "heating_from_setpoint" not in zone


def test_a_disabled_thermostat_is_named_and_not_said_to_be_unrecognised(home):
    off = _zone("Study", setpointHeat=21.0, temperatureInput1=20.0)
    off.enabled = False
    assert "Disabled in Indigo, so not looked at: Study." in _report(home, [off], "heating")
    assert "recognised" not in _report(home, [off], "heating")
    both = _report(home, [off, _zone("Hall", setpointHeat=17.0, temperatureInput1=20.0)], "heating")
    assert "**1 zone**" in both and "not looked at: Study." in both
    assert home([off], section="heating")["disabled"] == ["Study"]
    assert "No thermostat or heating zone was recognised." in _report(home, [], "heating")
