#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    blanking.py
# Description: What a webhook message may say about a state or variable whose
#              name marks it as a PIN, password, token or key: that it changed,
#              and never what to.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0
#
# The names are judged by common/device_props, as they are for tool replies, so
# an ordinary reading such as signalStrength or zoneBypass is sent as it is.
# is_secret_message_name hides more than the rule for a state in a tool reply,
# because a message leaves the house: a pin state or a userCode is shown to a
# local reader and not sent.

import hashlib
import hmac
import secrets
from typing import Any

from ..common.device_props import (as_mapping, as_sequence, is_plain_reading,
                                   is_secret_message_name, is_token_count, mask_text)

REDACTED = "[redacted]"

# Whole blocks of a plugin's settings. They hold credentials under names of the
# plugin's own choosing, so they are never sent and may not be a condition.
SETTINGS_BLOCKS = ("pluginProps", "ownerProps", "globalProps", "sharedProps")

# Made afresh at each start and kept nowhere. Not the signing key: the receiver
# holds that one, and could use it to try all ten thousand four-digit codes.
_FINGERPRINT_KEY = secrets.token_bytes(32)


def _bare(name: Any) -> str:
    text = str(name or "")
    return text[len("states."):] if text.startswith("states.") else text


def is_hidden(name: Any, value: Any) -> bool:
    """Whether this value must not be sent under this name. An empty value, a
    plain yes or no, and the number of the key last pressed on a remote are
    nothing to hide."""
    if value is None or value == "" or isinstance(value, bool):
        return False
    name = _bare(name)
    if name in SETTINGS_BLOCKS:
        return True
    return is_secret_message_name(name) and not is_token_count(name, value) \
        and not is_plain_reading(name, value)


def blank(value: Any, name: Any = "") -> Any:
    """A plain copy of value with everything under a secret name blanked, and
    under any other name the login of a web address and the like (mask_text)."""
    if is_hidden(name, value):
        return REDACTED
    mapping = as_mapping(value)
    if mapping is not None:
        return {key: blank(item, key) for key, item in mapping.items()}
    sequence = as_sequence(value)
    if sequence is not None:
        return [blank(item) for item in sequence]
    return mask_text(value, is_secret_message_name)


def marker(value: Any, name: Any, *whose: Any) -> Any:
    """What stands for the value in the dedupe key: the value itself, or a
    fingerprint when any of it may not be sent."""
    shown = blank(value, name)
    return value if shown is value or shown == value else fingerprint(*whose, value)


def blank_conditions(conditions: Any, value_name: Any = "value") -> Any:
    """The conditions with everything a secret value is compared with blanked.
    The names and operators stay. value_name: the name that says whether
    "value" is a secret, which for a variable is the variable's own."""
    mapping = as_mapping(conditions)
    if mapping is None:
        return conditions
    out = {}
    for name, wanted in mapping.items():
        operators = as_mapping(wanted)
        known_as = value_name if name == "value" else name
        if name != "states" and operators is not None:
            out[name] = {op: REDACTED if is_hidden(known_as, item) else blank(item)
                         for op, item in operators.items()}
        elif operators is not None:
            out[name] = blank_conditions(operators)
        else:
            out[name] = blank(wanted, known_as)
    return out


def fingerprint(*parts: Any) -> str:
    """A short mark that differs when the value differs and cannot be turned
    back into it, even a four-digit code."""
    text = "\x00".join(str(p) for p in parts).encode("utf-8", "replace")
    return "hidden-" + hmac.new(_FINGERPRINT_KEY, text, hashlib.sha256).hexdigest()[:12]
