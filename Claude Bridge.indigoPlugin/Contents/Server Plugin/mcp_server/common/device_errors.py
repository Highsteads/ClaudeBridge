#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    device_errors.py
# Description: Which devices are in error, and which could not be asked.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
One reader of the error state for every tool that reports on it. A device whose
error state cannot be read is neither in error nor clear of it, so it is handed
back apart: leaving it out made a house look healthy when nobody had looked.
"""

from typing import Any, Dict, Iterable, List, Tuple


def brief(dev: Any) -> Dict[str, Any]:
    """Enough to say which device it is, whatever else about it fails."""
    out = {}
    for key, attr in (("id", "id"), ("name", "name"), ("plugin_id", "pluginId"),
                      ("enabled", "enabled")):
        try:
            out[key] = getattr(dev, attr)
        except Exception:
            out[key] = None
    return out


def errors_among(devices: Iterable) -> Tuple[List[Tuple[Any, str]], List[Any]]:
    """([(device, its error)...], [devices whose error state could not be read])."""
    errors, not_read = [], []
    for dev in devices:
        try:
            error = dev.errorState
        except Exception:
            not_read.append(dev)
            continue
        if error:
            errors.append((dev, str(error)))
    return errors, not_read


def could_not_read(checks: Dict[str, List[Dict[str, Any]]], most: int) -> Dict[str, Any]:
    """{check: {"count", "devices"}} for each check that passed devices over;
    empty when every device was read."""
    return {name: {"count": len(devices), "devices": devices[:most]}
            for name, devices in checks.items() if devices}
