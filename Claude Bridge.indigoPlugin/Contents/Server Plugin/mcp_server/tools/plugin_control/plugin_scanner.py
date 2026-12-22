"""
Plugin Scanner Utility

Scans the Indigo plugins directory and extracts plugin metadata.
"""

import difflib
import glob
import logging
import os
import plistlib
import re
from typing import Any, Dict, List, Optional, Tuple

from ...common.text_safety import short_label

try:
    import indigo
except ImportError:
    indigo = None

_BUNDLE_SUFFIX = ".indigoPlugin"
DISABLED_FOLDER = "Plugins (Disabled)"
# How many plugins a refusal names when a short name fits a great many.
_MATCHES_LISTED = 10


def folder_stem(bundle_path: str) -> str:
    """The bundle's folder name without ".indigoPlugin"."""
    name = os.path.basename(str(bundle_path).rstrip("/"))
    if name.lower().endswith(_BUNDLE_SUFFIX.lower()):
        name = name[:-len(_BUNDLE_SUFFIX)]
    return name


def bundle_paths(folder: str) -> List[str]:
    """Every .indigoPlugin in one folder, in name order.

    include_hidden: Indigo's own plugins live in dot-folders
    (".Z-Wave.indigoPlugin", ".Web Server.indigoPlugin"), which a plain glob
    skips, so get_plugin_status and restart_plugin answered "not found" for
    the Z-Wave plugin (3.0.2)."""
    return sorted(glob.glob(os.path.join(glob.escape(folder), "*" + _BUNDLE_SUFFIX),
                            include_hidden=True))


def read_bundle(bundle_path: str) -> Dict[str, str]:
    """{"id", "name", "version"} from a bundle's Info.plist, as it is on disk
    now. Raises when the file cannot be read or parsed; "id" is "" when the
    file gives none.

    Indigo displays PluginVersion, not CFBundleVersion (which is the bundle
    layout version and stays at 1.0.0), so that comes first.
    """
    with open(os.path.join(bundle_path, "Contents", "Info.plist"), "rb") as f:
        plist = plistlib.load(f)
    name = plist.get("CFBundleDisplayName") or plist.get("CFBundleName")
    version = plist.get("PluginVersion") or plist.get("CFBundleVersion", "Unknown")
    return {"id": str(plist.get("CFBundleIdentifier") or ""),
            "name": str(name or folder_stem(bundle_path)),
            "version": str(version)}


def bundles_on_disk(plugins_dir: str) -> List[Dict[str, Any]]:
    """Every bundle in the Plugins folder and in "Plugins (Disabled)" beside it,
    the live folder first. Read from the files alone. A bundle whose Info.plist
    cannot be read is still listed, by its folder name and with a blank id."""
    disabled = os.path.join(os.path.dirname(plugins_dir.rstrip("/")), DISABLED_FOLDER)
    rows = []
    for folder in (plugins_dir, disabled):
        real = os.path.realpath(folder)
        for path in bundle_paths(folder):
            # A link that leads out of the folder is not one of its plugins.
            if not os.path.isdir(path) or \
                    not os.path.realpath(path).startswith(real + os.sep):
                continue
            try:
                facts = read_bundle(path)
            except Exception:                                      # noqa: BLE001
                facts = {"id": "", "name": folder_stem(path), "version": ""}
            rows.append({**facts, "path": path})
    return rows


def _squash(text: str) -> str:
    """A name with its case, spaces, hyphens, underscores and dots taken out."""
    return re.sub(r"[\s_.\-]+", "", str(text).lower())


def find_plugin(plugins: List[Dict[str, Any]], wanted: Any,
                partial: bool = True) -> Tuple[Optional[Dict[str, Any]], str]:
    """The one plugin a caller means by a bundle id, a display name or a folder
    name. Every tool that takes a plugin comes through here.

    An exact match wins, then one that differs only in case, spaces, hyphens or
    underscores, then (unless partial is False) part of a name. Returns (entry,
    ""), or (None, why): two different plugins that fit equally well are
    refused with their ids, never guessed between. `plugins` lists the live
    folder first, so a copy of the same id in the disabled folder loses to it.
    """
    text = str(wanted if wanted is not None else "").strip()
    if text.lower().endswith(_BUNDLE_SUFFIX.lower()):
        text = folder_stem(text)
    if not text:
        return None, "Give the plugin's bundle id, its name or its folder name."
    low, squashed = text.lower(), _squash(text)

    def names(p):
        stem = folder_stem(p.get("path") or "")
        return [n for n in (str(p.get("name") or ""), stem, stem.lstrip(".")) if n]

    tests = [
        lambda p: p["id"] == text,
        lambda p: p["id"].lower() == low,
        lambda p: any(n == text for n in names(p)),
        lambda p: any(n.lower() == low for n in names(p)),
        lambda p: bool(squashed) and any(_squash(n) == squashed for n in names(p)),
    ]
    if partial:
        tests.append(lambda p: low in p["id"].lower() or any(
            low in n.lower() or (squashed and squashed in _squash(n)) for n in names(p)))
    for test in tests:
        hits: Dict[str, Dict[str, Any]] = {}
        for p in plugins:
            if test(p):
                hits.setdefault(p["id"] or p.get("path") or p.get("name", ""), p)
        if len(hits) == 1:
            return next(iter(hits.values())), ""
        if hits:
            listed = sorted(f"{p.get('name')} ({p['id'] or os.path.basename(p.get('path') or '')})"
                            for p in hits.values())
            more = len(listed) - _MATCHES_LISTED
            return None, (f"'{text}' matches several plugins: {', '.join(listed[:_MATCHES_LISTED])}"
                          + (f" and {more} more" if more > 0 else "") + ". Give the bundle id.")

    known = {n.lower(): p for p in plugins for n in names(p)}
    near = list(dict.fromkeys(
        str(known[n].get("name"))
        for n in difflib.get_close_matches(low, list(known), n=5, cutoff=0.5)))[:3]
    return None, (f"Plugin '{short_label(text)}' not found among the installed plugins."
                  + (f" The nearest names are: {', '.join(near)}." if near else ""))


class PluginScanner:
    """Scanner for Indigo plugin directories"""

    def __init__(self, logger: logging.Logger):
        """
        Initialize the plugin scanner.

        Args:
            logger: Logger instance for logging
        """
        self.logger = logger

    def scan_plugins(
        self, install_path: str, include_disabled: bool = False
    ) -> List[Dict]:
        """
        Scan Indigo plugins directory and return plugin metadata.

        Args:
            install_path: Indigo installation path (from indigo.server.getInstallFolderPath())
            include_disabled: Whether to include disabled plugins

        Returns:
            List of plugin dictionaries with metadata
        """
        plugins = []

        # Scan enabled plugins directory
        enabled_path = os.path.join(install_path, "Plugins")
        if os.path.exists(enabled_path):
            enabled_plugins = self._scan_directory(enabled_path, enabled=True)
            plugins.extend(enabled_plugins)
            self.logger.debug(
                f"Found {len(enabled_plugins)} enabled plugins in {enabled_path}"
            )

        # Scan disabled plugins directory if requested
        if include_disabled:
            disabled_path = os.path.join(install_path, DISABLED_FOLDER)
            if os.path.exists(disabled_path):
                disabled_plugins = self._scan_directory(disabled_path, enabled=False)
                plugins.extend(disabled_plugins)
                self.logger.debug(
                    f"Found {len(disabled_plugins)} disabled plugins in {disabled_path}"
                )

        plugins = self._one_row_per_id(plugins)

        # A plugin can sit in the enabled Plugins/ directory yet be disabled via
        # the Indigo API (the user turned it off without moving the bundle).
        # _parse_plugin_bundle resolves that authoritative state into 'enabled',
        # so honour include_disabled=False by dropping anything actually disabled.
        if not include_disabled:
            plugins = [p for p in plugins if p.get("enabled")]

        self.logger.debug(f"Total plugins scanned: {len(plugins)}")
        return plugins

    @staticmethod
    def _one_row_per_id(plugins: List[Dict]) -> List[Dict]:
        """Indigo knows one plugin per id, so a second bundle with the same id
        (an old copy in the disabled folder) is left out. Without this it was
        listed as enabled, with the wrong version, beside the real one. Indigo
        says which of the two it uses; when it cannot, the first one stays."""
        by_id: Dict[str, List[Dict]] = {}
        for p in plugins:
            by_id.setdefault(p["id"], []).append(p)
        rows = []
        for pid, same in by_id.items():
            chosen = same[0]
            if len(same) > 1 and indigo:
                try:
                    used = os.path.realpath(indigo.server.getPlugin(pid).pluginFolderPath)
                    chosen = next((p for p in same
                                   if os.path.realpath(p["path"]) == used), chosen)
                except Exception:                                  # noqa: BLE001
                    pass
            rows.append(chosen)
        return rows

    def _scan_directory(self, directory_path: str, enabled: bool) -> List[Dict]:
        """
        Scan a specific directory for .indigoPlugin bundles.

        Args:
            directory_path: Path to scan for plugins
            enabled: Whether plugins in this directory are enabled

        Returns:
            List of plugin dictionaries
        """
        plugins = []

        for bundle_path in bundle_paths(directory_path):
            try:
                plugin_info = self._parse_plugin_bundle(bundle_path, enabled)
                if plugin_info:
                    plugins.append(plugin_info)
            except Exception as e:
                self.logger.warning(
                    f"Failed to parse plugin bundle {bundle_path}: {e}"
                )
                continue

        return plugins

    def _parse_plugin_bundle(
        self, bundle_path: str, enabled: bool
    ) -> Optional[Dict]:
        """
        Parse a plugin bundle and extract metadata.

        Args:
            bundle_path: Path to .indigoPlugin bundle
            enabled: Whether plugin is enabled

        Returns:
            Plugin metadata dictionary or None if parsing failed
        """
        # Read Info.plist
        info_plist_path = os.path.join(bundle_path, "Contents", "Info.plist")
        if not os.path.exists(info_plist_path):
            self.logger.debug(
                f"Info.plist not found at {info_plist_path}, skipping bundle"
            )
            return None

        try:
            facts = read_bundle(bundle_path)
        except Exception as e:
            self.logger.warning(f"Failed to read Info.plist at {info_plist_path}: {e}")
            return None

        plugin_id = facts["id"]
        if not plugin_id:
            self.logger.debug(
                f"No CFBundleIdentifier in {info_plist_path}, skipping bundle"
            )
            return None

        # Check actual enabled status via Indigo API (if available)
        actual_enabled = enabled
        if indigo:
            try:
                plugin = indigo.server.getPlugin(plugin_id)
                actual_enabled = plugin.isEnabled()
            except Exception as e:
                self.logger.debug(
                    f"Could not check enabled status for {plugin_id}: {e}"
                )

        return {
            "id": plugin_id,
            "name": facts["name"],
            "version": facts["version"],
            "enabled": actual_enabled,
            "path": bundle_path,
        }

