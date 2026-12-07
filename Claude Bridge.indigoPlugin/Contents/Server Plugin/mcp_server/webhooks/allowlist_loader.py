"""
Builds the egress Allowlist from its sources, re-read fresh on every call.

Sources are UNIONed (any one can grant a host):
  1. static_entries / static_http_entries — captured by the plugin at startup /
     config-save from IndigoSecrets.WEBHOOK_ALLOWLIST and the PluginConfig field.
  2. webhook_allowlist.json (optional) in the plugin's Preferences folder — read
     LIVE here, so an operator can add a destination without a plugin restart.
     Shape: {"allow_hosts": [...], "allow_http_hosts": [...], "allow_extra_cidrs": [...]}.

Fail-closed: a missing/corrupt JSON file is ignored (we fall back to the static
entries — narrower, never wider). An entirely empty result means deny-all, which
the handler reports clearly at registration time.

Original ClaudeBridge implementation, stdlib only.
"""

import json
import logging
import os
from typing import List, Optional, Sequence

from ..security.egress_guard import Allowlist

_logger = logging.getLogger("Plugin")


def _string_list(data: dict, field: str) -> List[str]:
    """The field as a list of strings. Anything else in it is skipped and
    logged, never allowed to break every delivery."""
    value = data.get(field, [])
    if value in (None, ""):
        return []
    if not isinstance(value, list):
        _logger.error(f"webhook_allowlist.json: '{field}' is not a list; ignoring it")
        return []
    good = [v for v in value if isinstance(v, str)]
    if len(good) != len(value):
        _logger.error(f"webhook_allowlist.json: {len(value) - len(good)} entr(ies) in "
                      f"'{field}' are not text; ignoring them")
    return good


def load_allowlist(
    static_entries: Optional[Sequence[str]] = None,
    static_http_entries: Optional[Sequence[str]] = None,
    json_path: Optional[str] = None,
) -> Allowlist:
    """Return a freshly-built Allowlist unioning the static entries with the
    on-disk JSON file (if present)."""
    static: List[str] = list(static_entries or [])
    static_http: List[str] = list(static_http_entries or [])
    entries, http_entries = list(static), list(static_http)

    if json_path and os.path.exists(json_path):
        try:
            with open(json_path, "r", encoding="utf-8") as f:
                data = json.load(f)
            if not isinstance(data, dict):
                raise ValueError(f"its top level is a {type(data).__name__}, not an object")
            entries += _string_list(data, "allow_hosts")
            entries += _string_list(data, "allow_extra_cidrs")
            http_entries += _string_list(data, "allow_http_hosts")
        except Exception as e:
            # Fail-closed: ignore a bad file, keep only the static entries.
            _logger.error(f"webhook_allowlist.json unreadable ({e}); ignoring it")
            entries, http_entries = list(static), list(static_http)

    try:
        return Allowlist.from_entries(entries, http_entries)
    except Exception as e:
        _logger.error(f"webhook_allowlist.json could not be used ({type(e).__name__}); "
                      f"using the allow-list from the plugin settings only")
        return Allowlist.from_entries(static, static_http)
