"""MCP prompts — reusable, one-click task templates.

Claude Bridge advertised the `prompts` capability but shipped none. These turn
common household tasks into guided starting points: the client sees a short menu
(prompts/list) and picks one (prompts/get), which returns a ready instruction
that steers Claude through the right Claude Bridge tools. Purely additive — no
device access here, just text templates.

Each entry: name, description, optional arguments (name/description/required),
and a `template` whose {placeholders} are filled from the supplied arguments.
"""

from typing import Any, Dict, List, Optional

_PROMPTS: Dict[str, Dict[str, Any]] = {
    "house_state": {
        "description": "Full snapshot of the house right now — presence, openings, alerts, energy.",
        "arguments": [],
        "template": (
            "Give me a concise picture of the house right now. Use home_status and "
            "home_status(section='security') to cover: any alarm going off, any open doors or "
            "windows and unlocked locks, who's home (presence), any devices in error or "
            "offline, low batteries, and the energy flow (solar, battery, grid). Judge doors, "
            "windows and locks only by the security section, not by a device's on or off, and "
            "say how many were looked at and which could not be read. If a figure is marked "
            "last known, say so. Lead with anything that needs attention, then the rest."
        ),
    },
    "energy_day_review": {
        "description": "Review today's solar / battery / grid performance and self-sufficiency.",
        "arguments": [],
        "template": (
            "Review today's energy performance. Use home_status(section='energy') and "
            "energy_history, then find this home's own solar, battery, inverter and grid "
            "meter devices (search_entities for 'solar', 'battery', 'inverter', 'grid') and "
            "read their states. Report what the data supports: PV generated, home "
            "consumption, grid import/export, battery charge range and self-sufficiency. "
            "Mention the current tariff if a device or variable records it, and whether the "
            "battery's behaviour looks sensible for the rest of the day. If the home has no "
            "solar or battery devices, say so plainly rather than guessing."
        ),
    },
    "battery_sweep": {
        "description": "Check every battery device across the estate and flag anything low.",
        "arguments": [
            {"name": "threshold", "description": "Low-battery percentage threshold (default 20)", "required": False},
        ],
        "template": (
            "Do a battery sweep of the whole estate. Call audit with "
            "check='low_battery' and threshold={threshold}. List anything at or below it, worst first, with the "
            "device name and which room it's in. If nothing is low, say so plainly."
        ),
    },
    "recover_wedged_plugin": {
        "description": "Diagnose and recover a plugin that seems stuck.",
        "arguments": [
            {"name": "plugin", "description": "Plugin name or bundle id that seems stuck", "required": True},
        ],
        "template": (
            "The plugin '{plugin}' seems stuck. Diagnose it: check get_plugin_status, "
            "scan query_event_log for its recent errors/tracebacks, and check whether "
            "its devices have gone stale (audit check='stale' / lastSuccessfulComm). "
            "Explain what you find. Only if it's genuinely wedged, propose restarting "
            "it (restart_plugin) — and never restart Claude Bridge itself from here."
        ),
    },
    "zwave_tune_sensor": {
        "description": "Guided help to set a Z-Wave configuration parameter on a device.",
        "arguments": [
            {"name": "device", "description": "Z-Wave device name or id to tune", "required": True},
        ],
        "template": (
            "I want to change a Z-Wave configuration parameter on '{device}'. First find "
            "the device (search_entities / get_device_by_name) and confirm it's Z-Wave. "
            "Ask me which parameter (number), its byte size (1/2/4) and the value if I "
            "haven't said — check the device manual for the parameter map. Then set it "
            "with zwave(action='set_config_parameter'). Some battery devices must be woken first, "
            "and a few parameters only take effect after a re-inclusion — mention that if relevant."
        ),
    },
}


def list_prompts() -> List[Dict[str, Any]]:
    """Return the prompts/list payload."""
    out = []
    for name, p in _PROMPTS.items():
        out.append({
            "name": name,
            "description": p["description"],
            "arguments": p.get("arguments", []),
        })
    return out


class PromptArgumentRefused(ValueError):
    """A prompt was given an argument it cannot use. The text is for the caller."""


class MissingPromptArguments(PromptArgumentRefused):
    """A prompt was asked for without an argument it declares as required."""

    def __init__(self, prompt: str, missing: List[str]):
        self.prompt = prompt
        self.missing = missing
        super().__init__(f"Missing required argument(s) for prompt {prompt!r}: "
                         f"{', '.join(missing)}")


def get_prompt(name: str, arguments: Optional[Dict[str, Any]] = None) -> Optional[Dict[str, Any]]:
    """Return the prompts/get payload for *name*, or None if unknown.

    Raises MissingPromptArguments when a required argument is absent or blank,
    and PromptArgumentRefused when one is neither text nor a number.
    It used to be filled with a "<device>" placeholder, which sent Claude off
    to look for a device literally called "<device>"."""
    p = _PROMPTS.get(name)
    if not p:
        return None
    # A client that shows a form sends "" or null for a box left empty, so a
    # blank argument is one that was not given.
    args = {k: v for k, v in (arguments or {}).items() if v is not None and str(v).strip()}
    for a in p.get("arguments", []):
        value = args.get(a["name"], "")
        if isinstance(value, bool) or not isinstance(value, (str, int, float)) \
                or value in (float("inf"), float("-inf")) or value != value:
            raise PromptArgumentRefused(f"Invalid params: '{a['name']}' must be text or a number.")
    missing = [a["name"] for a in p.get("arguments", [])
               if a.get("required") and a["name"] not in args]
    if missing:
        raise MissingPromptArguments(name, missing)
    # Fill declared arguments, defaulting the optional ones sensibly.
    fmt = {"threshold": args.get("threshold", 20)}
    for a in p.get("arguments", []):
        fmt[a["name"]] = args.get(a["name"], fmt.get(a["name"], f'<{a["name"]}>'))
    try:
        text = p["template"].format(**fmt)
    except (KeyError, IndexError):
        text = p["template"]
    return {
        "description": p["description"],
        "messages": [
            {"role": "user", "content": {"type": "text", "text": text}}
        ],
    }
