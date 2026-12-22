#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    orphan_prefs.py
# Description: Removes stored plugin settings that no longer belong to any field
#              of the Configure dialog (PluginConfig.xml)
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.1
#
# 1.1 (07-12-2026, deep review finding 81): removes only settings on a known
# list of retired fields. 1.0 removed every key the running bundle's dialog
# did not name, so going back to an older release deleted, for good, the
# values of any newer field (the confirm-step device list among them).
#
# Indigo keeps every value a Configure dialog ever saved, so a field removed
# from PluginConfig.xml lives on in the user's prefs for ever. After the 3.0
# spring clean that meant an Anthropic key and the InfluxDB login, still stored
# in plain text for a feature that no longer exists. A key is removed only
# when it is on RETIRED_KEYS (every field id that has been in PluginConfig.xml
# and is no longer, read from the repository history on 07-12-2026) and the
# running dialog does not have it. A key the plugin does not know, such as a
# newer release's field after a downgrade, is kept.

import xml.etree.ElementTree as ET
from typing import Iterable, List, Optional, Set

# Settings the plugin writes itself, outside any dialog field. Never removed.
#   timestampEnabled      - the "Toggle Timestamps in Log" menu item
#   mcp_json_entry_added  - the ~/.mcp.json entry has been put in once, so one
#                           that has gone was taken out by its owner
#   mcp_json_gone_told    - and its owner has been told that it stays out
#   scopes_file_seen      - this house has had a scopes.json, so one that has
#                           gone never means "every key may do everything"
MCP_JSON_ENTRY_ADDED = "mcp_json_entry_added"
MCP_JSON_GONE_TOLD   = "mcp_json_gone_told"
SCOPES_FILE_SEEN     = "scopes_file_seen"
PLUGIN_OWNED_KEYS = frozenset({"timestampEnabled", MCP_JSON_ENTRY_ADDED, MCP_JSON_GONE_TOLD,
                               SCOPES_FILE_SEEN})

# Fields that have left the Configure dialog. Add a field's id here when it is
# removed from PluginConfig.xml; tests/test_orphan_prefs_retired.py checks
# that no current field is on the list.
RETIRED_KEYS = frozenset({
    "anthropic_api_key", "api_key_help", "connection_status_help", "enable_influxdb",
    "influx_database", "influx_login", "influx_password", "influx_port", "influx_url",
    "influxdb_secrets_help", "label_influx_url_info", "large_model", "separator1",
    "separator2", "separator4", "separator_phase2", "small_model", "test_connections_button",
})


def config_field_ids(xml_path: str) -> Optional[Set[str]]:
    """Every <Field id="..."> in the dialog, or None when the XML cannot be
    read. None means "do not purge": an unreadable file must never look like
    a dialog with no fields, which would wipe every setting."""
    try:
        root = ET.parse(xml_path).getroot()
    except Exception:
        return None
    ids = {f.get("id") for f in root.iter("Field") if f.get("id")}
    return ids or None


def purge_orphan_prefs(prefs, xml_path: str,
                       keep: Iterable[str] = PLUGIN_OWNED_KEYS,
                       retired: Iterable[str] = RETIRED_KEYS) -> List[str]:
    """Delete from ``prefs`` every key on ``retired`` that is neither a dialog
    field nor in ``keep``, and return the removed keys, sorted. Any other key
    is left alone. Works on an indigo.Dict (del is supported) and on a plain
    dict. Values are never read."""
    allowed = config_field_ids(xml_path)
    if allowed is None:
        return []
    allowed |= set(keep)
    retired = set(retired)
    orphans = sorted(k for k in list(prefs.keys()) if k in retired and k not in allowed)
    removed = []
    for key in orphans:
        try:
            del prefs[key]
            removed.append(key)
        except Exception:
            pass   # one stubborn key must not stop the rest
    return removed
