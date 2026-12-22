#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    web_address.py
# Description: The address of Indigo's web server on this Mac. The one place
#              that decides it, for the proxy, the ~/.mcp.json entry, the
#              Plugins menu, the start-up line and server_info.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0
#
# WHY THIS EXISTS
# ---------------
# indigo.server.getWebServerURL() answers with the Reflector's address first
# whenever a Reflector is set up, and only then with this Mac's. Taken as the
# local address, it sent every call from this Mac out to the internet and back,
# with a local key the Reflector does not take, and made the local addresses
# in the menu https on port 443, where nothing listens.
#
# With a Reflector on, Indigo has no call that gives the local address. The
# scheme and port are then read from the settings file Indigo keeps for its
# own server. That file also holds password hashes, so only the named keys
# are looked at and nothing from it is ever logged.

import os
import socket
import xml.etree.ElementTree as ET
from typing import Any, Dict, Optional, Tuple
from urllib.parse import urlsplit

try:
    import indigo
except ImportError:      # unit tests of the plain functions
    indigo = None

DEFAULT_URL       = "http://localhost:8176"
REFLECTOR_DOMAIN  = "indigodomo.net"
SETTINGS_FILE     = "Indigo Server Settings.indiPref"

# Where an address came from: Indigo said so, its settings file did, or
# nothing could be read and Indigo's usual address is assumed.
FROM_INDIGO, FROM_SETTINGS, ASSUMED = "indigo", "settings", "assumed"

_PORT_KEYS  = ("OverrideHttpPortNum", "DefaultHttpPortNum")     # the first usable one counts
_HTTPS_KEY  = "EnableHttpsScheme2"


def host_of(url: Any) -> str:
    """The lower-case host of a URL, or "" when there is none."""
    try:
        host = urlsplit(str(url or "").strip()).hostname
    except ValueError:
        return ""
    return host.rstrip(".").lower() if host else ""


def is_reflector_host(host: str, reflector_url: Any = None) -> bool:
    """True for a host that is an Indigo Reflector: the one in reflector_url
    (which may have a name of its own), or any under indigodomo.net."""
    host = str(host or "").rstrip(".").lower()
    if not host:
        return False
    return (host == host_of(reflector_url) or host == REFLECTOR_DOMAIN
            or host.endswith("." + REFLECTOR_DOMAIN))


def _usable(url: Any) -> bool:
    try:
        parts = urlsplit(str(url or "").strip())
        parts.port                              # raises for a port that is no port
    except ValueError:
        return False
    return parts.scheme.lower() in ("http", "https") and bool(parts.hostname)


def _read_settings(install_folder: Any) -> Dict[str, str]:
    """The port and scheme settings from Indigo's own server settings, and
    nothing else in that file. {} when it cannot be read."""
    path = os.path.join(str(install_folder), "Preferences", SETTINGS_FILE)
    wanted = {*_PORT_KEYS, _HTTPS_KEY}
    found: Dict[str, str] = {}
    try:
        for _event, element in ET.iterparse(path):
            if element.tag in wanted:
                found[element.tag] = (element.text or "").strip()
            element.clear()
    except (OSError, ET.ParseError, ValueError):
        return {}
    return found


def _port_from(settings: Dict[str, str]) -> Optional[int]:
    for key in _PORT_KEYS:
        text = settings.get(key, "")
        if text.isascii() and text.isdigit() and 0 < int(text) < 65536:
            return int(text)
    return None


def network_name() -> str:
    """This Mac's name as another machine on the home network would use it.
    A bare name gets ".local", the form Bonjour answers to. "" if unknown."""
    try:
        name = socket.gethostname().strip().rstrip(".")
    except OSError:
        return ""
    if not name or name.lower() == "localhost":
        return ""
    return name if "." in name else f"{name}.local"


def _ask_indigo(method: str) -> Any:
    try:
        return getattr(indigo.server, method)()
    except Exception:
        return None


def local_web_server() -> Tuple[str, str]:
    """(address, where it came from). Never a Reflector's address."""
    url = _ask_indigo("getWebServerURL")
    if _usable(url) and not is_reflector_host(host_of(url), _ask_indigo("getReflectorURL")):
        return str(url).strip(), FROM_INDIGO
    install_folder = _ask_indigo("getInstallFolderPath")
    settings = _read_settings(install_folder) if install_folder else {}
    port = _port_from(settings)
    if port is None:
        return DEFAULT_URL, ASSUMED
    if settings.get(_HTTPS_KEY, "").lower() == "true":
        # Indigo's certificate most likely names the Mac, not "localhost".
        return f"https://{network_name() or 'localhost'}:{port}", FROM_SETTINGS
    return f"http://localhost:{port}", FROM_SETTINGS


def local_web_server_url() -> str:
    """The address of Indigo's web server on this Mac."""
    return local_web_server()[0]
