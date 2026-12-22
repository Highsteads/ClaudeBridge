"""
Indigo data provider implementation for accessing Indigo entities.
"""

try:
    import indigo
except ImportError:
    pass

import json
import logging
import math
import re
import threading
import time
import uuid
from dataclasses import dataclass, field
from itertools import zip_longest
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from .. import runtime_config
from ..common import names
from ..common import command_check, device_capabilities, device_roles, timed_commands
from ..common.arg_coercion import whole_number, whole_seconds
from ..common.device_props import (device_dict, device_props, redact_entity_data,
                                   shown_variable_value, variable_dict)
from ..common.device_rows import slim_rows
from ..common.refusals import CallerError, FIND_IT, failure_reply, no_such
from ..common.text_safety import fault_text, short_label
from ..common.walk import ReadFailed, Rows, walk
from ..common.words import names_holding


def _to_variable_string(value) -> str:
    """Render a JSON value as an Indigo variable value.

    Indigo variables are ALWAYS strings. One helper for both the create and the
    update path, because they drifted: update normalised bools and null, create
    used a bare str() and wrote "True" and "None".

    - bool -> Indigo's lowercase "true"/"false"; str(True) gives "True", which no
      trigger or condition in Indigo compares against.
    - None -> "" rather than the literal "None", which nothing would expect.
    - a list or an object -> JSON text, which a script can read back; str()
      gives Python's own quotes, None and True.
    """
    if value is None:
        return ""
    if isinstance(value, bool):
        return str(value).lower()
    if isinstance(value, (dict, list)):
        return json.dumps(value, ensure_ascii=False)
    return str(value)


def _stored_as_note(value: Any) -> Dict[str, str]:
    """What a variable's reply says of a value that was not text."""
    if not isinstance(value, (dict, list)):
        return {}
    return {"note": "The value was a list or an object, so it is stored as JSON text."}


_ADDRESS = re.compile(r"[^\s<>\"'(),;:\[\]]+@[^\s<>\"'(),;:\[\]]+")


def _naming_nobody(fault: Exception, private: Iterable[Any]) -> str:
    """What a fault of the mail plugin says, for the event log, which a key
    without admin can read: no address, and none of the message's own words."""
    text = str(fault)
    for said in private:
        if said:
            text = text.replace(str(said), "(left out)")
    return fault_text(f"{type(fault).__name__}: {_ADDRESS.sub('(an address)', text)}")


def _minutes(number: float) -> str:
    return "1 minute" if number == 1 else f"{number:g} minutes"


@dataclass
class Command:
    """One command to a device: how to send it, and how to tell that it worked.
    IndigoDataProvider.command does the rest."""
    send: Callable[[int], Any]              # given the device's id
    # What shows it: an attribute's name, or a function that reads the device.
    # Then what that should read afterwards (_NO_TARGET when Claude Bridge
    # cannot work it out, with `asked` for the reply's `requested`), and what
    # it is in words ("the brightness").
    attr: Any
    wanted: Any
    what: str
    asked: Any = None
    # `show` turns a value into what the reply carries (an enum into its name),
    # and `say` into the word its sentence uses ("locked"). False leaves the
    # values out of the sentence.
    show: Callable[[Any], Any] = lambda value: value
    say: Any = None
    slack: float = 0
    # How long to wait for the read-back; None is the short wait of on and off.
    timeout: Optional[float] = None
    # Indigo's own timer, and what it does at each end.
    delay: int = 0
    duration: int = 0
    does: Tuple[str, str] = ("", "")
    # The reply's own keys, a sentence for its note, and its message.
    extra: Dict[str, Any] = field(default_factory=dict)
    note: Any = None
    message: Optional[Callable[[Dict[str, Any]], str]] = None


class IndigoDataProvider:
    """Data provider implementation for accessing Indigo entities."""

    # Sane client-side bounds for thermostat setpoints, in Celsius. A device
    # that reads in Fahrenheit gets the same band converted (_check_setpoint).
    # Indigo / the device driver may clamp further, but this rejects absurd
    # values before they ever reach the hardware. Heat range covers a sensible
    # household band; cool allows a slightly higher ceiling.
    SETPOINT_HEAT_MIN_C = 5.0
    SETPOINT_HEAT_MAX_C = 35.0
    SETPOINT_COOL_MIN_C = 5.0
    SETPOINT_COOL_MAX_C = 40.0


    def __init__(self, logger: Optional[logging.Logger] = None):
        """
        Initialize the Indigo data provider.
        
        Args:
            logger: Optional logger instance
        """
        self.logger = logger or logging.getLogger("Plugin")
        self._unanswered: Dict[str, int] = {}     # messages handed over, by plugin
        self._unanswered_lock = threading.Lock()
    
    def _read_one(self, collection, object_id: int, what: str,
                  as_dict: Callable[[Any], Dict[str, Any]]) -> Optional[Dict[str, Any]]:
        """One object as a dictionary, or None when Indigo has no such object.
        Raises ReadFailed when it could not be read: that must never look like
        an object that is not there. A caller whose answer that is logs the
        Error: a command that only wanted the name goes on without it."""
        try:
            if object_id not in collection:
                return None
            return as_dict(collection[object_id])
        except Exception as exc:
            try:
                if object_id not in collection:
                    return None         # deleted while it was being read
            except Exception:
                pass
            self.logger.debug(f"Error getting {what.lower()} {object_id}: {fault_text(exc)}")
            raise ReadFailed(f"{what} {object_id} could not be read from Indigo "
                             f"({type(exc).__name__}), so whether it exists is not known. "
                             f"Try again.") from exc

    def get_all_devices(self) -> List[Dict[str, Any]]:
        """
        Get all devices from Indigo.
        
        Returns:
            List of device dictionaries with minimal fields (common/walk.py
            Rows, which say how many could not be read)
        """
        devices = self.get_all_devices_unfiltered()
        return Rows(slim_rows(devices), devices.unreadable)
    
    def get_device(self, device_id: int) -> Optional[Dict[str, Any]]:
        """
        Get a specific device by ID.
        
        Args:
            device_id: The device ID
            
        Returns:
            Device dictionary, or None when Indigo has no such device. A read
            that fails raises: it is not the same as "not there".
        """
        return self._read_one(indigo.devices, device_id, "Device", device_dict)
    
    def get_all_variables(self) -> List[Dict[str, Any]]:
        """
        Get all variables from Indigo with minimal fields for listing.

        Returns:
            List of variable dictionaries with minimal fields:
            - id: Variable ID
            - name: Variable name
            - folderName: Folder name (only if not in root, i.e., folderId != 0)
        """
        # Build folder lookup map for efficient folder name resolution
        folder_map = {}
        try:
            for folder in indigo.variables.folders:
                folder_map[folder.id] = folder.name
        except Exception as folder_error:
            self.logger.error(f"Error building folder map: {fault_text(folder_error)}")

        def minimal(var):
            row = {"id": var.id, "name": var.name}
            # Add folder name if variable is not in root (folderId != 0)
            if hasattr(var, 'folderId') and var.folderId != 0:
                row["folderName"] = folder_map.get(var.folderId,
                                                   f"Unknown Folder ({var.folderId})")
            return row

        return walk(indigo.variables, minimal, "variable", self.logger)
    
    def get_variable(self, variable_id: int) -> Optional[Dict[str, Any]]:
        """
        Get a specific variable by ID, with a credential's value hidden (see
        variable_dict).

        Args:
            variable_id: The variable ID

        Returns:
            Variable dictionary or None if not found; raises as get_device does
        """
        return self._read_one(indigo.variables, variable_id, "Variable", variable_dict)

    @staticmethod
    def variable_value(variable_id: int) -> Any:
        """A variable's value as it is, a credential's included. Only for a
        caller whose key has been seen to have admin."""
        return indigo.variables[variable_id].value

    def get_all_variables_unfiltered(self) -> List[Dict[str, Any]]:
        """
        Get all variables from Indigo with complete data (unfiltered, for the entity index).

        Returns:
            List of complete variable dictionaries with all fields
        """
        return walk(indigo.variables, lambda var: variable_dict(var, say_so=False), "variable",
                    self.logger)

    def get_all_actions(self) -> List[Dict[str, Any]]:
        """
        Get all action groups from Indigo.
        
        Returns:
            List of action group dictionaries with standard fields
        """
        return walk(indigo.actionGroups, lambda action: redact_entity_data(dict(action)),
                    "action group", self.logger)
    
    def get_action(self, action_id: int) -> Optional[Dict[str, Any]]:
        """
        Get a specific action group by ID.
        
        Args:
            action_id: The action group ID
            
        Returns:
            Action group dictionary or None if not found; raises as get_device does
        """
        return self._read_one(indigo.actionGroups, action_id, "Action group",
                              lambda group: redact_entity_data(dict(group)))
    
    def get_action_group(self, action_group_id: int) -> Optional[Dict[str, Any]]:
        """
        Get a specific action group by ID.
        
        Args:
            action_group_id: The action group ID
            
        Returns:
            Action group dictionary or None if not found
        """
        return self.get_action(action_group_id)
    
    def get_all_devices_unfiltered(self) -> List[Dict[str, Any]]:
        """
        Get all devices from Indigo with complete data (unfiltered, for the entity index).
        
        Returns:
            List of complete device dictionaries
        """
        return walk(indigo.devices, device_dict, "device", self.logger)
    
    def get_all_entities_for_index(self) -> Dict[str, List[Dict[str, Any]]]:
        """
        Get all entities, with complete data, for loading the entity index.

        Returns:
            Dictionary with 'devices', 'variables', 'actions' and 'folders'
        """
        return {
            "devices": self.get_all_devices_unfiltered(),
            "variables": self.get_all_variables_unfiltered(),
            "actions": self.get_all_actions(),
            "folders": self.device_folder_names(),
        }

    @staticmethod
    def device_folder_names() -> Dict[int, str]:
        """{folder id: name}. Search does without the folders if they cannot be
        read: a device is still found by everything else."""
        try:
            return {f.id: str(f.name) for f in indigo.devices.folders}
        except Exception:
            return {}
    
    _NO_TARGET = object()
    # A lamp may store its colour temperature in other units and give back a
    # near figure (6500 K as 6493).
    KELVIN_SLACK = 100

    @staticmethod
    def _name_of(value: Any) -> str:
        """An enum member as its own word: "indigo.kHvacMode.Heat", "Heat" and
        the member itself all give "heat"."""
        return str(value).rsplit(".", 1)[-1].strip().lower()

    @classmethod
    def _values_match(cls, current: Any, wanted: Any, slack: float = 0.05) -> bool:
        """Equal, allowing for float noise (a TRV reads 20.499999 for 20.5).
        A dict matches when each of its values does, and an enum matches its
        own name, since one platform gives the member and another the word."""
        numeric = (int, float)
        if isinstance(wanted, dict):
            return isinstance(current, dict) and all(
                cls._values_match(current.get(k), v,
                                  cls.KELVIN_SLACK if k == "whiteTemperature" else slack)
                for k, v in wanted.items())
        if (isinstance(current, numeric) and isinstance(wanted, numeric)
                and not isinstance(current, bool) and not isinstance(wanted, bool)):
            return abs(float(current) - float(wanted)) <= slack
        if (isinstance(current, str) != isinstance(wanted, str)
                and not {type(current), type(wanted)} & {int, float, bool, type(None)}):
            return cls._name_of(current) == cls._name_of(wanted)
        return current == wanted

    def _arrived(self, current: Any, wanted: Any, previous: Any, slack: float) -> bool:
        """Has the device reached `wanted`? With `slack`, a lamp that rounds
        its level (69 for 70) has, but only once it has moved. A colour is
        several levels at once, and some of them may have nothing to do."""
        if wanted is self._NO_TARGET:
            return current != previous
        if self._values_match(current, wanted):
            return True
        moved = current != previous or isinstance(wanted, dict)
        return bool(slack) and moved and self._values_match(current, wanted, slack)

    @staticmethod
    def _read_from(dev: Any, attr: Any) -> Any:
        """`attr` is an attribute's name, or a function that reads the device."""
        return attr(dev) if callable(attr) else getattr(dev, attr)

    def _reads(self, dev: Any, attr: Any) -> Any:
        """What the device reads now, or None when it does not say (a reading
        that is not a number says nothing, and differs even from itself): that
        must not stop a command, for stopping the water matters more."""
        try:
            now = self._read_from(dev, attr)
        except Exception:                                      # noqa: BLE001
            return None
        return None if isinstance(now, float) and now != now else now

    def _poll_for_change(self, device_id: int, attr: Any, previous: Any,
                         timeout: float = 0.5, interval: float = 0.05,
                         target: Any = _NO_TARGET, slack: float = 0) -> Any:
        """
        Briefly poll a device attribute for a change after issuing a command,
        instead of an unconditional full-second sleep on the synchronous IWS
        request thread. Returns as soon as the attribute differs from
        ``previous`` (or after ``timeout`` seconds), so a settled command
        returns quickly and the worker thread is not held for a fixed second.

        With ``target``, it waits for that value instead: a device that moves
        through an intermediate value has not finished just because it moved.
        """
        deadline = time.monotonic() + timeout
        current = previous
        while time.monotonic() < deadline:
            time.sleep(interval)
            try:
                current = self._read_from(indigo.devices[device_id], attr)
            except Exception:
                break
            if self._arrived(current, target, previous, slack):
                break
        return current

    @staticmethod
    def _brightness_of(dev: Any) -> Optional[float]:
        """A dimmer's level, or None for a device that has none."""
        level = getattr(dev, "brightness", None)
        return level if isinstance(level, (int, float)) and not isinstance(level, bool) else None

    def turn_on_device(self, device_id: int, delay: int = 0,
                       duration: int = 0) -> Dict[str, Any]:
        """
        Turn on a device, optionally after `delay` seconds and/or turning it
        back off after `duration` seconds (Indigo-native timed action).

        Args:
            device_id: The device ID to turn on
            delay:     Seconds to wait before turning on (0 = immediately)
            duration:  Seconds to stay on before auto-off (0 = no timer)

        Returns:
            Dictionary with operation results
        """
        return self._switch_device(device_id, True, delay, duration)

    def turn_off_device(self, device_id: int, delay: int = 0,
                        duration: int = 0) -> Dict[str, Any]:
        """
        Turn off a device, optionally after `delay` seconds and/or turning it
        back on after `duration` seconds (Indigo-native timed action).

        Args:
            device_id: The device ID to turn off
            delay:     Seconds to wait before turning off (0 = immediately)
            duration:  Seconds to stay off before auto-on (0 = no timer)

        Returns:
            Dictionary with operation results
        """
        return self._switch_device(device_id, False, delay, duration)

    def find_device(self, device_id: Any) -> Any:
        """The device a command names, or a CallerError that says what to do."""
        did = names.must_be_id(device_id, "device_id")
        if did not in indigo.devices:
            raise CallerError(no_such("device", did))
        return indigo.devices[did]

    def command(self, device_id: Any, doing: str, plan: Callable[[Any], Command],
                kind: Optional[Tuple[str, str]] = None,
                needs: Optional[Tuple[str, str]] = None, switching: bool = False,
                locking: bool = False,
                failed: Optional[Callable[[Exception], Dict[str, Any]]] = None
                ) -> Dict[str, Any]:
        """The one way a command goes to a device: look it up, check it, send
        the command, read back what was asked for, and say what was seen.

        `plan(dev)` checks the arguments and returns the Command, raising
        CallerError for one that cannot be used. `kind` is Indigo's class for
        the device and its name in words, `needs` a supports* flag and what it
        stands for, `switching` asks whether the device takes on and off and
        `locking` whether it can be a lock, and `doing` names the command in
        the log. `failed` answers an exception where the caller has its own way
        to."""
        try:
            dev = self.find_device(device_id)
            did = names.whole_id(device_id)
            if kind and not isinstance(dev, getattr(indigo, kind[0])):
                raise CallerError(f"'{dev.name}' is not {kind[1]}, so nothing was sent. "
                                  f"{FIND_IT}")
            why = needs and device_capabilities.refusal(dev, *needs)
            if why:
                raise CallerError(why, unsupported_capability=needs[0])
            try:
                order = plan(dev)
            except ValueError as bad:          # planning only judges arguments
                raise bad if isinstance(bad, CallerError) else CallerError(str(bad))
            refused = command_check.refused(dev, switching=switching, locking=locking)
            if refused:
                raise CallerError(refused["error"])

            previous = self._reads(dev, order.attr)
            order.send(did)
            steps = timed_commands.RECORD.add("device", did, *order.does, order.delay,
                                              order.duration)
            reply = (self._waiting_reply(order, previous, steps) if order.delay > 0
                     else self._confirmed_reply(did, order, previous, steps))
            reply.update(device_name=dev.name, device_id=did, **order.extra)
            timed_commands.add_note(reply, order.note(reply) if callable(order.note)
                                    else order.note)
            # Last, and here, so that no command can miss it.
            timed_commands.add_note(
                reply, timed_commands.pending_note("device", did, besides=steps))
            if order.message:
                reply["message"] = order.message(reply)
        except CallerError as bad:
            self.logger.info(f"Not sent ({doing}, device {device_id}): {bad}")
            return {"error": str(bad), "success": False, **bad.extra}
        except Exception as e:
            if failed:
                return failed(e)
            return failure_reply(e, self.logger, f"{doing} (device {device_id})")
        self._log_command(dev, doing, order, previous, reply, steps)
        return reply

    def _log_command(self, dev: Any, doing: str, order: Command, previous: Any,
                     reply: Dict[str, Any], steps: Any) -> None:
        """The one line in the log for a command that was sent."""
        line = f"'{dev.name}', {doing}"
        if order.say is not False:
            line += f": {self._say(order, previous)} -> {self._say(order, reply['current'])}"
        if steps:
            line += f" (Indigo will {timed_commands.steps_text(steps)})"
        self.logger.info(line + ("" if reply["confirmed"] else "; not yet confirmed"))

    @staticmethod
    def _short(does: str) -> str:
        """"turn it off" as "off", and "unlock it" as "unlock"."""
        return does.removeprefix("turn it ").removesuffix(" it")

    def _waiting_reply(self, order: Command, previous: Any, steps: Any) -> Dict[str, Any]:
        """The reply for a delayed command: nothing changes until the delay is
        over, so there is nothing to read back yet."""
        does, undoes = order.does
        title = does.replace(" it ", "-").removesuffix(" it").capitalize()
        after = f", auto-{self._short(undoes)} after {order.duration}s" if order.duration else ""
        return {
            "success": True,
            "scheduled": True,
            "delay_seconds": order.delay,
            "duration_seconds": order.duration,
            "previous": order.show(previous),
            "requested": order.show(order.wanted),
            "current": order.show(previous),
            "confirmed": False,
            "note": (f"{title} scheduled in {order.delay}s{after}: Indigo will "
                     f"{timed_commands.steps_text(steps)}."),
        }

    def _switch_device(self, device_id: int, on: bool, delay: Any,
                       duration: Any) -> Dict[str, Any]:
        """On and off, one method for both: they differed only in the word."""
        def plan(dev):
            wait, stay = whole_seconds(delay, "delay"), whole_seconds(duration, "duration")
            does, undoes, what, say = self._on_off_words(dev, on)
            extra = self._level_before(dev)
            if stay and not wait:
                extra["duration_seconds"] = stay
            send = indigo.device.turnOn if on else indigo.device.turnOff
            return Command(lambda did: send(did, delay=wait, duration=stay),
                           "onState", on, what, say=say, delay=wait, duration=stay,
                           does=(does, undoes), extra=extra, note=self._sensor_note(dev))
        return self.command(device_id, f"turning {'on' if on else 'off'}", plan, switching=True)

    def _on_off_words(self, dev: Any, on: bool) -> Tuple[str, str, str, Any]:
        """What on or off does to this device, what ends it, what shows it, and
        how to say that. For a lock Indigo's "on" is locked."""
        if device_roles.is_lock(dev):
            words, what, say = ("lock it", "unlock it"), "the lock", self._lock_word
        else:
            words, what, say = (("turn it on", "turn it off"), "its on/off state",
                                self.on_off_word)
        return (*(words if on else words[::-1]), what, say)

    def _level_before(self, dev: Any) -> Dict[str, Any]:
        """"On" goes to a dimmer's own default level, so the reply is the only
        place the level it was at is still known."""
        level = self._brightness_of(dev)
        return {} if level is None else {"previous_brightness": level}

    @staticmethod
    def _sensor_note(dev: Any) -> Optional[str]:
        if "SensorDevice" not in {c.__name__ for c in type(dev).__mro__}:
            return None
        return ("This is a sensor, so only the state Indigo shows for it is changed: nothing "
                "is switched or silenced, and its next report sets the state again.")

    def toggle_device(self, device_id: Any, **options: Any) -> Dict[str, Any]:
        """Turn a device to the opposite of what it is. Indigo decides which."""
        def plan(dev):
            for name in ("Dimmer", "Relay", "SpeedControl", "Sensor"):
                if isinstance(dev, getattr(indigo, f"{name}Device")):
                    kind = name.lower()
                    break
            else:
                raise CallerError(f"Device '{dev.name}' is not toggleable "
                                  f"({type(dev).__name__}), so nothing was sent.")
            # indigo.sensor has no toggle; indigo.device has one for any device.
            space = indigo.device if kind == "sensor" else getattr(indigo, kind)
            before = self._reads(dev, "onState")
            known = isinstance(before, bool)
            _does, _undoes, what, say = self._on_off_words(dev, True)

            def message(reply):
                if not known:
                    return f"Toggle sent to {kind} '{dev.name}'"
                return (f"Toggled {kind} '{dev.name}': "
                        + (f"now {say(reply['current'])}" if reply["confirmed"]
                           else "no change reported yet"))

            return Command(space.toggle, "onState",
                           not before if known else self._NO_TARGET, what, say=say,
                           asked="the opposite", note=self._sensor_note(dev), message=message,
                           extra={**self._level_before(dev), "kind": kind})
        return self.command(device_id, "toggling", plan, switching=True, **options)

    def set_device_brightness(self, device_id: int, brightness: float) -> Dict[str, Any]:
        """
        Set brightness level for a dimmer device.
        
        Args:
            device_id: The device ID
            brightness: Brightness level (0-1 or 0-100)
            
        Returns:
            Dictionary with operation results
        """
        def plan(dev):
            if not hasattr(dev, "brightness"):
                raise CallerError(f"Device {dev.id} ('{dev.name}') does not support brightness "
                                  f"control, so nothing was sent.")
            try:
                asked = float(brightness)
            except (TypeError, ValueError):
                raise CallerError(f"Invalid brightness value: {brightness!r}. "
                                  f"Must be a number, 0-1 or 0-100") from None
            # A strict fraction in [0, 1) is treated as 0-1 and scaled to 0-100;
            # everything from 1 upwards is treated as a 0-100 percent. This avoids
            # the boundary collision where brightness=1 was scaled to 100% (a
            # request for 1% drove the device to full brightness).
            if isinstance(brightness, bool) or not 0 <= asked <= 100:
                raise CallerError(f"Invalid brightness value: {brightness}. "
                                  f"Must be 0-1 or 0-100")
            level = int(round(asked * 100 if asked < 1 else asked))
            return Command(lambda did: indigo.dimmer.setBrightness(did, value=level),
                           "brightness", level, "the brightness", slack=self.LEVEL_SLACK)
        return self.command(device_id, "setting the brightness", plan)

    def step_brightness(self, device_id: Any, amount: Any, up: bool,
                        **options: Any) -> Dict[str, Any]:
        """Brighten or dim by so many percentage points. Indigo stops at 0 and 100."""
        verb, other = ("Brightened", "dim") if up else ("Dimmed", "brighten")

        def plan(dev):
            points = whole_number(amount, "amount")
            if points <= 0:
                raise CallerError(f"amount must be a positive number of percentage points, "
                                  f"got {points}; use {other} to go the other way")
            send = indigo.dimmer.brighten if up else indigo.dimmer.dim
            before = self._brightness_of(dev)
            wanted = (self._NO_TARGET if before is None else
                      min(100, max(0, before + (points if up else -points))))

            def message(reply):
                levels = "" if before is None else f": {before} -> {reply['current']}"
                return f"{verb} '{dev.name}' by {points}%{levels}{self.said(reply)}"

            return Command(lambda did: send(did, by=points), self._brightness_of, wanted,
                           "the brightness", slack=self.LEVEL_SLACK, extra={"amount": points},
                           asked=f"{points} points {'brighter' if up else 'dimmer'}",
                           message=message)
        return self.command(device_id, "brightening" if up else "dimming", plan,
                            kind=("DimmerDevice", "a dimmer"), **options)

    @staticmethod
    def said(reply: Dict[str, Any]) -> str:
        """The tail of a message: nothing once the device has read back."""
        return "" if reply["confirmed"] else " (not yet confirmed)"

    def update_variable(self, variable_id: int, value: Any) -> Dict[str, Any]:
        """
        Update a variable's value.
        
        Args:
            variable_id: The variable ID
            value: The new value
            
        Returns:
            Dictionary with operation results
        """
        try:
            if variable_id not in indigo.variables:
                return {"error": no_such("variable", variable_id), "success": False}
            
            variable = indigo.variables[variable_id]
            
            # Check if variable is read-only
            if hasattr(variable, 'readOnly') and variable.readOnly:
                return {"error": f"Variable {variable_id} is read-only"}
            
            previous_value = variable.value
            
            # Update variable value — Indigo variables are strings. Normalise a
            # bool to Indigo's lowercase convention ("true"/"false"), not Python's
            # capitalised str(True) == "True", so conditions/triggers comparing the
            # value behave consistently. A JSON null becomes an empty string, not
            # the literal "None" (which no condition would ever expect).
            new_value = _to_variable_string(value)
            indigo.variable.updateValue(variable_id, value=new_value)

            # Re-index from the server (consistent with the device methods) rather
            # than refreshing a stale local object. A concurrent delete surfaces a
            # clear message rather than a generic error.
            try:
                current_value = indigo.variables[variable_id].value
            except KeyError:
                return {"error": f"Variable {variable_id} was removed during update"}

            shown = {"previous": shown_variable_value(variable.name, previous_value),
                     "current": shown_variable_value(variable.name, current_value)}
            if shown != {"previous": previous_value, "current": current_value}:
                shown["masked"] = True
            return {**shown, **_stored_as_note(value)}
            
        except Exception as e:
            return failure_reply(e, self.logger, f"updating variable {variable_id}")
    
    def execute_action_group(self, action_group_id: int) -> Dict[str, Any]:
        """
        Execute an action group, now: Indigo's actionGroup.execute takes no delay.
        
        Args:
            action_group_id: The action group ID
            
        Returns:
            Dictionary with operation results
        """
        try:
            if action_group_id not in indigo.actionGroups:
                return {"error": no_such("action group", action_group_id), "success": False}
            indigo.actionGroup.execute(action_group_id)
            return {"success": True}

        except Exception as e:
            return failure_reply(e, self.logger, f"executing action group {action_group_id}")

    def get_event_log_list(
        self,
        line_count: Optional[int] = None,
        show_timestamp: bool = True
    ) -> List[str]:
        """
        Get recent event log entries from Indigo server.

        Args:
            line_count: Number of log entries to return (default: all recent entries)
            show_timestamp: Include timestamps in log entries (default: True)

        Returns:
            List of log entry strings
        """
        try:
            # Build parameters for getEventLogList
            params = {
                "returnAsList": True,  # Always return as list for structured data
                "showTimeStamp": show_timestamp
            }

            if line_count is not None:
                # Coerce + clamp to a sane range. A client (especially an AI)
                # may emit a stringified or out-of-range value; never forward it
                # to Indigo verbatim.
                try:
                    coerced = int(line_count)
                    params["lineCount"] = max(1, min(2000, coerced))
                except (ValueError, TypeError):
                    self.logger.warning(
                        f"Ignoring invalid line_count {line_count!r}; returning recent entries"
                    )

            # Get log entries from Indigo server
            log_entries = indigo.server.getEventLogList(**params)

            return log_entries if log_entries else []

        except Exception as e:
            # Raised, not swallowed: an empty list here was reported as a
            # successful read with no entries, which an assistant checking
            # for errors after a change reads as "none" (finding 132). Logged
            # at debug only: the caller reports the failure, and logging it
            # here too put two error lines in the event log for one fault
            # (audit D11).
            self.logger.debug(f"Error getting event log list: {fault_text(e)}")
            raise

    def create_variable(
        self,
        name: str,
        value: str = "",
        folder_id: int = 0
    ) -> Dict[str, Any]:
        """
        Create a new variable.

        Args:
            name: The variable name (required)
            value: Initial value (default: empty string)
            folder_id: Folder ID for organization (default: 0 = root)

        Returns:
            Dictionary with variable information or error
        """
        try:
            # Validate name
            if not name or not isinstance(name, str):
                return {"error": "Variable name is required and must be a string"}
            if any(c.isspace() for c in name):
                return {"success": False,
                        "error": (f"A variable's name in Indigo cannot hold a space, so nothing "
                                  f"was created. Use {'_'.join(name.split()) or 'a name'!r}.")}

            # Validate folder_id. bool first — it subclasses int, and folder 0 is
            # a real destination (root), so False would be silently accepted.
            if isinstance(folder_id, bool) or not isinstance(folder_id, int):
                return {"error": "folder_id must be an integer"}

            # Same normalisation as update_variable: Indigo variables are strings,
            # a bool becomes Indigo's lowercase "true"/"false" (str(True) would
            # give "True", which no trigger or condition compares against), and a
            # JSON null becomes "" rather than the literal "None". The update path
            # was fixed in v2.10.1 and the create path was missed.
            value_str = _to_variable_string(value)

            # Create the variable using Indigo API
            # indigo.variable.create(name, value=None, folder=0)
            new_variable = indigo.variable.create(name, value=value_str, folder=folder_id)

            # Return the created variable information
            return {
                "variable_id": new_variable.id,
                "name": new_variable.name,
                "value": shown_variable_value(new_variable.name, new_variable.value),
                "folder_id": new_variable.folderId,
                "read_only": new_variable.readOnly if hasattr(new_variable, 'readOnly') else False,
                **_stored_as_note(value),
            }

        except Exception as e:
            return failure_reply(e, self.logger, f"creating variable '{name}'")

    def get_variable_folders(self) -> List[Dict[str, Any]]:
        """
        Get all variable folders.

        Returns:
            List of folder dictionaries with standard fields. A read that
            fails raises: an empty list would say there are no folders.
        """
        return [{"id": folder.id,
                 "name": folder.name,
                 "description": folder.description if hasattr(folder, 'description') else ""}
                for folder in indigo.variables.folders]

    def get_device_folders(self) -> List[Dict[str, Any]]:
        """Every device folder as {id, name}. A read that fails raises."""
        return [{"id": folder.id, "name": folder.name} for folder in indigo.devices.folders]

    # ── Thermostat setpoints ──────────────────────────────────────────────
    #
    # Indigo stores setpoints in whichever unit the thermostat reports, so a
    # Fahrenheit device reads 68 where a Celsius one reads 20. The old guards
    # assumed Celsius: a Fahrenheit 70 was refused, and a delta from 68 was
    # CLAMPED to 35 without a word. The band is now chosen from the device's
    # own word for the unit, else guessed from its readings, and a value outside
    # it is refused, never clamped.

    _SETPOINT_KINDS = {
        "heat": ("heatSetpoint", "setHeatSetpoint", "increaseHeatSetpoint",
                 "decreaseHeatSetpoint", "SETPOINT_HEAT_MIN_C", "SETPOINT_HEAT_MAX_C"),
        "cool": ("coolSetpoint", "setCoolSetpoint", "increaseCoolSetpoint",
                 "decreaseCoolSetpoint", "SETPOINT_COOL_MIN_C", "SETPOINT_COOL_MAX_C"),
    }

    # How long a setpoint, lock or speed reply waits for the device to report
    # the new value. Short, because it holds the web server's request thread.
    CONFIRM_TIMEOUT_S = 1.0
    # On/off waits half that, as it did before 3.12.5 (audit D5): it is the
    # commonest command and a device that never reports back would otherwise
    # hold the web server's one thread a full second per call.
    ONOFF_CONFIRM_TIMEOUT_S = 0.5

    # A lamp that keeps its level on another scale may give back 69 for 70.
    LEVEL_SLACK = 1.0

    @staticmethod
    def _say(order: Command, value: Any) -> str:
        return order.say(value) if order.say else repr(order.show(value))

    def _confirmed_reply(self, device_id: int, order: Command, previous: Any,
                         steps: Any) -> Dict[str, Any]:
        """Wait briefly for the device to read what was asked for, then report
        honestly.

        `confirmed` is True only when the device reads back the value asked
        for. A device that has not caught up yet is not a failure (a TRV or a
        lock can take seconds), but the reply must not present the old value as
        the result, so it says the change was not seen. Nor does a device that
        read that way beforehand prove the command arrived, and the reply says
        that too.
        """
        current = self._poll_for_change(device_id, order.attr, previous, target=order.wanted,
                                        slack=order.slack,
                                        timeout=(self.ONOFF_CONFIRM_TIMEOUT_S
                                                 if order.timeout is None else order.timeout))
        known = order.wanted is not self._NO_TARGET
        reply = {"success": True, "previous": order.show(previous),
                 "requested": order.show(order.wanted) if known else order.asked,
                 "current": order.show(current),
                 "confirmed": self._arrived(current, order.wanted, previous, order.slack),
                 "changed": not self._values_match(current, previous)}
        note = self._seen(order, previous, current, reply["confirmed"], reply["changed"], known)
        if note:
            reply["note"] = note
        if steps:
            timed_commands.add_note(
                reply, f"Auto-{self._short(order.does[1])} scheduled after {order.duration}s: "
                       f"Indigo will {timed_commands.steps_text(steps)}.")
        return reply

    def _seen(self, order: Command, previous: Any, current: Any, confirmed: bool,
              changed: bool, known: bool) -> Optional[str]:
        """What a reply says of a command that was not plainly seen to work."""
        what = order.what
        if confirmed and changed:
            return None
        if confirmed:
            read = "as asked" if order.say is False else self._say(order, previous)
            return (f"Command sent. {what[0].upper()}{what[1:]} already read {read} beforehand, "
                    f"so this does not prove the command arrived.")
        if all(v is None for v in (current.values() if isinstance(current, dict)
                                   else [current])):
            return (f"Command sent. Claude Bridge cannot read {what} back, so it was not seen to "
                    f"change, and nothing here says whether the device acted on it.")
        moved = "has moved but is not there yet" if changed else "was not seen to change"
        if order.say is False:
            reads = "does not read as asked"
        else:
            reads = f"{'reads' if changed else 'still reads'} {self._say(order, current)}"
            if known:
                reads += f" rather than {self._say(order, order.wanted)}"
        return (f"Command sent, but not yet confirmed: {what} {moved}: it {reads}. The device "
                f"may take a few seconds to report the change.")

    @staticmethod
    def on_off_word(value: Any) -> str:
        return {True: "on", False: "off"}.get(value, "unknown")

    @staticmethod
    def _lock_word(value: Any) -> str:
        return {True: "locked", False: "unlocked"}.get(value, "unknown")

    # A temperature as Indigo shows it: "66.5 F", "72.0 \u00b0F", "20.5 degrees C".
    _SHOWN_UNIT = re.compile(
        r".*\d\s*(?:\u00b0|deg(?:ree)?s?\.?)?\s*([CF])(?:elsius|ahrenheit)?", re.I)
    _THERMOSTAT_READING = re.compile(r"(?:setpoint(?:Heat|Cool)|temperatureInput\d+)\.ui")

    @classmethod
    def _shown_unit(cls, dev: Any) -> Optional[str]:
        """"C" or "F" as the thermostat's own states show it, or None when they
        show neither, or both. Indigo has no setting that says which unit its
        thermostats use, so this is the only sure sign."""
        try:
            states = device_roles.states_of(dev)
        except Exception:                                      # noqa: BLE001
            return None
        shown = [cls._SHOWN_UNIT.fullmatch(str(text).strip())
                 for key, text in states.items() if cls._THERMOSTAT_READING.fullmatch(key)]
        units = {match[1].upper() for match in shown if match}
        return units.pop() if len(units) == 1 else None

    @staticmethod
    def _guessed_unit(dev: Any) -> str:
        """The unit going by the readings alone, setpoints before room sensors
        (a floor or a tank is hotter than any setpoint). Exactly 0 is a
        thermostat that has not reported yet, and 32 to 40 is a warm room in
        one unit and a cold garage in the other, so neither says anything."""
        def numbers(values):
            return [v for v in values if isinstance(v, (int, float))
                    and not isinstance(v, bool) and v != 0]
        try:
            rooms = list(getattr(dev, "temperatures", None) or [])
        except TypeError:
            rooms = []
        for readings in (numbers([getattr(dev, "heatSetpoint", None),
                                  getattr(dev, "coolSetpoint", None)]), numbers(rooms)):
            if any(r > 40.0 for r in readings):
                return "F"
            if any(r < 32.0 for r in readings):
                return "C"
        return "unknown"

    def _check_setpoint(self, dev: Any, kind: str, value: float, start: Any = None) -> str:
        """The unit `value` is in, or a CallerError when no thermostat would be
        set to it. The device's own word for the unit settles it. A guess may
        be wrong, so then a value that is ordinary in either unit is let
        through, but a setpoint moved from `start` stays in start's own band."""
        low, high = (getattr(self, name) for name in self._SETPOINT_KINDS[kind][4:])
        bands = {"C": (low, high),
                 "F": (round(low * 9 / 5 + 32, 1), round(high * 9 / 5 + 32, 1))}
        words = {"C": "degrees C", "F": "degrees F"}

        def fits(number):
            return [u for u, (lo, hi) in bands.items() if lo <= number <= hi]

        unit = self._shown_unit(dev)
        allowed = [unit]
        if not unit:
            unit = self._guessed_unit(dev)
            allowed = ((start is not None and fits(start))
                       or sorted(bands, key=lambda u: u != unit))       # the likelier first
        found = [u for u in allowed if u in fits(value)]
        if found:
            return unit if unit in found else "unknown"
        text = " or ".join(f"{bands[u][0]:g}-{bands[u][1]:g} {words[u]}" for u in allowed)
        raise CallerError(text)

    def _setpoint(self, device_id: Any, kind: str, value: Any, step: bool = False
                  ) -> Dict[str, Any]:
        """Set a setpoint to `value`, or move it by `value` (signed) with
        Indigo's own increase and decrease commands. One that would end outside
        the band is refused, never clamped."""
        attr, setter, up, down = self._SETPOINT_KINDS[kind][:4]
        title = f"{kind} setpoint"

        def plan(dev):
            number = self._number(value, "delta" if step else title)
            before = self._reads(dev, attr)
            if not step:
                target, said = number, f"{kind.capitalize()} setpoint {number:g} is"
                send, args = setter, {"value": number}
            else:
                if number == 0:
                    raise CallerError("delta must be a number other than 0")
                if isinstance(before, bool) or not isinstance(before, (int, float)):
                    raise CallerError(f"Device '{dev.name}' has no {title}, so nothing was sent.")
                target = round(float(before) + number, 1)
                said = (f"Moving the {title} by {number:+g} would take it from {before:g} to "
                        f"{target:g},")
                send, args = (up if number > 0 else down), {"delta": abs(number)}
            try:
                unit = self._check_setpoint(dev, kind, target, before if step else None)
            except CallerError as band:
                raise CallerError(f"{said} outside {band}; nothing was changed") from None
            extra = {"delta": number, "unit": unit} if step else {"unit": unit}
            return Command(lambda did: getattr(indigo.thermostat, send)(did, **args), attr,
                           target, f"the {title}", timeout=self.CONFIRM_TIMEOUT_S, extra=extra)
        return self.command(device_id, f"{'moving' if step else 'setting'} the {title}", plan,
                            needs=(f"supports{kind.capitalize()}Setpoint", f"a {title}"))

    @staticmethod
    def _number(value: Any, name: str, low: Optional[float] = None,
                high: Optional[float] = None) -> float:
        """`value` as a number, or a CallerError naming the argument."""
        try:
            number = math.nan if isinstance(value, bool) else float(value)
        except (TypeError, ValueError, OverflowError):
            number = math.nan
        if not math.isfinite(number):
            raise CallerError(f"{name} must be a number, got {value!r}")
        if low is not None and not low <= number <= high:
            raise CallerError(f"{name} must be {low:g}-{high:g}, got {value!r}")
        return number

    def set_heat_setpoint(self, device_id: int, setpoint: float) -> Dict[str, Any]:
        """Set heat setpoint on a thermostat device, in the device's own unit."""
        return self._setpoint(device_id, "heat", setpoint)

    def set_cool_setpoint(self, device_id: int, setpoint: float) -> Dict[str, Any]:
        """Set cool setpoint on a thermostat device, in the device's own unit."""
        return self._setpoint(device_id, "cool", setpoint)

    def _move_setpoint(self, device_id: int, kind: str, delta: Any, sign: int
                       ) -> Dict[str, Any]:
        if isinstance(delta, (int, float)) and not isinstance(delta, bool):
            delta = sign * abs(delta)
        return self._setpoint(device_id, kind, delta, step=True)

    def increase_cool_setpoint(self, device_id: int, delta: float = 0.5) -> Dict[str, Any]:
        """Raise the cool setpoint by delta degrees."""
        return self._move_setpoint(device_id, "cool", delta, 1)

    def decrease_cool_setpoint(self, device_id: int, delta: float = 0.5) -> Dict[str, Any]:
        """Lower the cool setpoint by delta degrees."""
        return self._move_setpoint(device_id, "cool", delta, -1)

    def increase_heat_setpoint(self, device_id: int, delta: float = 0.5) -> Dict[str, Any]:
        """Raise the heat setpoint by delta degrees."""
        return self._move_setpoint(device_id, "heat", delta, 1)

    def decrease_heat_setpoint(self, device_id: int, delta: float = 0.5) -> Dict[str, Any]:
        """Lower the heat setpoint by delta degrees."""
        return self._move_setpoint(device_id, "heat", delta, -1)

    HVAC_MODES = ("Off", "Heat", "Cool", "HeatCool", "ProgramHeat", "ProgramCool",
                  "ProgramHeatCool")
    FAN_MODES = ("Auto", "AlwaysOn")

    @staticmethod
    def _mode_name(enum: Any, names: Any, value: Any) -> Any:
        """A thermostat mode as its name, for a JSON reply: Indigo gives an
        enum member, another server may give its number or its text."""
        if value is None:
            return None
        for name in names:
            member = getattr(enum, name, None)
            if member is not None and not isinstance(value, bool) and value == member:
                return name
        return str(value).rsplit(".", 1)[-1].strip()

    @classmethod
    def hvac_mode_name(cls, value: Any) -> Any:
        return cls._mode_name(indigo.kHvacMode, cls.HVAC_MODES, value)

    @classmethod
    def fan_mode_name(cls, value: Any) -> Any:
        return cls._mode_name(indigo.kFanMode, cls.FAN_MODES, value)

    # What a caller may write, and Indigo's own name for it. Indigo has no
    # kHvacMode.ProgramAuto (live 2025.2), so "programauto" stays as the older
    # spelling of ProgramHeatCool.
    HVAC_WORDS = {
        "off": "Off", "heat": "Heat", "cool": "Cool", "auto": "HeatCool",
        "heatcool": "HeatCool", "programheat": "ProgramHeat", "programcool": "ProgramCool",
        "programheatcool": "ProgramHeatCool", "programauto": "ProgramHeatCool",
    }
    FAN_WORDS = {"auto": "Auto", "alwayson": "AlwaysOn", "always_on": "AlwaysOn"}

    def set_hvac_mode(self, device_id: int, mode: str) -> Dict[str, Any]:
        """Set HVAC mode on a thermostat device."""
        name = self.HVAC_WORDS.get(str(mode or "").lower().replace(" ", ""))
        if name is None:
            return {"error": f"Unknown HVAC mode '{mode}'. Valid: {list(self.HVAC_WORDS)}",
                    "success": False}

        def plan(dev):
            wanted = getattr(indigo.kHvacMode, name)
            return Command(lambda did: indigo.thermostat.setHvacMode(did, value=wanted),
                           "hvacMode", wanted, "the HVAC mode", extra={"mode": mode},
                           show=self.hvac_mode_name)
        return self.command(device_id, "setting the HVAC mode", plan,
                            needs=("supportsHvacOperationMode", "an HVAC mode"))

    def set_fan_mode(self, device_id: Any, mode: str, **options: Any) -> Dict[str, Any]:
        """Set the fan mode on a thermostat: auto or alwaysOn."""
        def plan(dev):
            name = self.FAN_WORDS.get(str(mode or "").strip().lower())
            if name is None:
                raise CallerError(f"Unknown fan mode '{mode}'. Use 'auto' or 'alwaysOn'.")
            wanted = getattr(indigo.kFanMode, name)
            return Command(
                lambda did: indigo.thermostat.setFanMode(did, value=wanted), "fanMode", wanted,
                "the fan mode", extra={"mode": mode},
                show=self.fan_mode_name,
                message=lambda r: f"Set fan mode on '{dev.name}' to {mode}{self.said(r)}")
        return self.command(device_id, "setting the fan mode", plan,
                            kind=("ThermostatDevice", "a thermostat"),
                            needs=("supportsHvacFanMode", "a fan mode"), **options)

    def lock_device(self, device_id: int) -> Dict[str, Any]:
        """Lock a lock device. For a lock, onState True means locked."""
        return self._lock(device_id, True)

    def unlock_device(self, device_id: int) -> Dict[str, Any]:
        """Unlock a lock device. Indigo's unlock takes no PIN, only a delay and
        a duration, so there is no code to pass."""
        return self._lock(device_id, False)

    def _lock(self, device_id: int, locked: bool) -> Dict[str, Any]:
        def plan(dev):
            send = indigo.device.lock if locked else indigo.device.unlock
            return Command(send, "onState", locked, "the lock",
                           say=self._lock_word, timeout=self.CONFIRM_TIMEOUT_S)
        return self.command(device_id, "locking" if locked else "unlocking", plan, locking=True)

    # Indigo's colour levels run 0-100 like brightness, whiteTemperature is in
    # Kelvin (official docs, dimmer setColorLevels). Callers speak RGB 0-255.
    WHITE_TEMPERATURE_MIN_K = 1200
    WHITE_TEMPERATURE_MAX_K = 15000
    _RGB = ("redLevel", "greenLevel", "blueLevel")

    def _kelvin_range(self, dev: Any) -> Tuple[float, float]:
        """The lamp's own range of white temperatures, which Indigo keeps in
        its plugin's settings for it, or the range Indigo takes at all."""
        ends = []
        for key, default in (("WhiteTemperatureMin", self.WHITE_TEMPERATURE_MIN_K),
                             ("WhiteTemperatureMax", self.WHITE_TEMPERATURE_MAX_K)):
            try:
                ends.append(self._number(device_props(dev).get(key), key,
                                         self.WHITE_TEMPERATURE_MIN_K,
                                         self.WHITE_TEMPERATURE_MAX_K))
            except Exception:                                  # noqa: BLE001
                ends.append(default)
        return (ends[0], ends[1]) if ends[0] < ends[1] else (
            self.WHITE_TEMPERATURE_MIN_K, self.WHITE_TEMPERATURE_MAX_K)

    def set_color(self, device_id: int, red: Any = None, green: Any = None, blue: Any = None,
                  white: Any = None, white_temperature: Any = None) -> Dict[str, Any]:
        """Set a lamp's colour, its white level, its white temperature, or any
        of them together. red/green/blue are 0-255 and are scaled to Indigo's
        0-100 levels, white is already 0-100, white_temperature is in Kelvin.
        """
        rgb = [red, green, blue]

        def plan(dev):
            wanted: Dict[str, Any] = {}
            given = [value is not None for value in rgb]
            if any(given) and not all(given):
                raise CallerError("A colour needs all three of red, green and blue (0-255), so "
                                  "nothing was sent.")
            for asked, flag, label in (
                    (red, "supportsRGB", "RGB colour"), (white, "supportsWhite", "a white level"),
                    (white_temperature, "supportsWhiteTemperature", "white temperature")):
                why = asked is not None and device_capabilities.refusal(dev, flag, label)
                if why:
                    raise CallerError(why, unsupported_capability=flag)
            if red is not None:
                for name, value, key in zip(("red", "green", "blue"), rgb, self._RGB):
                    wanted[key] = round(self._number(value, name, 0, 255) / 255 * 100, 2)
            if white is not None:
                wanted["whiteLevel"] = round(self._number(white, "white", 0, 100), 2)
            if white_temperature is not None:
                wanted["whiteTemperature"] = int(round(self._number(
                    white_temperature, "white_temperature", *self._kelvin_range(dev))))
            if not wanted:
                raise CallerError("Give a colour (red, green and blue), white or "
                                  "white_temperature. Nothing was sent.")
            extra: Dict[str, Any] = {"levels_sent": wanted}
            if red is not None:
                extra["requested_rgb"] = rgb
            return Command(
                lambda did: indigo.dimmer.setColorLevels(did, **wanted),
                lambda device: {key: getattr(device, key, None) for key in wanted}, wanted,
                "the colour" if red is not None else "the white light", say=False,
                slack=self.LEVEL_SLACK, extra=extra,
                note=lambda reply: self._other_light(reply["device_id"], wanted))
        return self.command(device_id, "setting the colour", plan)

    def _other_light(self, device_id: int, sent: Dict[str, Any]) -> Optional[str]:
        """What a lamp still shows beside the levels just sent. Setting only
        the white leaves the colours lit, and a temperature alone lights
        nothing on a lamp whose white is at 0."""
        try:
            dev = indigo.devices[device_id]
        except Exception:                  # noqa: BLE001 (it was sent; this is only a remark)
            return None
        said = []
        colours = [self._reads(dev, key) for key in self._RGB]
        if "redLevel" not in sent and any(isinstance(v, (int, float)) and v > 0 for v in colours):
            said.append("Its red, green and blue are still lit and mix with the white: send them "
                        "as 0 as well for plain white.")
        if ("whiteTemperature" in sent and "whiteLevel" not in sent
                and self._reads(dev, "whiteLevel") == 0):
            said.append("Its white level reads 0, so the temperature shows nothing yet: send "
                        "white as well.")
        return " ".join(said) or None

    def set_fan_speed(self, device_id: int, speed: int) -> Dict[str, Any]:
        """Set speed on a speed-control device (0-100)."""
        def plan(dev):
            level = int(round(self._number(speed, "level", 0, 100)))
            if not hasattr(dev, "speedLevel"):
                raise CallerError(f"Device '{dev.name}' has no speed level, so nothing was sent.")
            return Command(lambda did: indigo.speedcontrol.setSpeedLevel(did, value=level),
                           "speedLevel", level, "the speed level",
                           timeout=self.CONFIRM_TIMEOUT_S)
        return self.command(device_id, "setting the speed", plan)

    _FAN = ("SpeedControlDevice", "a speed control device")

    @staticmethod
    def _count(dev: Any, attr: str) -> Optional[int]:
        """How many zones or speeds the device has, or None when it does not say."""
        count = getattr(dev, attr, None)
        whole = isinstance(count, int) and not isinstance(count, bool)
        return count if whole and count > 0 else None

    def set_speed_index(self, device_id: Any, index: Any, **options: Any) -> Dict[str, Any]:
        def plan(dev):
            wanted, count = whole_number(index, "index"), self._count(dev, "speedIndexCount")
            if wanted < 0 or (count and wanted >= count):
                raise CallerError(f"index must be 0-{count - 1 if count else 'n'} for "
                                  f"'{dev.name}', got {wanted}")
            return Command(
                lambda did: indigo.speedcontrol.setSpeedIndex(did, value=wanted), "speedIndex",
                wanted, "the speed index", extra={"index": wanted},
                message=lambda reply: (f"Set '{dev.name}' speed index to {wanted} "
                                       f"(reads {reply['current']})"))
        return self.command(device_id, "setting the speed index", plan, kind=self._FAN, **options)

    def step_speed(self, device_id: Any, up: bool, **options: Any) -> Dict[str, Any]:
        """One index faster or slower."""
        def plan(dev):
            before = self._reads(dev, "speedIndex")
            wanted = self._NO_TARGET
            if isinstance(before, int) and not isinstance(before, bool):
                top = self._count(dev, "speedIndexCount")
                wanted = max(0, before + (1 if up else -1))
                wanted = min(wanted, top - 1) if top else wanted
            send = (indigo.speedcontrol.increaseSpeedIndex if up
                    else indigo.speedcontrol.decreaseSpeedIndex)

            def message(reply):
                moved = "" if before is None else f": {before} -> {reply['current']}"
                return (f"{'Increased' if up else 'Decreased'} speed index on '{dev.name}'"
                        f"{moved}{self.said(reply)}")

            return Command(send, "speedIndex", wanted, "the speed index",
                           asked=f"one speed {'faster' if up else 'slower'}", message=message)
        return self.command(device_id, "stepping the speed", plan, kind=self._FAN, **options)

    # ── Sprinklers ────────────────────────────────────────────────────────

    _SPRINKLER = ("SprinklerDevice", "a sprinkler")

    @staticmethod
    def _active_zone(dev: Any) -> Any:
        """The zone running, counted from 1, and 0 when none is (Indigo gives
        None for that). Raises when the device does not say."""
        return dev.activeZone or 0

    @staticmethod
    def _paused(dev: Any) -> str:
        """Indigo keeps the paused zone's number in pausedScheduleZone, and
        None when nothing is paused (measured on 2026.1). Before API 1.16 a
        device has no such attribute, and this raises."""
        return "paused" if dev.pausedScheduleZone else "not paused"

    def sprinkler(self, device_id: Any, action: str, **options: Any) -> Dict[str, Any]:
        """stop, next_zone, previous_zone, pause or resume."""
        def plan(dev):
            message = (lambda reply: f"Sprinkler '{dev.name}': {action}{self.said(reply)}")
            send = getattr(indigo.sprinkler, {"next_zone": "nextZone",
                                              "previous_zone": "previousZone"}.get(action, action))

            if action in ("pause", "resume"):
                paused = self._reads(dev, self._paused)
                if (action == "pause" and paused != "paused"
                        and self._reads(dev, self._active_zone) == 0):
                    raise CallerError(f"No zone of '{dev.name}' is running, so there is nothing "
                                      f"to pause. Nothing was sent.")
                if action == "resume" and paused == "not paused":
                    raise CallerError(f"Nothing is paused on '{dev.name}', so there is nothing "
                                      f"to resume. Nothing was sent. Use run to start it.")
                return Command(send, self._paused,
                               "paused" if action == "pause" else "not paused",
                               "the programme", say=str, extra={"action": action},
                               message=message)
            # Stop ends at zone 0. Which zone next and previous reach is the
            # device's to decide, so any move counts.
            return Command(send, self._active_zone, 0 if action == "stop" else self._NO_TARGET,
                           "the active zone", asked=f"the {action.split('_')[0]} zone",
                           extra={"action": action}, message=message)
        return self.command(device_id, f"sprinkler {action}", plan, kind=self._SPRINKLER,
                            **options)

    def set_sprinkler_zone(self, device_id: Any, zone: Any, **options: Any) -> Dict[str, Any]:
        """Turn on one zone, counted from 1."""
        def plan(dev):
            wanted, count = whole_number(zone, "zone"), self._count(dev, "zoneCount")
            if wanted < 1 or (count and wanted > count):
                raise CallerError(f"zone must be 1-{count or 'n'} for '{dev.name}' (zones count "
                                  f"from 1), got {wanted}")
            return Command(
                lambda did: indigo.sprinkler.setActiveZone(did, index=wanted), self._active_zone,
                wanted, "the active zone", extra={"zone_index": wanted},
                message=lambda r: (f"Set sprinkler '{dev.name}' to zone {wanted}"
                                   f"{self.said(r)}"))
        return self.command(device_id, "setting the zone", plan, kind=self._SPRINKLER, **options)

    def run_sprinkler(self, device_id: Any, schedule: Any = None, **options: Any
                      ) -> Dict[str, Any]:
        """Run zones in turn for the minutes given for each, or with no
        schedule the last one the sprinkler was given."""
        if schedule is None:
            return self._run_last_schedule(device_id, **options)

        def plan(dev):
            minutes = self.zone_minutes(dev, schedule)
            first = next(n for n, m in enumerate(minutes, 1) if m > 0)
            total = round(sum(minutes), 2)
            return Command(
                lambda did: indigo.sprinkler.run(did, schedule=minutes), self._active_zone, first,
                "the active zone",
                extra={"action": "run", "schedule": minutes, "total_minutes": total},
                message=lambda r: (f"Sprinkler '{dev.name}': run, {_minutes(total)} in all, zone "
                                   f"{first} first{self.said(r)}"))
        return self.command(device_id, "running the sprinkler", plan, kind=self._SPRINKLER,
                            **options)

    def _run_last_schedule(self, device_id: Any, **options: Any) -> Dict[str, Any]:
        """Indigo keeps the last schedule a sprinkler was given, after a stop
        too, and does nothing, without a word, when there has been none
        (measured on 2026.1). So what now runs is read back and said."""
        def plan(dev):
            return Command(indigo.sprinkler.run, self._active_zone, self._NO_TARGET,
                           "the active zone", asked="the last schedule", extra={"action": "run"})
        reply = self.command(device_id, "running the sprinkler's last schedule", plan,
                             kind=self._SPRINKLER, **options)
        if not reply.get("success"):
            return reply
        try:
            dev = indigo.devices[reply["device_id"]]
            minutes = [float(m) for m in dev.zoneScheduledDurations]
        except Exception:                                      # noqa: BLE001
            minutes = None                                     # could not tell
        start = f"Sprinkler '{reply['device_name']}': run"
        if minutes is not None and not any(minutes) and not reply["confirmed"]:
            return {**reply, "success": False,
                    "error": (f"Nothing was seen to start: '{dev.name}' seems to have no earlier "
                              f"schedule for Indigo to repeat, so schedule is needed. "
                              f"{self._schedule_help(dev)}")}
        if minutes and any(minutes):
            zones = [f"zone {n} for {_minutes(m)}" for n, m in enumerate(minutes, 1) if m > 0]
            reply.update(schedule=minutes, total_minutes=round(sum(minutes), 2),
                         message=f"{start}, its last schedule: {', '.join(zones)}"
                                 f"{self.said(reply)}")
        else:
            reply["message"] = f"{start}, its last schedule{self.said(reply)}"
            timed_commands.add_note(reply, "Claude Bridge cannot read which zones it runs or for "
                                           "how long.")
        return reply

    @staticmethod
    def _zone_limits(dev: Any) -> List[Optional[float]]:
        """The longest each zone may run, in minutes: 0 for one switched off in
        the device's settings, and None where the device does not say."""
        def listed(attr):
            try:
                return list(getattr(dev, attr, None) or [])
            except Exception:                                  # noqa: BLE001
                return []

        def limit(most, enabled):
            if enabled is False:
                return 0
            number = isinstance(most, (int, float)) and not isinstance(most, bool)
            return most if number and most >= 0 else None
        return [limit(*zone) for zone in zip_longest(listed("zoneMaxDurations"),
                                                     listed("zoneEnableList"))]

    @classmethod
    def _schedule_help(cls, dev: Any) -> str:
        """What a schedule for this sprinkler looks like, with an example that
        would be taken."""
        count, limits = cls._count(dev, "zoneCount"), cls._zone_limits(dev)
        zones = count or len(limits) or 4
        limits = (limits + [None] * zones)[:zones]
        first = next((n for n, most in enumerate(limits) if most != 0), None)
        if first is None:
            return (f"Every zone of '{dev.name}' is switched off in the device's settings (its "
                    f"longest time is 0), so none can run.")
        example = [0] * zones
        example[first] = 10 if limits[first] is None else min(10, limits[first])
        return (f"schedule must be a list of minutes, one for each of the "
                f"{f'{count} ' if count else ''}zones of '{dev.name}' in order, with 0 for a "
                f"zone to leave out: [{', '.join(f'{m:g}' for m in example)}].")

    @classmethod
    def zone_minutes(cls, dev: Any, schedule: Any) -> List[float]:
        """The minutes for each zone, or a CallerError that says what to send.
        The confirm step asks this too, before it holds a call."""
        count = cls._count(dev, "zoneCount")
        if not isinstance(schedule, (list, tuple)):
            raise CallerError(f"{cls._schedule_help(dev)} Nothing was sent.")
        if not schedule or (count and len(schedule) != count):
            raise CallerError(f"{cls._schedule_help(dev)} Got {len(schedule)}, so nothing was "
                              f"sent.")
        minutes = []
        for zone, (value, most) in enumerate(zip_longest(
                schedule, cls._zone_limits(dev)[:len(schedule)]), 1):
            number = cls._number(value, f"schedule: the minutes for zone {zone}")
            if most == 0 and number > 0:
                raise CallerError(f"schedule: zone {zone} is switched off in the device's "
                                  f"settings (its longest time is 0), so it must be 0, got "
                                  f"{number:g}. Nothing was sent.")
            if number < 0 or (most is not None and number > most):
                raise CallerError(
                    f"schedule: zone {zone} must be "
                    f"{f'0-{most:g}' if most else '0 or more'} minutes, got {number:g}. "
                    f"Nothing was sent.")
            minutes.append(number)
        if not any(minutes):
            raise CallerError("schedule: every zone has 0 minutes, so nothing would run. Use the "
                              "stop action to stop the water.")
        return minutes

    def request_status_update(self, device_id: int) -> Dict[str, Any]:
        """Request a status update from a device. Not one of the commands
        above: it asks for no change, so there is nothing to read back."""
        try:
            dev = self.find_device(device_id)
            refused = command_check.refused(dev)
            if refused:
                return refused
            indigo.device.statusRequest(dev.id)
            self.logger.info(f"Status requested for '{dev.name}'")
            return {"success": True, "device_name": dev.name,
                    "note": ("Asked. The device answers in its own time, and Claude Bridge "
                             "cannot see whether it did: read the device again shortly.")}
        except Exception as e:
            return failure_reply(e, self.logger, f"asking for status (device {device_id})")

    def get_device_by_name(self, name: str) -> Optional[Dict[str, Any]]:
        """The full state of the one device `name` means: its id, its exact
        name, the same without case, or whole words only one name has. Otherwise
        {"error", "candidates"} with the nearest, or None when nothing is near."""
        try:
            refusal = names.too_long(name)
            if refusal:
                return {"error": refusal}
            found = names.find(indigo.devices, name, "device")
            if found.obj is not None:
                return device_dict(found.obj)
            devices = names.objects_of(indigo.devices)
            if found.several:
                hits = names.called(devices, name)
                why = f"{found.why}."
            else:
                titles = [str(dev.name) for dev in devices]
                hits = [devices[i] for i in names_holding(titles, name)]
                if len(hits) == 1:
                    return device_dict(hits[0])
                why = (f"Ambiguous device name '{name}': {len(hits)} devices match. "
                       f"Specify the exact name or use the device id.")
            if not hits:
                part = name.strip().casefold()
                hits = [dev for dev, title in zip(devices, titles)
                        if part and part in title.casefold()]
                if not hits:
                    return None
                why = (f"No device is called '{name}' or has it as whole words. These have "
                       f"it as part of a word. Use the exact name or the device id.")
            return {"error": why,
                    "candidates": [{"id": dev.id, "name": dev.name} for dev in hits]}
        except Exception as e:
            self.logger.error(f"Error finding device by name '{short_label(name)}': {fault_text(e)}")
            return {"error": f"Indigo's devices could not be read, so '{name}' was not "
                             f"looked up: {e}"}

    # The priorities send_notification offers. Pushover's 2 (emergency) repeats
    # every 10 minutes for up to a day, and nothing outside this list may reach
    # it, whatever the caller sends (finding 86).
    NOTIFICATION_PRIORITIES = ("-2", "-1", "0", "1")
    PUSHOVER_PLUGIN_ID = "io.thechad.indigoplugin.pushover"
    EMAIL_PLUGIN_ID = "com.indigodomo.email"

    @staticmethod
    def _plugin_not_ready(plugin_id: str, label: str) -> Optional[str]:
        """Why the plugin that does the sending cannot take a message now, or
        None. A plugin that is enabled but not running takes nothing either."""
        plugin = indigo.server.getPlugin(plugin_id)
        if not plugin or not plugin.isEnabled():
            return f"the {label} plugin is not installed or not enabled"
        is_running = getattr(plugin, "isRunning", None)
        if callable(is_running) and not is_running():
            return f"the {label} plugin is enabled but not running"
        return None

    # How long a request waits for the plugin that sends a message, and how many
    # messages may be waiting for an answer before no more are handed over.
    SEND_WAIT_SECONDS = 3.0
    MAX_UNANSWERED = 5
    # Set by the MCP handler: told how a message ended after its reply went back.
    late_outcome_listener = None

    def _hand_over(self, tool: str, plugin_label: str, send: Callable[[], Any],
                   reply: Dict[str, Any], private: Tuple[Any, ...] = ()) -> Dict[str, Any]:
        """Run send() on a thread of its own and wait SEND_WAIT_SECONDS for it.
        A mail server that is slow to answer held the request, and with it
        Indigo's web server, for as long as it took. Returns `reply`, or that
        the message was handed over and is not answered yet; raises what send()
        raised in time. It helps only where Indigo lets this plugin's other
        threads run meanwhile: an executeAction that waits for its answer does
        not, whichever thread makes it (measured on Indigo 2026.1), so nothing
        of that kind belongs here. sendEmailTo has not been measured.
        `private` is what no log line may repeat."""
        waiting, lock = self._unanswered, self._unanswered_lock
        with lock:
            if waiting.get(plugin_label, 0) >= self.MAX_UNANSWERED:
                return {"success": False, "argument_refused": True,
                        "error": (f"Not sent: the {plugin_label} plugin has not answered the "
                                  f"last {self.MAX_UNANSWERED} messages handed to it. Check "
                                  f"it, or restart it, then try again.")}
            waiting[plugin_label] = waiting.get(plugin_label, 0) + 1
        call_id = f"msg-{uuid.uuid4().hex[:12]}"
        started = time.monotonic()
        slot: Dict[str, Any] = {}

        def _run():
            fault = None
            try:
                send()
            except Exception as exc:          # noqa: BLE001 - reported below
                fault = exc
            with lock:
                waiting[plugin_label] -= 1
                slot["done"], slot["fault"] = True, fault
                late = slot.get("late", False)
            if late:
                self._late_send(tool, plugin_label, call_id, fault, time.monotonic() - started,
                                private)

        worker = threading.Thread(target=_run, name=f"{tool}-{call_id}", daemon=True)
        try:
            worker.start()
        except RuntimeError:                  # no more threads: nothing was sent
            with lock:
                waiting[plugin_label] -= 1
            raise
        worker.join(self.SEND_WAIT_SECONDS)
        with lock:
            if not slot.get("done"):
                slot["late"] = True
        if slot.get("late"):
            return {**reply, "status": "running", "call_id": call_id,
                    "message": (f"Handed to the {plugin_label} plugin, which has not answered "
                                f"after {self.SEND_WAIT_SECONDS:g} seconds. The message may "
                                f"still go out, so do not send it again. change_log shows how "
                                f"it ended.")}
        if slot["fault"] is not None:
            raise slot["fault"]
        return reply

    def _late_send(self, tool: str, plugin_label: str, call_id: str,
                   fault: Optional[Exception], seconds: float,
                   private: Tuple[Any, ...] = ()) -> None:
        """A message whose reply had already gone back has been answered."""
        try:
            if fault is not None:
                self.logger.error(f"{tool}: the {plugin_label} plugin refused a message after "
                                  f"{seconds:.0f} seconds: {_naming_nobody(fault, private)}")
            if self.late_outcome_listener is not None:
                self.late_outcome_listener(tool=tool, call_id=call_id, ok=fault is None,
                                           error=None if fault is None else str(fault) or
                                           repr(fault), seconds=seconds)
        except Exception as exc:              # noqa: BLE001 - never kill the thread
            self.logger.debug(f"Could not record the end of {tool}: {fault_text(exc)}")

    def send_notification(
        self,
        title: str,
        message: str,
        priority: str = "0",
        sound: Optional[str] = None,
    ) -> Dict[str, Any]:
        """Hand a push notification to the Pushover plugin to send. Pushover's
        plugin gives no delivery result, so the reply says it was handed over,
        not that it arrived (finding 85). Nor is its answer waited for: that
        would hold Indigo's web server for as long as Pushover takes (see
        _hand_over)."""
        wanted = "0" if priority is None else str(priority).strip()
        if isinstance(priority, bool) or wanted not in self.NOTIFICATION_PRIORITIES:
            return {"success": False,
                    "error": (f"priority must be one of {', '.join(self.NOTIFICATION_PRIORITIES)}, "
                              f"got {priority!r}. Nothing was sent.")}
        try:
            why = self._plugin_not_ready(self.PUSHOVER_PLUGIN_ID, "Pushover")
            if why:
                return {"success": False, "argument_refused": True,
                        "error": f"Not sent: {why}."}
            pushover = indigo.server.getPlugin(self.PUSHOVER_PLUGIN_ID)
            props = {"msgTitle": title, "msgBody": message, "msgPriority": wanted}
            # With no sound named the Pushover plugin uses its own default.
            chosen = str(sound or runtime_config.get("notification_sound") or "").strip()
            if chosen:
                props["msgSound"] = chosen
            pushover.executeAction("send", props=props, waitUntilDone=False)
            self.logger.info(f"Pushover handed to the Pushover plugin: '{short_label(title)}'")
            return {"success": True, "status": "handed to Pushover", "title": title,
                    "priority": wanted, "sound": chosen or "the Pushover plugin's default",
                    "message": ("Handed to the Pushover plugin to send. Claude Bridge does not "
                                "wait for its answer and cannot see whether Pushover delivered "
                                "it: if the plugin refused it, only the event log says so.")}
        except Exception as e:
            self.logger.error(f"Error handing a notification to Pushover: {fault_text(e)}")
            return {"error": str(e), "success": False}

    def send_email(
        self,
        recipient: str,
        subject: str,
        body: str,
    ) -> Dict[str, Any]:
        """Hand an email to Indigo's email plugin (Email+) to send. It is
        handed over, not known to be delivered (finding 85)."""
        try:
            why = self._plugin_not_ready(self.EMAIL_PLUGIN_ID, "Email+")
            if why:
                return {"success": False, "argument_refused": True,
                        "error": f"Not sent: {why}."}
            reply = self._hand_over(
                "send_email", "Email+",
                lambda: indigo.server.sendEmailTo(recipient, subject=subject, body=body),
                {"success": True, "status": "handed to Email+", "recipient": recipient,
                 "subject": subject,
                 "message": ("Handed to Email+ to send. Claude Bridge cannot see whether the "
                             "mail server accepted or delivered it.")},
                private=(recipient, subject, body))
            if reply["success"]:
                # A key without admin can read the event log, so no address or subject.
                self.logger.info("An email was handed to Email+ (see the change log)")
            return reply
        except Exception as e:
            self.logger.error("Error handing an email to Email+: "
                              + _naming_nobody(e, (recipient, subject, body)))
            return {"error": str(e), "success": False}
