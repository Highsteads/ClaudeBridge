"""
Home status handler for ClaudeBridge MCP server.

Answers "how is the house?" in four views and a written report:
  - home_status()         : counts, and only the devices worth a mention
  - energy_status()       : SigenEnergyManager's devices
  - heating_status()      : every thermostat device, with whether it is heating
  - security_status()     : doors, windows, locks, alarms, motion and presence
  - home_status_report()  : the same facts in sentences

What a device is comes from common/device_roles.py; what is open, unlocked or
going off comes from common/security_picture.py and from nowhere else.
"""

import logging
import re
from datetime import datetime, timedelta
from typing import Any, Callable, Dict, List, Optional, Tuple

try:
    import indigo
except ImportError:
    pass

from ..base_handler import BaseToolHandler
from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ..energy_tools.energy_tools_handler import SIGEN_PLUGIN_ID
from ...common.battery import LOW_BATTERY_RULE_ENABLED, ZERO_NOTE, battery_pct, battery_sweep
from ...common import device_roles
from ...common.device_errors import brief, could_not_read, errors_among
from ...common.device_props import redact_states, shown_variable_value
from ...common.walk import having, note_counts, note_unreadable, walk
from ...common.security_picture import (alarm_sentences, matters, names_text, not_known_sentence,
                                        security_in_words, security_picture)


def _thermostats(devices) -> List[Any]:
    """Every enabled thermostat, whichever plugin owns it. Selected by class:
    picking by plugin-id words missed Z-Wave, ecobee and Nest thermostats."""
    return [d for d in devices
            if getattr(d, "enabled", True) and device_roles.is_thermostat(d)]


def _disabled_thermostats(devices) -> List[str]:
    return [d.name for d in devices
            if not getattr(d, "enabled", True) and device_roles.is_thermostat(d)]


_WORKED_OUT = ("{} not say whether the heat is on: that is taken from the set point being above "
               "the room.")


def _first(states, *keys):
    """First key that is actually PRESENT, rather than first that is truthy.

    Battery percentage, solar watts, grid watts, a room temperature and a
    setpoint can all legitimately read 0, and an `or` chain treats 0 as absent —
    reporting a real measurement as missing, which is the worst direction to be
    wrong in. Returns None only when no key holds a value.
    """
    for key in keys:
        value = states.get(key)
        if value is not None:
            return value
    return None

# SigenEnergyManager device type IDs
SIGEN_INVERTER_TYPE  = "sigenergyInverter"
SIGEN_BATTERY_TYPE   = "sigenergyBattery"
SIGEN_MANAGER_TYPE   = "batteryManager"
_SIGEN_SECTIONS      = {SIGEN_INVERTER_TYPE: "Inverter", SIGEN_BATTERY_TYPE: "Battery",
                        SIGEN_MANAGER_TYPE: "batteryManager"}
# It writes its figures about once a minute; older than this and they are old.
SIGEN_OLD_AFTER      = timedelta(minutes=15)

VALID_SECTIONS = (
    "energy", "heating", "security", "devices", "alerts", "automation"
)

LOW_BATTERY_PCT = 20
SUMMARY_CAP     = 5          # rows of each list in the default view
REPORT_CAP      = 12         # names in one sentence of the report

# Whole words that mark a variable as worth showing. Pieces of words are not
# enough: "soc" is in Kitchen_Socket and "rate" is in Moderate_Rain.
_KEY_VARIABLE_WORDS = frozenset({
    "lux", "soc", "solar", "battery", "grid", "tariff", "rate",
    "temperature", "setpoint", "mode", "state", "status", "level",
    "octopus", "export", "import", "forecast",
})
_ENERGY_VARIABLE_WORDS = frozenset({
    "soc", "solar", "battery", "grid", "tariff", "export", "import", "kwh",
    "watt", "watts", "rate", "octopus", "forecast",
})


def _words(name: str) -> set:
    """A variable's name as whole words: battery_soc, batterySoc and
    "Battery SOC" all give {"battery", "soc"}."""
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", str(name))
    return set(re.findall(r"[a-z]+", split.lower()))


def _clip(text: Any, size: int = 60) -> str:
    text = str(text)
    return text if len(text) <= size else text[:size - 1] + "…"


def _short(entries: List[Any], name: str, cut: Dict[str, str],
           where: str, cap: int = SUMMARY_CAP) -> List[Any]:
    """The first `cap` entries. A list that was cut says so in `cut`, with how
    many there are and the call that gives the rest."""
    if len(entries) > cap:
        cut[name] = f"{cap} of {len(entries)} shown; {where} gives them all"
    return [_clip(e) if isinstance(e, str) else
            {k: _clip(v, 60 if k == "name" else 40) if isinstance(v, str) else v
             for k, v in e.items()}
            for e in entries[:cap]]


def _changed_at(dev) -> Optional[datetime]:
    """When the device last changed, or None. A time with a zone is turned into
    this Mac's own, so it can be compared with now."""
    when = getattr(dev, "lastChanged", None)
    if not isinstance(when, datetime):
        return None
    return when.astimezone().replace(tzinfo=None) if when.tzinfo else when


def _figures_time(section: Dict[str, Any]) -> str:
    """The time a Sigenergy device's figures were read: "14:32", with the date
    when it was not today, "" when nothing says. Its lastUpdate state is a time
    with no date, and lastChanged also moves when the link is lost, so the time
    comes from the first and the day from the second."""
    changed = section.get("_changed")
    when = changed
    said = re.match(r"(\d{1,2}):(\d{2})", str(section["states"].get("lastUpdate", "")))
    if said and int(said[1]) < 24 and int(said[2]) < 60:
        if changed is None:
            return f"{int(said[1]):02d}:{said[2]}"
        when = changed.replace(hour=int(said[1]), minute=int(said[2]), second=0, microsecond=0)
        if when > changed + timedelta(minutes=1):
            when -= timedelta(days=1)       # read before midnight, link lost after it
    if when is None:
        return ""
    if when.date() == datetime.now().date():
        return when.strftime("%H:%M")
    return when.strftime("%H:%M on ") + f"{when.day} {when.strftime('%B')}"


def _not_live(section: Dict[str, Any]) -> str:
    """Why a Sigenergy device's figures are not live, "" when they are."""
    if section.get("error"):
        return "in error"
    linked = section["states"].get("modbusConnected")
    if linked is not None and device_roles.text_bool(linked) is False:
        return "not answering"
    changed = section.get("_changed")
    if changed is not None and datetime.now() - changed > SIGEN_OLD_AFTER:
        return "not updated lately"
    return ""


def _dev_summary(dev) -> Dict[str, Any]:
    """Minimal device summary dict."""
    d = {
        "id":       dev.id,
        "name":     dev.name,
        "enabled":  dev.enabled,
        "plugin":   dev.pluginId,
    }
    # onState for relays/dimmers/sensors
    try:
        d["on"] = dev.onState
    except AttributeError:
        pass
    try:
        d["brightness"] = dev.brightness
    except AttributeError:
        pass
    in_error, not_read = errors_among([dev])
    if in_error:
        d["error"] = in_error[0][1]
    elif not_read:
        d["error_state_not_read"] = True
    return d


def _count(number: int, one: str, many: Optional[str] = None) -> str:
    return f"{number} {one if number == 1 else many or one + 's'}"


def _unit_of(name: str) -> str:
    """The power unit a state's name gives: "W", "kW" or "unknown". A unit is
    taken only from evidence; without it a figure is shown as it reads."""
    low = name.lower()
    if "kw" in low:
        return "kW"
    if "watt" in low or re.search(r"(^|[_\-\s])w$", low):
        return "W"
    return "unknown"


def _state_reading(states, *keys) -> Optional[Tuple[Any, str]]:
    for key in keys:
        value = _first(states, key)
        if value is not None:
            return value, _unit_of(key)
    return None


def _watts(reading: Tuple[Any, str]) -> Optional[float]:
    """Watts from a (value, unit) reading, or None when the unit is unknown or
    the value is not a number."""
    value, unit = reading
    if unit not in ("W", "kW"):
        return None
    try:
        return float(value) * (1000 if unit == "kW" else 1)
    except (ValueError, TypeError):
        return None


def _zone(dev) -> Dict[str, Any]:
    """One thermostat for the heating views. The _text fields are what Indigo
    shows, unit and all; a bare number there means the unit is not known."""
    states = device_roles.states_of(dev)
    zone: Dict[str, Any] = {"id": dev.id, "name": dev.name,
                            "plugin": getattr(dev, "pluginId", "")}
    mode = device_roles.thermostat_mode(dev)
    if mode:
        zone["mode"] = mode
    zone["heating"] = device_roles.thermostat_is_heating(dev)
    if device_roles.heating_is_worked_out(dev):
        zone["heating_from_setpoint"] = True
    zone["cooling"] = device_roles.thermostat_is_cooling(dev)
    why = device_roles.why_not_known(dev)
    if why:
        zone["why_not_known"] = why
    for field, keys in (
            ("temperature_text", ("temperatureInput1", "displayTemp", "temperature")),
            ("setpoint_heat_text", ("setpointHeat", "heatSetpoint", "setpoint")),
            ("setpoint_cool_text", ("setpointCool", "coolSetpoint"))):
        text = device_roles.reading_text(states, *keys)
        if text is not None:
            zone[field] = _clip(text, 30)
    # The numbers as they are held, then what Indigo and some plugins add.
    for key in ("setpoint", "temperature", "heatSetpoint", "coolSetpoint", "temperatureInput1",
                "displayTemp", "setpointHeat", "setpointCool", "hvacHeaterIsOn",
                "hvacCoolerIsOn", "zoneMode", "heatDemand"):
        if states.get(key) is not None:
            zone[key] = states[key]
    return zone


def _tenths(text: Optional[str]) -> Optional[str]:
    """A temperature as a person says it: "16.06 degC" is 16.1 degC and
    "16.00 degC" is 16 degC. Any other text is left as it is."""
    return re.sub(r"\d+\.\d+", lambda m: f"{float(m[0]):.1f}".removesuffix(".0"), text) if text else text


class HomeStatusHandler(BaseToolHandler):
    """Handler for comprehensive home state snapshots."""

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None,
        plugins: Optional[Callable[[], Dict[str, Any]]] = None,
    ):
        """plugins: list_plugins, which works out what is enabled and not running."""
        super().__init__(tool_name="home_status", logger=logger)
        self.data_provider = data_provider
        self._plugins = plugins

    def _every(self, collection, noun: str, *attributes: str):
        """Every object of a collection that these can be read from."""
        return walk(collection, having(*attributes), noun, self.logger)

    def _devices(self):
        return self._every(indigo.devices, "device", "id", "name", "enabled", "pluginId")

    def _plugins_down(self) -> Tuple[Optional[List[str]], List[str]]:
        """(plugins enabled and not running, plugins that could not be judged),
        from one look at the plugin folders. (None, []) when that look failed."""
        if self._plugins is None:
            return [], []
        try:
            reply = self._plugins()
        except Exception as exc:
            self.logger.debug(f"home_status: plugins could not be listed: {exc}")
            return None, []
        if not reply.get("success"):
            return None, []
        return list(reply.get("not_running") or []), list(reply.get("running_not_known") or [])

    # ────────────────────────────────────────────────────────────────────────
    # home_status — full snapshot
    # ────────────────────────────────────────────────────────────────────────

    def home_status(self, include_devices: bool = False) -> Dict[str, Any]:
        """
        Counts, and only the devices worth a mention: alarms, open, unlocked,
        not known, in error, low battery, lights on. Every enabled device is
        listed only when include_devices is true, so that the reply stays short
        in a big house.
        """
        self.log_incoming_request("home_status", {"include_devices": include_devices})
        try:
            ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

            # ── Devices by protocol ───────────────────────────────────────
            groups: Dict[str, List] = {
                "lights":    [],
                "sensors":   [],
                "switches":  [],
                "heating":   [],
                "energy":    [],
                "door_openers": [],
                "other":     [],
            }
            all_devices  = self._devices()
            enabled_devs = [d for d in all_devices if d.enabled]
            lights_on    = []
            switches_on  = 0
            dimmers      = [device_roles.words_of_name(d) for d in enabled_devs
                            if type(d).__name__ == "DimmerDevice"]

            for dev in enabled_devs:
                # Grouping
                # By device class, not plugin-id words: "shelly" put every
                # Shelly plug under energy, and a dimmer from any other plugin
                # was never a light.
                cls = type(dev).__name__
                pid = dev.pluginId.lower()
                if device_roles.is_door_opener(dev):
                    groups["door_openers"].append(dev)      # its on or off is a door
                elif device_roles.is_light(dev) and not (
                        cls == "RelayDevice" and device_roles.only_feeds_a_light(dev, dimmers)):
                    groups["lights"].append(dev)
                    if device_roles.on_state(dev):
                        lights_on.append({"id": dev.id, "name": dev.name})
                elif cls == "ThermostatDevice":
                    groups["heating"].append(dev)
                elif any(x in pid for x in ("sigenergy", "octopus")):
                    groups["energy"].append(dev)
                elif cls == "SensorDevice":
                    groups["sensors"].append(dev)
                elif cls == "RelayDevice":
                    groups["switches"].append(dev)
                    switches_on += bool(device_roles.on_state(dev)
                                        and not device_roles.is_lock(dev))
                else:
                    groups["other"].append(dev)

            in_error, no_error_state = errors_among(enabled_devs)
            errors = [{"id": dev.id, "name": dev.name, "error": err} for dev, err in in_error]

            # The one shared rule (common/battery.py); audit counts disabled
            # devices too, and each reply names the rule it used.
            sweep = battery_sweep(enabled_devs, LOW_BATTERY_PCT, include_disabled=False)
            low_batt = [{"id": dev.id, "name": dev.name, "battery_pct": pct}
                        for dev, pct in sweep["low"]]
            zero_batt = [{"id": dev.id, "name": dev.name} for dev in sweep["zero"]]

            # ── Key variables ─────────────────────────────────────────────
            variables = self._every(indigo.variables, "variable", "id", "name", "value")
            key_vars = sorted(({"id": v.id, "name": v.name,
                                "value": shown_variable_value(v.name, v.value)}
                               for v in variables
                               if _words(v.name) & _KEY_VARIABLE_WORDS),
                              key=lambda x: x["name"].lower())

            # ── Security ──────────────────────────────────────────────────
            picture   = security_picture(all_devices)
            not_known = [e for e in picture["unread"] if matters(e)]
            cut: Dict[str, str] = {}
            full_view = "home_status section='security'"

            # ── Automation summary ────────────────────────────────────────
            triggers  = self._every(indigo.triggers, "trigger", "enabled")
            schedules = self._every(indigo.schedules, "schedule", "enabled")
            groups_   = walk(indigo.actionGroups, None, "action group", self.logger)

            alerts: Dict[str, Any] = {
                "alarms_going_off":        _short(picture["active_alerts"], "alarms_going_off",
                                                  cut, full_view),
                "alarms_going_off_total":  len(picture["active_alerts"]),
                "alarm_sensors_looked_at": picture["looked_at"]["alarms"]["total"],
                "devices_in_error":        _short(errors, "devices_in_error", cut,
                                                  "audit check='errors'"),
                "devices_in_error_total":  len(errors),
                "low_battery":             _short(low_batt, "low_battery", cut,
                                                  "audit check='low_battery'"),
                "low_battery_total":       len(low_batt),
                "battery_reported_zero":   _short(zero_batt, "battery_reported_zero", cut,
                                                  "audit check='low_battery'"),
                "low_battery_rule":        LOW_BATTERY_RULE_ENABLED,
            }
            down, not_judged = self._plugins_down()
            if down is None:
                alerts["plugins_note"] = "Whether every plugin is running could not be read."
            else:
                alerts["plugins_not_running"] = _short(down, "plugins_not_running", cut,
                                                       "list_plugins")
                if not_judged:
                    alerts["plugins_not_judged"] = _short(not_judged, "plugins_not_judged", cut,
                                                          "list_plugins")
            energy = self._energy_in_brief(self._sigen_snapshot(all_devices))
            if energy.get("not_live"):
                alerts["energy_figures"] = energy["not_live"]

            result = {
                "success":   True,
                "timestamp": ts,
                "alerts":    alerts,
                "security": {
                    # Doors that keep their own state, then contacts.
                    "open":           _short(picture["open_doors"] + picture["open_contacts"],
                                             "security.open", cut, full_view),
                    "unlocked":       _short(picture["unlocked_locks"], "security.unlocked",
                                             cut, full_view),
                    "not_known":      _short(not_known, "security.not_known", cut, full_view),
                    "unclassified":   len(picture["unclassified"]),
                    "looked_at":      {k: v for k, v in picture["looked_at"].items()
                                       if k in ("doors", "contacts", "locks")},
                },
                "lights_on": _short(lights_on, "lights_on", cut,
                                    "list_devices state_filter={\"onState\": true} with "
                                    "device_type='dimmer', and again with 'relay'"),
                "lights_on_total": len(lights_on),
                "device_counts": {**{k: len(v) for k, v in groups.items()},
                                  "disabled": len(all_devices) - len(enabled_devs)},
                "key_variables": _short(key_vars, "key_variables", cut, "list_variables"),
                "key_variables_total": len(key_vars),
                "energy":  energy,
                "automation": {
                    "enabled_triggers":  sum(1 for t in triggers if t.enabled),
                    "enabled_schedules": sum(1 for s in schedules if s.enabled),
                    "total_triggers":    len(triggers) + triggers.unreadable,
                    "total_schedules":   len(schedules) + schedules.unreadable,
                    "total_action_groups": len(groups_) + groups_.unreadable,
                },
            }
            note_counts(result, devices=all_devices, variables=variables, triggers=triggers,
                        schedules=schedules, action_groups=groups_)
            if switches_on:
                result["switches_on_total"] = switches_on
                result["switches_note"] = (
                    ("1 other switch or plug is on" if switches_on == 1 else
                     f"{switches_on} other switches and plugs are on")
                    + " and not in lights_on, because the name does not say light or the light has "
                      "a device of its own. Any of them may still feed a lamp: list_devices "
                      "device_type='relay' state_filter={\"onState\": true} names them.")
            if cut:
                result["cut_lists"] = cut
            if include_devices:
                result["devices"] = {k: [_dev_summary(d) for d in v]
                                     for k, v in groups.items() if v}
            else:
                result["devices_note"] = ("Only devices worth a mention are named. For every "
                                          "enabled device use include_devices=true, or "
                                          "list_devices a page at a time.")
            # Named, so that an empty list above is not read as all well.
            passed_over = could_not_read({"error_state": [brief(d) for d in no_error_state],
                                          "battery": [brief(d) for d in sweep["unusable"]]}, 10)
            if passed_over:
                result["alerts"]["could_not_read"] = passed_over
            self.log_tool_outcome("home_status", True, "Home status snapshot complete")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "home_status")

    # ────────────────────────────────────────────────────────────────────────
    # home_status_report — configurable prose narrative
    # ────────────────────────────────────────────────────────────────────────

    def home_status_report(self, sections: Optional[List[str]] = None) -> Dict[str, Any]:
        """
        Generate a configurable markdown prose report of home status.
        Claude should present the `report` field directly to the user.

        sections: list of section names to include.
                  Valid: energy, heating, security, devices, alerts, automation
                  Default: all sections.
        """
        self.log_incoming_request("home_status_report", {"sections": sections})
        try:
            if isinstance(sections, str):
                sections = [sections]
            active = []
            for name in sections or VALID_SECTIONS:
                word = name.strip().lower() if isinstance(name, str) else name
                if not isinstance(word, str) or word not in VALID_SECTIONS:
                    message = (f"{name!r} is not a report section. The sections are "
                               f"{', '.join(VALID_SECTIONS)}.")
                    self.log_tool_outcome("home_status_report", False, message)
                    return {"success": False, "error": message}
                if word not in active:
                    active.append(word)

            # Snapshot the device collection ONCE and reuse it for every
            # section that iterates devices (alerts, heating, security, devices).
            # Iterating the live indigo.devices collection separately per
            # section meant several full passes over the whole estate per call.
            all_devices  = self._devices()
            enabled_devs = [d for d in all_devices if d.enabled]
            picture = security_picture(all_devices) if {"alerts", "security"} & set(active) else {}
            snap    = self._sigen_snapshot(all_devices) if {"alerts", "energy"} & set(active) else {}

            read: Dict[str, Any] = {"devices": all_devices}     # what the sections read

            ts    = datetime.now().strftime("%A %-d %B %Y, %H:%M")
            lines: List[str] = [f"# Home Status Report\n*{ts}*\n"]

            # ── Alerts section ─────────────────────────────────────────────
            if "alerts" in active:
                lines += ["## Alerts", *self._alert_lines(enabled_devs, picture, snap,
                                                          all_devices.unreadable), ""]

            # ── Energy section ─────────────────────────────────────────────
            if "energy" in active:
                lines += ["## Energy", *self._energy_lines(snap), ""]

            # ── Heating section ────────────────────────────────────────────
            if "heating" in active:
                lines += ["## Heating", *self._heating_lines(all_devices), ""]

            # ── Security section ───────────────────────────────────────────
            if "security" in active:
                lines += ["## Security", *security_in_words(picture, REPORT_CAP), ""]

            # ── Devices section ────────────────────────────────────────────
            if "devices" in active:
                total    = len(all_devices)
                enabled  = len(enabled_devs)
                disabled = total - enabled
                lines.append("## Devices")
                lines.append(
                    f"There are **{total} devices** in Indigo: "
                    f"{enabled} enabled"
                    + (f", {disabled} disabled." if disabled else ".")
                )
                if all_devices.unreadable:
                    lines.append(f"{_count(all_devices.unreadable, 'more device')} could not "
                                 f"be read.")
                lines.append("")

            # ── Automation section ─────────────────────────────────────────
            if "automation" in active:
                triggers  = self._every(indigo.triggers, "trigger", "enabled")
                schedules = self._every(indigo.schedules, "schedule", "enabled")
                total_ags = len(walk(indigo.actionGroups))
                read.update(triggers=triggers, schedules=schedules)
                lines.append("## Automation")
                lines.append(
                    f"Running **{sum(1 for t in triggers if t.enabled)} of {len(triggers)} "
                    f"triggers**, **{sum(1 for s in schedules if s.enabled)} of "
                    f"{len(schedules)} schedules**, and **{total_ags} action groups**."
                )
                missed = triggers.unreadable + schedules.unreadable
                if missed:
                    lines.append(f"{_count(missed, 'trigger or schedule', 'triggers or schedules')}"
                                 f" could not be read and {'is' if missed == 1 else 'are'} "
                                 f"not counted.")
                lines.append("")

            report = "\n".join(lines)
            result = {
                "success":   True,
                "timestamp": ts,
                "sections":  active,
                "report":    report,
                "full_lists": ("A sentence that ends 'and N more' was cut. Every name: "
                               "home_status section='security' or 'heating', audit "
                               "check='errors' or 'low_battery'."),
            }
            if " more" not in report:
                del result["full_lists"]
            # Beside the prose too: what says so there is never cached.
            note_counts(result, **read)
            self.log_tool_outcome("home_status_report", True,
                                  f"Report generated ({', '.join(active)})")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "home_status_report")

    # ── The report's sentences ───────────────────────────────────────────────

    def _alert_lines(self, enabled_devs, picture, snap, unreadable: int = 0) -> List[str]:
        """Alarms first, then what could not be read, errors and batteries. The
        all-clear says only what was looked at."""
        in_error, unread_errors = errors_among(enabled_devs)
        errors   = [dev.name for dev, _error in in_error]
        sweep    = battery_sweep(enabled_devs, LOW_BATTERY_PCT, include_disabled=False)
        low_batt = [f"{dev.name} ({pct}%)" for dev, pct in sweep["low"]]
        lines: List[str] = []
        if picture["active_alerts"]:
            lines += alarm_sentences(picture)
        unread = not_known_sentence([e for e in picture["unread"] if e.get("kind") == "alarm"],
                                    REPORT_CAP)
        if unread:
            lines.append(f"Alarm sensors: {unread}")
        not_live = self._energy_in_brief(snap).get("not_live")
        if not_live:
            lines.append(not_live)
        if errors:
            lines.append(f"**{_count(len(errors), 'device')} in error**: "
                         f"{names_text(errors, REPORT_CAP)}.")
        if low_batt:
            lines.append(f"**{_count(len(low_batt), 'low battery', 'low batteries')}** "
                         f"({LOW_BATTERY_PCT}% or below): {names_text(low_batt, REPORT_CAP)}.")
        if sweep["zero"]:
            zero = [dev.name for dev in sweep["zero"]]
            lines.append(f"**{_count(len(zero), 'device reports', 'devices report')} a battery "
                         f"of 0%** ({ZERO_NOTE}): {names_text(zero, REPORT_CAP)}.")
        if unreadable:
            lines.append(f"**{_count(unreadable, 'device')} could not be read** at all, so "
                         f"nothing here covers {'it' if unreadable == 1 else 'them'}.")
        down, not_judged = self._plugins_down()
        if down:
            lines.append(f"**{_count(len(down), 'plugin is', 'plugins are')} switched on but not "
                         f"running**: {names_text(down, REPORT_CAP)}.")
        if down is None or not_judged:
            lines.append("Whether every plugin is running could not be read"
                         + (f": {names_text(not_judged, REPORT_CAP)}" if not_judged else "") + ".")
        for devs, what in ((unread_errors, "errors"), (sweep["unusable"], "a low battery")):
            if devs:
                lines.append(f"**{_count(len(devs), 'device')} could not be checked** for {what}: "
                             f"{names_text([str(brief(d)['name']) for d in devs], REPORT_CAP)}.")
        alarms = picture["looked_at"]["alarms"]["total"]
        if not lines:
            batteries = sum(1 for d in enabled_devs if battery_pct(d) is not None)
            lines.append(
                f"No alerts. Looked at {_count(len(enabled_devs), 'enabled device')} for "
                f"errors, {_count(batteries, 'battery level')} for {LOW_BATTERY_PCT}% or below "
                f"and {_count(alarms, 'smoke, leak or other alarm sensor')}.")
        if not alarms:
            lines.append("No smoke, leak or other alarm sensor was recognised.")
        return lines

    def _energy_lines(self, snap) -> List[str]:
        """The figures SigenEnergyManager publishes, in a sentence. Nothing is
        guessed from the names of variables: a house without that plugin was
        told its battery level from a variable called Kitchen_Socket_Count."""
        sections = {k: v for k, v in snap.items() if k != "variables"}
        if not sections:
            return ["No energy device was recognised. This section reads the Sigenergy Energy "
                    "Manager plugin's devices."]
        soc = solar = grid = None           # power is (value, unit)
        source = None
        for section in sections.values():
            states = section["states"]
            # _first, not `or`: every one of these can legitimately be 0 — a
            # flat battery, no sun, nothing crossing the meter.
            found = {
                "soc":   _first(states, "batterySOC", "soc", "batterySoc"),
                # SigenEnergyManager's names first (pvPowerWatts and
                # gridPowerWatts, + import / - export), then older ones.
                "solar": _state_reading(states, "pvPowerWatts", "pvPower", "solarPower",
                                        "pvWatts"),
                "grid":  _state_reading(states, "gridPowerWatts", "gridPower", "gridWatts"),
            }
            if source is None and any(v is not None for v in found.values()):
                source = section
            soc   = found["soc"] if soc is None else soc
            solar = found["solar"] if solar is None else solar
            grid  = found["grid"] if grid is None else grid

        parts: List[str] = []
        if soc is not None:
            parts.append(f"the battery is at **{soc}%**")
        if solar is not None:
            watts = _watts(solar)
            parts.append(f"solar reads **{solar[0]}** (unit unknown)" if watts is None else
                         f"solar is generating **{watts / 1000:.2f} kW**")
        if grid is not None:
            watts = _watts(grid)
            if watts is None:
                parts.append(f"the grid meter reads **{grid[0]}** (unit unknown)")
            elif watts > 50:
                parts.append(f"drawing **{watts:.0f} W from the grid**")
            elif watts < -50:
                parts.append(f"exporting **{abs(watts):.0f} W to the grid**")
            else:
                parts.append("not importing or exporting")
        if not parts:
            lines = ["The energy devices give no battery, solar or grid figure."]
        elif _not_live(source):
            when = _figures_time(source)
            lines = [f"Last known figures, {f'from {when}' if when else 'of unknown age'}: "
                     + ", ".join(parts) + "."]
        else:
            lines = ["Currently " + ", ".join(parts) + "."]

        # The tariff and the decision come from the manager's own states, never
        # from the first variable with "rate" in its name.
        manager = sections.get("batteryManager")
        if manager:
            states = manager["states"]
            when = _figures_time(manager) if _not_live(manager) else None
            old = "" if when is None else (f" (as it was at {when})" if when else
                                           " (as last known)")
            tariff = str(states.get("tariffActive") or "").strip()
            if tariff and tariff.lower() != "initialising":
                lines.append(f"The tariff is {tariff}{old}.")
            action = str(states.get("currentAction") or "").strip()
            reason = str(states.get("currentReason") or "").strip().rstrip(".")
            if action:
                lines.append(f"The battery manager's decision is *{action}*"
                             + (f": {reason}" if reason else "") + f"{old}.")
        return lines

    @staticmethod
    def _heating_lines(devices) -> List[str]:
        zones = [_zone(dev) for dev in _thermostats(devices)]
        disabled = _disabled_thermostats(devices)
        not_looked_at = ([f"Disabled in Indigo, so not looked at: "
                          f"{names_text(disabled, REPORT_CAP)}."] if disabled else [])
        if not zones:
            return not_looked_at or ["No thermostat or heating zone was recognised."]

        def words(zone, target):
            room, want = (_tenths(zone.get(key)) for key in ("temperature_text", target))
            said = [t for t in (f"room {room}" if room else "",
                                f"set to {want}" if want else "") if t]
            return zone["name"] + (f" ({', '.join(said)})" if said else "")

        heating = [z for z in zones if z["heating"]]
        cooling = [z for z in zones if z["cooling"] and not z["heating"]]
        unknown = [z["name"] for z in zones if z["heating"] is None]
        off     = [z["name"] for z in zones if z.get("mode") == "off" and z["heating"] is False]
        total = len(zones)
        lines = [f"There {'is' if total == 1 else 'are'} **{_count(total, 'zone')}**: "
                 f"**{len(heating)} heating**"
                 + (f", {len(cooling)} cooling" if cooling else "")
                 + (f", {len(unknown)} that could not be judged" if unknown else "") + "."]
        if heating:
            lines.append("Heating: " + names_text(
                [words(z, "setpoint_heat_text") for z in heating], REPORT_CAP) + ".")
        if cooling:
            lines.append("Cooling: " + names_text(
                [words(z, "setpoint_cool_text") for z in cooling], REPORT_CAP) + ".")
        if off:
            lines.append(f"Switched off: {names_text(off, REPORT_CAP)}.")
        if unknown:
            lines.append(f"Could not be judged: {names_text(unknown, REPORT_CAP)}.")
        guessed = sum(1 for z in heating if z.get("heating_from_setpoint"))
        if guessed:
            one = guessed == 1
            lines.append(_WORKED_OUT.format(
                ("It does" if one else "They do") if guessed == len(heating) else
                f"{guessed} of those {'does' if one else 'do'}"))
        return lines + not_looked_at

    # ────────────────────────────────────────────────────────────────────────
    # energy_status
    # ────────────────────────────────────────────────────────────────────────

    def energy_status(self) -> Dict[str, Any]:
        """Return SigenEnergyManager device states as an energy snapshot."""
        self.log_incoming_request("energy_status", {})
        try:
            devices   = self._devices()
            variables = self._every(indigo.variables, "variable", "id", "name", "value")
            snap = self._sigen_snapshot(devices, variables)
            result: Dict[str, Any] = {"success": True}
            for name, section in snap.items():
                if name == "variables":
                    result[name] = section
                    continue
                shown = {k: v for k, v in section.items() if not k.startswith("_")}
                why = _not_live(section)
                shown["figures"] = "live" if not why else "last known"
                if why:
                    shown["why"], shown["figures_from"] = why, _figures_time(section) or None
                result[name] = shown
            if not snap:
                # This view reads SigenEnergyManager devices only; say so
                # rather than hand another house an unexplained empty answer.
                result["note"] = ("No energy device was recognised. This section reads the "
                                  "Sigenergy Energy Manager plugin's inverter, battery and "
                                  "manager devices; for any other meter use get_device_by_id "
                                  "or device_history.")
            note_counts(result, devices=devices, variables=variables)
            self.log_tool_outcome("energy_status", True, "Energy snapshot complete")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "energy_status")

    def _sigen_snapshot(self, devices=None, variables=None) -> Dict[str, Any]:
        """SigenEnergyManager's enabled devices by section name, each with its
        states, error and last change. Empty in a house without them: then the
        energy-sounding variables are left out too, since nothing says what
        they mean."""
        snap: Dict[str, Any] = {}
        for dev in self._devices() if devices is None else devices:
            if not dev.enabled or getattr(dev, "deviceTypeId", "") not in _SIGEN_SECTIONS \
                    or getattr(dev, "pluginId", "") != SIGEN_PLUGIN_ID:
                continue
            changed = _changed_at(dev)
            section = {
                "id":     dev.id,
                "name":   dev.name,
                "states": redact_states(device_roles.states_of(dev)),
                "last_changed": changed.strftime("%Y-%m-%d %H:%M:%S") if changed else None,
                "_changed": changed,
            }
            if device_roles.error_text(dev):
                section["error"] = device_roles.error_text(dev)
            snap[_SIGEN_SECTIONS[dev.deviceTypeId]] = section
        if snap:
            if variables is None:
                variables = self._every(indigo.variables, "variable", "id", "name", "value")
            energy_vars = {v.name: shown_variable_value(v.name, v.value) for v in variables
                           if _words(v.name) & _ENERGY_VARIABLE_WORDS}
            if energy_vars:
                snap["variables"] = energy_vars
        return snap

    def _energy_in_brief(self, snap) -> Dict[str, Any]:
        """The energy part of the default view: the report's own sentences, and
        a line saying which device has stopped giving live figures."""
        brief: Dict[str, Any] = {"recognised": bool(snap), "in_words": [
            _clip(line, 200) for line in self._energy_lines(snap)]}
        old = [(section, _not_live(section)) for name, section in snap.items()
               if name != "variables" and _not_live(section)]
        if old:
            brief["not_live"] = " ".join(
                f"{section['name']} is {why}; its figures are "
                + (f"from {_figures_time(section)}." if _figures_time(section)
                   else "of unknown age.")
                for section, why in old)
        if snap:
            brief["more"] = "home_status section='energy' gives every figure"
        return brief

    # ────────────────────────────────────────────────────────────────────────
    # heating_status
    # ────────────────────────────────────────────────────────────────────────

    def heating_status(self) -> Dict[str, Any]:
        """Every enabled thermostat: its mode, temperatures, setpoints and
        whether it is heating or cooling (null where it cannot be told)."""
        self.log_incoming_request("heating_status", {})
        try:
            devices = self._devices()
            zones = [_zone(dev) for dev in _thermostats(devices)]
            zones.sort(key=lambda x: x["name"].lower())
            result = {
                "success": True,
                "count":   len(zones),
                "heating_count":    sum(1 for z in zones if z["heating"]),
                "cooling_count":    sum(1 for z in zones if z["cooling"]),
                "not_judged_count": sum(1 for z in zones if z["heating"] is None),
                "zones":   zones,
            }
            note_unreadable(result, devices.unreadable, "device")
            guessed = sum(1 for z in zones if z.get("heating_from_setpoint"))
            if guessed:
                result["heating_note"] = (
                    f"{guessed} of the {len(zones)} do not say whether they call for heat "
                    f"(heating_from_setpoint). Those are taken as heating where the set point is "
                    f"above the room, which is likely and not certain.")
            disabled = _disabled_thermostats(devices)
            if disabled:
                result["disabled"] = disabled
            self.log_tool_outcome("heating_status", True, f"{len(zones)} zones")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "heating_status")

    # ────────────────────────────────────────────────────────────────────────
    # security_status
    # ────────────────────────────────────────────────────────────────────────

    def security_status(self) -> Dict[str, Any]:
        """What is open, unlocked, going off, moving or not known, in lists
        and in words, with how many of each kind were looked at."""
        self.log_incoming_request("security_status", {})
        try:
            devices = self._devices()
            snap = security_picture(devices)
            cut: Dict[str, str] = {}
            result = {
                "success": True,
                "in_words": security_in_words(snap, SUMMARY_CAP),
                "summary": {k: len(v) for k, v in snap.items() if isinstance(v, list)},
                **snap,
                "unclassified": _short(snap["unclassified"], "unclassified", cut,
                                       "list_devices device_type='sensor'", cap=20),
            }
            if cut:
                result["cut_lists"] = cut
            note_unreadable(result, devices.unreadable, "device")
            self.log_tool_outcome("security_status", True,
                                  f"{len(snap['open_contacts'])} open contacts, "
                                  f"{len(snap['unlocked_locks'])} unlocked")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "security_status")
