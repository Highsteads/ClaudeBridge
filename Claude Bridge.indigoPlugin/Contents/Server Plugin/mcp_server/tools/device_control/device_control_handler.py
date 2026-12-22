"""
Device control handler for MCP server.
"""

import logging
from typing import Dict, Any, Optional

from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...common.names import whole_id
from ..base_handler import BaseToolHandler


class DeviceControlHandler(BaseToolHandler):
    """Handler for device control operations. The checks, the sending, the
    read-back and the log line are all in IndigoDataProvider.command."""

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None
    ):
        """
        Initialize the device control handler.
        
        Args:
            data_provider: Data provider for device operations
            logger: Optional logger instance
        """
        super().__init__(tool_name="device_control", logger=logger)
        self.data_provider = data_provider

    @staticmethod
    def _coerce_device_id(device_id: Any) -> Any:
        """The id as an int, from a numeric string or a whole float too.
        Anything else comes back as it was, and true and false as None: they
        would act as the ids 1 and 0."""
        if isinstance(device_id, bool):
            return None
        found = whole_id(device_id, signed=True) if isinstance(device_id, (int, float, str)) else None
        return device_id if found is None else found

    def _send(self, method: str, device_id: Any, *args: Any, **kwargs: Any) -> Dict[str, Any]:
        """Hand a command to the data provider, once its id is one."""
        try:
            did = self._coerce_device_id(device_id)
            if not isinstance(did, int):
                return {"error": f"device_id must be an integer, got {device_id!r}",
                        "success": False}
            return getattr(self.data_provider, method)(did, *args, **kwargs)
        except Exception as e:
            return self.handle_exception(e, f"{method} on device ID {device_id}")

    def turn_on(self, device_id: int, delay: int = 0, duration: int = 0) -> Dict[str, Any]:
        """Turn on a device, after `delay` seconds and/or for `duration` seconds (0 = neither)."""
        return self._send("turn_on_device", device_id, delay=delay, duration=duration)

    def turn_off(self, device_id: int, delay: int = 0, duration: int = 0) -> Dict[str, Any]:
        """Turn off a device, after `delay` seconds and/or for `duration` seconds (0 = neither)."""
        return self._send("turn_off_device", device_id, delay=delay, duration=duration)

    def set_brightness(self, device_id: int, brightness: float) -> Dict[str, Any]:
        """Set a dimmer's brightness level (0-1 or 0-100)."""
        if not isinstance(brightness, (int, float)):
            return {"error": "brightness must be a number", "success": False}
        return self._send("set_device_brightness", device_id, brightness)

    def set_heat_setpoint(self, device_id: int, setpoint: float) -> Dict[str, Any]:
        """Set heat setpoint on a thermostat device."""
        return self._send("set_heat_setpoint", device_id, setpoint)

    def set_cool_setpoint(self, device_id: int, setpoint: float) -> Dict[str, Any]:
        """Set cool setpoint on a thermostat device."""
        return self._send("set_cool_setpoint", device_id, setpoint)

    def increase_heat_setpoint(self, device_id: int, delta: float = 0.5) -> Dict[str, Any]:
        """Increase the heat setpoint by delta degrees, in the device's own unit."""
        return self._send("increase_heat_setpoint", device_id, delta)

    def decrease_heat_setpoint(self, device_id: int, delta: float = 0.5) -> Dict[str, Any]:
        """Decrease the heat setpoint by delta degrees, in the device's own unit."""
        return self._send("decrease_heat_setpoint", device_id, delta)

    def increase_cool_setpoint(self, device_id: int, delta: float = 0.5) -> Dict[str, Any]:
        """Increase the cool setpoint by delta degrees, in the device's own unit."""
        return self._send("increase_cool_setpoint", device_id, delta)

    def decrease_cool_setpoint(self, device_id: int, delta: float = 0.5) -> Dict[str, Any]:
        """Decrease the cool setpoint by delta degrees, in the device's own unit."""
        return self._send("decrease_cool_setpoint", device_id, delta)

    def set_hvac_mode(self, device_id: int, mode: str) -> Dict[str, Any]:
        """Set HVAC mode on a thermostat device."""
        return self._send("set_hvac_mode", device_id, mode)

    def lock_device(self, device_id: int) -> Dict[str, Any]:
        """Lock a lock device."""
        return self._send("lock_device", device_id)

    def unlock_device(self, device_id: int) -> Dict[str, Any]:
        """Unlock a lock device. Indigo's unlock takes no PIN."""
        return self._send("unlock_device", device_id)

    def set_color(self, device_id: int, red: Any = None, green: Any = None, blue: Any = None,
                  white: Any = None, white_temperature: Any = None) -> Dict[str, Any]:
        """Set a lamp's colour, white level or white temperature, or several at once."""
        return self._send("set_color", device_id, red, green, blue, white=white,
                          white_temperature=white_temperature)

    def set_fan_speed(self, device_id: int, speed: int) -> Dict[str, Any]:
        """Set speed on a speed-control device."""
        return self._send("set_fan_speed", device_id, speed)

    def request_status_update(self, device_id: int) -> Dict[str, Any]:
        """Request a status update from a device."""
        return self._send("request_status_update", device_id)
