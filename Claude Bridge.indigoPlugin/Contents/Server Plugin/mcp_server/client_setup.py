#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    client_setup.py
# Description: Claude Code auto-setup run at plugin start - deploys the MCP proxy
#              with the bearer token patched in, and registers it in ~/.mcp.json
#              and ~/.claude/settings.json
# Author:      CliveS & Claude Opus 5.5
# Date:        29-09-2026
# Version:     1.4
#
# Moved out of plugin.py in the 3.0 spring clean so it can be tested against
# temporary folders. Every path comes in as an argument; nothing here imports
# indigo, so a test never touches the real home folder or Indigo install.
#
# 1.1 (24-09-2026): the proxy is written owner-only from the first byte (a
#   0600 temp file renamed into place), where it used to be copied at the
#   bundle's mode, patched, and only then chmodded - a window in which the
#   live token sat in a readable file. The token goes in as a Python string
#   literal (json.dumps), so no character in it can break the source. Every
#   read and write names UTF-8.
#
# 1.2 (25-09-2026): the web server's scheme, host and port are patched into
#   the proxy too, from common/web_address.local_web_server_url() (passed in,
#   as this module does not import indigo). The proxy used to assume http on
#   localhost:8176, so an HTTPS-only or moved web server was unreachable. The
#   host stays "localhost" when the URL names this Mac; with no usable URL the
#   old defaults stand.
#
# 1.3 (29-09-2026): the ~/.mcp.json entry can point Claude Code straight at
#   Indigo's web server over HTTP instead of at the proxy (the Configure
#   setting claude_code_transport). Over HTTP Claude Code speaks MCP
#   2026-07-28 today; through the proxy it still chooses 2025-06-18. The
#   HTTP entry carries no access key: its headersHelper runs the deployed
#   proxy with --headers, so the key stays in that one owner-only file.
#   user_scope_command() gives the matching `claude mcp add-json -s user`
#   line, because the user-level entry in ~/.claude.json is Claude Code's own
#   file, rewritten by every running session, and is not edited from here.
#
# 1.4 (07-12-2026): a start that reads no key keeps the deployed proxy's
#   working key instead of writing the placeholder over it; an unchanged proxy
#   is not rewritten, so "configured" is logged only when something changed;
#   ~/.mcp.json and ~/.claude/settings.json are replaced in one step keeping
#   their mode (a symbolic link is followed and the file it points at is
#   replaced, so the link stays); the settings.json entry is added once, and a user who takes it
#   out is not overruled; an https HTTP entry keeps the certificate's host,
#   and an IPv6 host gets its brackets.

import ipaddress
import json
import os
import re
import shlex
import socket
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urlsplit

from .common.web_address import host_of, is_reflector_host

SERVER_KEY = "indigo-mcp"
PROXY_NAME = "indigo_mcp_proxy.py"
MCP_PATH   = "/message/com.clives.indigoplugin.claudebridge/mcp/"

# How Claude Code reaches the plugin: through the proxy script (every Claude
# Code, and the one that waits out a reboot) or straight over HTTP.
TRANSPORT_SCRIPT = "script"
TRANSPORT_HTTP   = "http"

# The line the token is written into. A rename of that line in the proxy would
# otherwise turn the patch into a silent no-op (see patch_bearer_token). The
# value is a whole double-quoted Python string literal, escapes included, so a
# proxy that was already patched can be patched again.
_TOKEN_LINE = re.compile(r'^(BEARER_TOKEN\s*=\s*)"(?:[^"\\\n]|\\.)*"', re.MULTILINE)

# The web server the proxy talks to: the proxy's defaults, and the lines they
# are written into.
DEFAULT_TARGET = ("http", "localhost", 8176)
_TARGET_LINES = {
    "INDIGO_SCHEME": re.compile(r'^(INDIGO_SCHEME\s*=\s*)"[^"\n]*"', re.MULTILINE),
    "INDIGO_HOST":   re.compile(r'^(INDIGO_HOST\s*=\s*)"[^"\n]*"', re.MULTILINE),
    "INDIGO_PORT":   re.compile(r'^(INDIGO_PORT\s*=\s*)\d+', re.MULTILINE),
}


def _is_loopback(host: str) -> bool:
    if host == "localhost":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def is_this_machine(host: str) -> bool:
    """True if host names this Mac: a loopback name, the Mac's own host name
    (with or without .local), or an address that is on one of its interfaces —
    which is exactly an address a socket can bind to. Best effort: a lookup
    that fails answers False, and the URL's own host is then used."""
    host = (host or "").strip("[]").rstrip(".").lower()
    if not host:
        return False
    if _is_loopback(host):
        return True
    try:
        own = socket.gethostname().lower()
        own_base = own[:-len(".local")] if own.endswith(".local") else own
        if own and host in (own, own_base, f"{own_base}.local"):
            return True
        for family, _type, _proto, _name, sockaddr in socket.getaddrinfo(host, None):
            address = sockaddr[0]
            if _is_loopback(address):
                return True
            with socket.socket(family, socket.SOCK_DGRAM) as probe:
                try:
                    probe.bind((address, 0))
                    return True
                except OSError:
                    continue
    except (OSError, UnicodeError, ValueError):
        return False
    return False


def web_server_target(url: Optional[str]) -> Tuple[str, str, int]:
    """(scheme, host, port) for the proxy from the local web server's URL, or
    DEFAULT_TARGET when there is no usable URL. A Reflector's address is never
    usable here: it leads out to the internet and does not take a local key."""
    try:
        parts = urlsplit(str(url or "").strip())
        scheme = (parts.scheme or "").lower()
        host = parts.hostname
        port = parts.port
    except ValueError:
        return DEFAULT_TARGET
    if scheme not in ("http", "https") or not host or is_reflector_host(host):
        return DEFAULT_TARGET
    if port is None:
        port = 443 if scheme == "https" else 80
    if is_this_machine(host):
        host = "localhost"
    return scheme, host, int(port)


def _patch_target(text: str, target: Tuple[str, str, int], logger) -> str:
    """The proxy source pointed at target. A missing line is warned about and
    left at its default: the proxy still runs, just not with the new value."""
    scheme, host, port = target
    values = {"INDIGO_SCHEME": json.dumps(scheme), "INDIGO_HOST": json.dumps(host),
              "INDIGO_PORT": str(int(port))}
    for name, pattern in _TARGET_LINES.items():
        text, count = pattern.subn(lambda m, v=values[name]: m.group(1) + v, text)
        if not count:
            logger.warning(f"\t⚠️  {name} line not found in the bundled MCP proxy — "
                           f"it keeps its built-in default")
    return text


def scripts_dir_for(install_folder) -> Path:
    """Indigo's shared Scripts folder. getInstallFolderPath() returns the
    VERSIONED folder and the two script folders sit at its parent. A literal
    path once created a bogus Scripts folder on a non-default install root,
    deployed the proxy (carrying the live token) into it, pointed ~/.mcp.json
    at that dead path and logged success."""
    return Path(os.path.dirname(str(install_folder))) / "Scripts"


# Indigo's own marker, documented for secrets.json: an owner adds it to the list
# to turn off the API keys of an Indigo account. It is never itself a key.
KEYS_OFF_MARKER = "do-not-use-api-keys"


def read_iws_token(install_folder, logger) -> Optional[str]:
    """The first access key in Indigo's Preferences/secrets.json.

    "" when there is none, None when the file is there but could not be read,
    and KEYS_OFF_MARKER when that marker is all the list holds, which means
    Indigo accepts no key at all. The shape is checked before anything in it is
    trusted, so junk falls through to the IndigoSecrets.py key rather than
    being written into the proxy."""
    secrets_path = Path(install_folder) / "Preferences" / "secrets.json"
    if not secrets_path.exists():
        return ""
    try:
        data = json.loads(secrets_path.read_text(encoding="utf-8"))
    except Exception as exc:
        logger.warning(f"\tIWS secrets.json read failed: {exc}")
        return None
    entries = [e.strip() for e in data if isinstance(e, str) and e.strip()] \
        if isinstance(data, list) else []
    keys = [e for e in entries if e != KEYS_OFF_MARKER]
    if keys:
        return keys[0]
    return KEYS_OFF_MARKER if entries else ""


def _patch_source(text: str, token: str, logger) -> Optional[str]:
    """The proxy source with the token in it, or None if the line is missing."""
    # json.dumps makes a valid Python string literal of any token: quotes,
    # backslashes and non-ASCII are escaped, so the deployed proxy reads back
    # exactly the token. A callable replacement, so nothing in the token is
    # read as a regex backreference. subn, not sub, so a missing line is
    # noticed instead of deploying the placeholder.
    new_text, count = _TOKEN_LINE.subn(lambda m: m.group(1) + json.dumps(token), text)
    if not count:
        logger.error(
            "[Config] BEARER_TOKEN line not found in the bundled MCP "
            "proxy — the token was NOT patched in and Claude Code will "
            "fail to authenticate. The proxy's token line has been "
            "renamed or removed."
        )
        return None
    return new_text


def write_private(path: Path, text: str) -> None:
    """Write text to path owner-only (0600) from the first byte: a temp file
    created 0600 beside it, then renamed over it. There is never a moment when
    the content sits in a file anyone else can read."""
    path = Path(path)
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.unlink()        # an old temp file would keep its old mode through O_TRUNC
    except FileNotFoundError:
        pass
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.replace(str(tmp), str(path))
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def patch_bearer_token(proxy_path: Path, token: str, logger) -> bool:
    """Write the token into a deployed proxy in place. True only when it went in."""
    try:
        new_text = _patch_source(Path(proxy_path).read_text(encoding="utf-8"), token, logger)
        if new_text is None:
            return False
        write_private(Path(proxy_path), new_text)
        return True
    except Exception as exc:
        logger.error(f"[Config] Bearer token patch failed: {exc}")
        return False


PLACEHOLDER_TOKEN = "REPLACE_AT_INSTALL"


def _deployed_token(dest_proxy: Path) -> str:
    """The real access key already in a deployed proxy, or "" if there is no
    file, no token line, or only the placeholder (or Indigo's keys-off marker,
    which an earlier version could write there)."""
    try:
        match = _TOKEN_LINE.search(Path(dest_proxy).read_text(encoding="utf-8"))
        if not match:
            return ""
        token = json.loads(match.group(0)[len(match.group(1)):])
    except (OSError, ValueError, UnicodeDecodeError):
        return ""
    if not isinstance(token, str) or not token.strip() \
            or token in (PLACEHOLDER_TOKEN, KEYS_OFF_MARKER):
        return ""
    return token


def _same_private_file(path: Path, text: str) -> bool:
    """True when path already holds exactly text and is owner-only."""
    try:
        st = os.stat(path)
        if (st.st_mode & 0o777) != 0o600:
            return False
        return Path(path).read_text(encoding="utf-8") == text
    except (OSError, UnicodeDecodeError):
        return False


def deploy_proxy(bundle_dir, install_folder, fallback_token: str, logger,
                 web_server_url: Optional[str] = None) -> Optional[bool]:
    """Copy the bundled proxy into Indigo's Scripts folder and patch the token
    and the web server's address.

    Returns True when the deployed proxy carries a token, False when it
    carries none, None when the bundle has no proxy to copy. The token comes
    from Indigo's secrets.json first, then from CLAUDEBRIDGE_BEARER_TOKEN in
    IndigoSecrets.py (``fallback_token``). The address comes from
    ``web_server_url`` (web_address.local_web_server_url()), falling back to
    http://localhost:8176."""
    return _deploy_proxy(bundle_dir, install_folder, fallback_token, logger,
                         web_server_url)[0]


def _deploy_proxy(bundle_dir, install_folder, fallback_token: str, logger,
                  web_server_url: Optional[str] = None) -> Tuple[Optional[bool], bool]:
    """deploy_proxy's work. Returns (carries a token, the file changed)."""
    bundle_proxy = Path(bundle_dir) / PROXY_NAME
    if not bundle_proxy.exists():
        logger.warning(f"\t{PROXY_NAME} not found in bundle — skipping proxy setup")
        return None, False
    scripts_dir = scripts_dir_for(install_folder)
    dest_proxy  = scripts_dir / PROXY_NAME
    scripts_dir.mkdir(parents=True, exist_ok=True)
    source = bundle_proxy.read_text(encoding="utf-8")
    target = web_server_target(web_server_url)
    source = _patch_target(source, target, logger)
    if target != DEFAULT_TARGET:
        logger.debug(f"\tMCP proxy points at {target[0]}://{target[1]}:{target[2]}")

    token = read_iws_token(install_folder, logger)
    keys_off = token == KEYS_OFF_MARKER
    unreadable = token is None
    kept = ""
    if keys_off:
        # No key works while the list holds only the marker, the fallback
        # included. Whatever the proxy holds is left for when that changes.
        token = _deployed_token(dest_proxy)
    elif unreadable:
        # The key already in the proxy came from this file, so it is a better
        # guess than IndigoSecrets.py's, which may be a different or older one.
        kept = _deployed_token(dest_proxy)
        token = kept or fallback_token or ""
    elif not token:
        token = fallback_token or ""
    if not token and not keys_off:
        # A start that cannot read a key (secrets.json mid-edit, say) must not
        # take a working key away from a proxy that already has one.
        kept = _deployed_token(dest_proxy)
        token = kept
    patched = False
    if keys_off:
        logger.error(
            "[Config] Indigo's secrets.json holds only \"do-not-use-api-keys\", which "
            "tells Indigo to accept no access key at all, so Claude Code cannot sign in. "
            "Add a key of your own to that list, restart the Indigo Server and Claude "
            "Bridge will use it.")
    elif not token:
        logger.error(
            "[Config] No bearer token available to patch into the MCP proxy. "
            "Indigo IWS Preferences/secrets.json is empty AND "
            "CLAUDEBRIDGE_BEARER_TOKEN is not set in IndigoSecrets.py. "
            "Claude Code will not be able to authenticate. "
            "Generate an IWS bearer token in Indigo (Server -> Web Server -> "
            "Manage Authentication) or add CLAUDEBRIDGE_BEARER_TOKEN to "
            "/Library/Application Support/Perceptive Automation/IndigoSecrets.py."
        )
    if token:
        new_source = _patch_source(source, token, logger)
        if new_source is not None:
            source, patched = new_source, True
        elif _deployed_token(dest_proxy):
            # The bundle's token line is missing: keep the working proxy
            # rather than replace it with one that cannot authenticate.
            return True, False
    if kept and patched:
        why = ("Indigo's secrets.json could not be read" if unreadable else
               "No access key could be read from Indigo's secrets.json or IndigoSecrets.py")
        logger.error(
            f"[Config] {why}, so the MCP proxy keeps the key it already had. Fix "
            f"secrets.json and restart the plugin if that key has changed.")

    # The deployed proxy may hold the live token, so it is written owner-only
    # from the first byte (it used to be copied at the bundle's mode and
    # chmodded afterwards). Unchanged content is not rewritten, so a start
    # that changed nothing says so.
    changed = not _same_private_file(dest_proxy, source)
    if changed:
        write_private(dest_proxy, source)
    _remove_compiled_proxy(scripts_dir, logger)
    return patched and not keys_off, changed


def _remove_compiled_proxy(scripts_dir: Path, logger) -> None:
    """Delete any compiled copy of the proxy in Scripts/__pycache__. Running
    the proxy as a script never writes one, but importing it (an audit, a
    test, an editor) does, and it keeps whatever key the proxy held then,
    long after that key is rotated (finding 164). Never opened, only removed."""
    stem = PROXY_NAME[:-3]
    try:
        stale = sorted((scripts_dir / "__pycache__").glob(f"{stem}.*.pyc"))
    except OSError:
        return
    for pyc in stale:
        try:
            pyc.unlink()
            logger.debug(f"\tRemoved a compiled copy of the MCP proxy: {pyc.name}")
        except OSError as exc:
            logger.warning(f"\tCould not remove {pyc.name} from Scripts/__pycache__ ({exc}); "
                           f"it may hold an old access key")


def normalise_transport(value) -> str:
    """The stored setting as one of the two transports. Anything unknown is
    the script, which works with every Claude Code."""
    return TRANSPORT_HTTP if str(value or "").strip().lower() == TRANSPORT_HTTP else TRANSPORT_SCRIPT


def mcp_entry(proxy_path: Path, transport: str = TRANSPORT_SCRIPT,
              web_server_url: Optional[str] = None) -> dict:
    """The indigo-mcp server entry Claude Code reads, for either transport."""
    if normalise_transport(transport) == TRANSPORT_HTTP:
        scheme, host, port = web_server_target(web_server_url)
        if scheme == "https":
            # Claude Code checks the certificate itself, and Indigo's names
            # the Mac's network name, never "localhost": keep the URL's host.
            try:
                host = urlsplit(str(web_server_url or "")).hostname or host
            except ValueError:
                pass
        if ":" in host:
            host = f"[{host}]"          # an IPv6 literal needs its brackets back
        return {
            "type": "http",
            "url": f"{scheme}://{host}:{port}{MCP_PATH}",
            # Quoted: the path has spaces in it (Application Support).
            "headersHelper": f"python3 {shlex.quote(str(proxy_path))} --headers",
        }
    return {"command": "python3", "args": [str(proxy_path)]}


def user_scope_command(entry: dict) -> str:
    """The Terminal line that makes the user-level indigo-mcp entry match."""
    return f"claude mcp add-json -s user {SERVER_KEY} {shlex.quote(json.dumps(entry))}"


def write_keeping_mode(path: Path, text: str) -> None:
    """Replace a file the user owns in one step (a temp file beside it, then
    os.replace), keeping its mode, so a crash mid-write never leaves it cut
    short. A new file is made owner-only. A symbolic link (a dotfile kept in
    a repository or a synced folder) is followed to the file it points at,
    through any number of links, and that file is replaced: the link stays."""
    path = Path(os.path.realpath(path))
    try:
        mode = os.stat(path).st_mode & 0o777
    except FileNotFoundError:
        mode = 0o600
    tmp = path.with_name(f".{path.name}.{os.getpid()}.tmp")
    try:
        tmp.unlink()
    except FileNotFoundError:
        pass
    fd = os.open(str(tmp), os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(text)
        os.chmod(str(tmp), mode)
        os.replace(str(tmp), str(path))
    except BaseException:
        try:
            tmp.unlink()
        except OSError:
            pass
        raise


def points_elsewhere(existing, web_server_url: Optional[str] = None,
                     reflector_url: Optional[str] = None) -> bool:
    """Whether an indigo-mcp entry was pointed somewhere else by its owner.

    The entries this plugin writes all name its proxy script, as the command
    or as the headersHelper. One that does not is somebody's own. One that does
    but has another machine's address was edited by hand, unless the address is
    the Reflector's: only the plugin put that beside the headersHelper, whose
    local key the Reflector does not take."""
    if not isinstance(existing, dict) or not existing:
        return False
    if "url" not in existing:
        args = existing.get("args")
        words = [existing.get("command"), *(args if isinstance(args, list) else [])]
        return not any(PROXY_NAME in str(w) for w in words)
    if PROXY_NAME not in str(existing.get("headersHelper") or ""):
        return True
    host = host_of(existing.get("url"))
    if not host or is_reflector_host(host, reflector_url) or host == host_of(web_server_url):
        return False
    return not is_this_machine(host)


def update_mcp_json(home, proxy_path: Path, logger, entry: Optional[dict] = None,
                    web_server_url: Optional[str] = None,
                    reflector_url: Optional[str] = None) -> bool:
    """Point the indigo-mcp entry in ~/.mcp.json at the deployed proxy, or at
    the web server over HTTP. True when the file changed; other servers in it
    are left alone, and so is an indigo-mcp entry its owner has pointed
    somewhere else."""
    mcp_json_path = Path(home) / ".mcp.json"
    if entry is None:
        entry = mcp_entry(proxy_path)
    try:
        data = (json.loads(mcp_json_path.read_text(encoding="utf-8"))
                if mcp_json_path.exists() else {})
        existing = data.get("mcpServers", {}).get(SERVER_KEY)
        if existing == entry:
            return False
        if points_elsewhere(existing, web_server_url, reflector_url):
            logger.info(f"\tThe {SERVER_KEY} entry in ~/.mcp.json goes somewhere of your own "
                        f"choosing, so it is left as it is. To have the plugin look after it, "
                        f"take the entry out and reload the plugin.")
            return False
        data.setdefault("mcpServers", {})[SERVER_KEY] = entry
        write_keeping_mode(mcp_json_path, json.dumps(data, indent=2) + "\n")
        return True
    except Exception as exc:
        logger.warning(f"\t⚠️  Could not update ~/.mcp.json: {exc}")
        return False


SETTINGS_MARKER = "claude-settings-entry-added"


def update_claude_settings(home, logger, marker: Optional[Path] = None) -> bool:
    """Add indigo-mcp to enabledMcpjsonServers in ~/.claude/settings.json,
    once. That list is user-level, so it approves a project .mcp.json entry
    of that name in any folder the user trusts. `marker` records that it was
    added (or found): after that a user who takes it out is not overruled at
    the next start. True when the file changed; every other setting is left
    as it was."""
    settings_path = Path(home) / ".claude" / "settings.json"
    try:
        data = (json.loads(settings_path.read_text(encoding="utf-8"))
                if settings_path.exists() else {})
        enabled = data.get("enabledMcpjsonServers", [])
        if SERVER_KEY in enabled:
            _touch(marker)
            return False
        if marker is not None and Path(marker).exists():
            logger.debug(f"\t{SERVER_KEY} was taken out of enabledMcpjsonServers; left out")
            return False
        enabled.append(SERVER_KEY)
        data["enabledMcpjsonServers"] = enabled
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        write_keeping_mode(settings_path, json.dumps(data, indent=2) + "\n")
        _touch(marker)
        return True
    except Exception as exc:
        logger.warning(f"\t⚠️  Could not update ~/.claude/settings.json: {exc}")
        return False


def _touch(marker: Optional[Path]) -> None:
    if marker is None:
        return
    try:
        Path(marker).parent.mkdir(parents=True, exist_ok=True)
        Path(marker).touch()
    except OSError:
        pass


def settings_marker_for(install_folder) -> Path:
    """Where the plugin records that it added the settings.json entry."""
    return (Path(install_folder) / "Preferences" / "Plugins"
            / "com.clives.indigoplugin.claudebridge" / SETTINGS_MARKER)


def setup_claude_code_integration(logger, *, bundle_dir, install_folder, home,
                                  fallback_token: str = "",
                                  web_server_url: Optional[str] = None,
                                  transport: str = TRANSPORT_SCRIPT,
                                  reflector_url: Optional[str] = None) -> List[str]:
    """Everything Claude Code needs to connect, with no Terminal steps: the
    proxy in Indigo's Scripts folder with the token and the web server's
    address in it, and the two dotfile entries. Returns the list of things it
    changed."""
    changed = []
    # Only claim the proxy was configured when the token actually went in -
    # reporting success on the no-token and patch-failed paths is how a broken
    # deployment looks healthy.
    patched, proxy_changed = _deploy_proxy(bundle_dir, install_folder, fallback_token,
                                           logger, web_server_url=web_server_url)
    if patched and proxy_changed:
        changed.append("proxy script")
    # The proxy is deployed for either transport: over HTTP it is what hands
    # Claude Code the access key.
    proxy_path = scripts_dir_for(install_folder) / PROXY_NAME
    entry = mcp_entry(proxy_path, transport, web_server_url)
    if update_mcp_json(home, proxy_path, logger, entry, web_server_url, reflector_url):
        changed.append("~/.mcp.json")
    if update_claude_settings(home, logger, marker=settings_marker_for(install_folder)):
        changed.append("~/.claude/settings.json")

    if changed:
        logger.info(f"\t✅ Claude Code integration configured: {', '.join(changed)}")
        logger.info("\t   Restart Claude Code to activate the indigo-mcp tools")
    else:
        logger.debug("\tClaude Code integration already up to date")
    return changed
