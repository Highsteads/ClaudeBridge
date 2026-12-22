"""Battery-level reader that covers every convention on the estate.

Indigo devices carry a battery percentage in one of four places, and no single
one covers everything:
  - native `dev.batteryLevel` property (Z-Wave sensors)
  - a custom `batteryLevel` state
  - a custom `battery` state — the convention CliveS's own plugins use
    (Zigbee2MQTTBridge et al.), because `batteryLevel` is a RESERVED native name
    (writing a custom state called batteryLevel is silently routed to the native
    property). On this estate 43 devices report via `battery` vs only 12 via
    `batteryLevel`, so reading `batteryLevel` alone misses most of the fleet.
  - a custom `batteryPct` state (Shelly Direct's battery sensors)

Two conventions are NOT percentages and must not be read as one:
  - binary OK/LOW flags: Ecowitt and UniversalZWaveSensor publish `battery` as
    0/1 alongside a `batteryLow` bool that carries the truth (Ecowitt: 0 + False
    = OK; UZWS: 1 + True = LOW). The value alone is ambiguous — honour
    `batteryLow` whenever the reading is 0 or 1 and that state exists.
  - a bare 0 with no `batteryLow` companion can mean two things: a flat cell, or
    a device on mains power (z2m reports 0 for a USB-fed sensor, and a new
    device starts at 0). It is not counted as low, and battery_sweep lists it
    apart so that a flat cell is never simply left out.

Returns an int percentage, or None if the device has no usable battery reading.
"""

from typing import Any, Dict, Iterable, Optional, Tuple


def _is_low_flag(value: Any) -> bool:
    """Read a batteryLow companion state as a boolean.

    Indigo hands some custom states back as the STRINGS "True"/"False", and
    bool("false") is True — which would report a healthy sensor as flat. An
    unrecognised value is treated as NOT low, matching the plain-bool default.
    """
    if isinstance(value, str):
        return value.strip().lower() in ("true", "1", "yes", "on")
    return bool(value)


def _clamp(pct: int) -> Optional[int]:
    """Keep a percentage inside 0-100.

    Sentinels leak out of real hardware — 255 for "unknown" is the classic, and
    negatives turn up on a bad parse. Reporting 255% is obvious nonsense, but
    reporting it in a LOW-battery sweep is worse: it sorts as healthy and hides
    a sensor that may genuinely be failing. Out of range means unknown.
    """
    if pct < 0 or pct > 100:
        return None
    return pct


def _read(dev: Any) -> Tuple[Optional[int], Optional[str]]:
    """(percent, why there is none). The reason is "zero" for a bare 0,
    "unusable" for a reading that is not a percentage or could not be read,
    and None for a device with no battery reading at all."""
    zero = unusable = False
    try:
        states = getattr(dev, "states", None) or {}
        readings = [states.get(key) for key in ("batteryLevel", "battery", "batteryPct")]
        has_flag = "batteryLow" in states
        flag_low = _is_low_flag(states.get("batteryLow")) if has_flag else False
    except Exception:
        readings, has_flag, flag_low, unusable = [], False, False, True
    try:
        readings.append(getattr(dev, "batteryLevel", None))
    except Exception:
        unusable = True
    native = len(readings) - 1
    for place, value in enumerate(readings):
        if value in (None, ""):
            continue
        try:
            number = float(value)
            # Under 1% but not nought is still a reading.
            pct = 1 if 0 < number < 1 else int(number)
        except (ValueError, TypeError, OverflowError):
            unusable = True
            continue
        # The flag settles a 0 anywhere, and a 1 in a state, where it can mean
        # "low"; Indigo's own property holds nothing but percentages.
        if has_flag and (pct == 0 or (pct == 1 and place != native)):
            return (1, None) if flag_low else (None, None)
        if pct == 0:
            zero = True         # look on: another place may hold the real figure
            continue
        if _clamp(pct) is None:
            unusable = True
            continue
        return pct, None
    return None, "zero" if zero else "unusable" if unusable else None


def battery_pct(dev: Any) -> Optional[int]:
    return _read(dev)[0]


# One rule for "which devices count for low battery", so audit and home_status
# cannot give two different lists for one house without saying why.
_ZERO_RULE = ("; one that reports 0% with nothing to say it is low is not counted, and is "
              "listed apart")
LOW_BATTERY_RULE_ALL     = "every device, disabled ones included" + _ZERO_RULE
LOW_BATTERY_RULE_ENABLED = "enabled devices only" + _ZERO_RULE

ZERO_NOTE = "a battery of 0% means the cell is flat, or the device is on mains power"


def battery_sweep(devices: Iterable, threshold: int, include_disabled: bool) -> Dict[str, list]:
    """{"low": [(device, percent)...], "zero": [device...], "unusable": [device...]}.
    include_disabled says whether a disabled device counts: audit lists them
    (a flat cell is worth knowing about wherever it is), home_status does not
    (it reports on the house as it runs now)."""
    out: Dict[str, list] = {"low": [], "zero": [], "unusable": []}
    for dev in devices:
        if not include_disabled and not getattr(dev, "enabled", True):
            continue
        pct, why = _read(dev)
        if why is not None:
            out[why].append(dev)
        elif pct is not None and pct <= threshold:
            out["low"].append((dev, pct))
    out["low"].sort(key=lambda pair: pair[1])
    return out


def low_battery_devices(devices: Iterable, threshold: int, include_disabled: bool) -> list:
    """(device, percent) for each device at or below threshold, lowest first."""
    return battery_sweep(devices, threshold, include_disabled)["low"]
