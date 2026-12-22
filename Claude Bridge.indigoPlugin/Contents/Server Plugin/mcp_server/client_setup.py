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
import unicodedata
from pathlib import Path
from typing import List, Optional, Tuple
from urllib.parse import urlsplit

from .common.web_address import host_of, is_reflector_host
from .security.scope_manager import is_placeholder_key

SERVER_KEY = "indigo-mcp"
PROXY_NAME = "indigo_mcp_proxy.py"
GUIDE_URL  = "https://highsteads.github.io/ClaudeBridge/getting-started.html"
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


_VERSION_LINE = re.compile(r'^(PROXY_VERSION\s*=\s*)"[^"\n]*"', re.MULTILINE)


def _patch_version(text: str, version: str, logger) -> str:
    """The proxy source with the version of the plugin that writes it. The copy
    sends it with every request, so an old one can be named (common/proxy_seen)."""
    new_text, count = _VERSION_LINE.subn(lambda m: m.group(1) + json.dumps(str(version)), text)
    if not count:
        logger.warning("\t⚠️  PROXY_VERSION line not found in the bundled MCP proxy — "
                       "it cannot say which version it is")
    return new_text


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


def _keys_in(data) -> List[Tuple[int, str]]:
    """(its place in the list, the key) for each piece of text in secrets.json.
    The place counts every entry, so the number is the one its owner sees."""
    return [(place, entry.strip()) for place, entry in enumerate(data, start=1)
            if isinstance(entry, str) and entry.strip()]


def read_iws_token(install_folder, logger, refused: Optional[list] = None) -> Optional[str]:
    """The first access key in Indigo's Preferences/secrets.json.

    "" when there is none, None when the file is there but could not be read,
    and KEYS_OFF_MARKER when that marker is all the list holds, which means
    Indigo accepts no key at all. The shape is checked before anything in it is
    trusted: a file that is not a list counts as one that could not be read. A
    key that cannot be used is passed over, and said; its place goes in
    `refused`. An example key further down the list is said as well: Indigo
    accepts every key in it."""
    secrets_path = Path(install_folder) / "Preferences" / "secrets.json"
    if not secrets_path.exists():
        return ""
    try:
        data = json.loads(secrets_path.read_text(encoding="utf-8"))
    except OSError as exc:
        logger.warning(f"\tIndigo's secrets.json could not be read: {exc.strerror} "
                       f"({secrets_path})")
        return None
    except ValueError:
        # Not the error's own text: it can quote the file, which holds keys.
        logger.warning(f"\tIndigo's secrets.json is not valid JSON ({secrets_path}). "
                       f"{SECRETS_SHAPE}")
        return None
    if not isinstance(data, list):
        logger.warning(f"\tIndigo's secrets.json is not a list of keys ({secrets_path}). "
                       f"{SECRETS_SHAPE}")
        return None
    entries = _keys_in(data)
    if entries and all(e == KEYS_OFF_MARKER for _, e in entries):
        return KEYS_OFF_MARKER
    found = ""
    for place, entry in entries:
        if entry == KEYS_OFF_MARKER or (found and not _is_published(entry)):
            continue
        if usable_key(entry, _KEY_AT.format(place), logger):
            found = entry
        elif refused is not None:
            refused.append(place)
    return found


def warn_of_example_keys(install_folder, logger) -> None:
    """Say so when Indigo's secrets.json holds a published example key, on a
    Mac whose owner sets Claude Code up by hand: Indigo accepts it there too.
    Nothing else about the file is Claude Bridge's business then."""
    path = Path(install_folder) / "Preferences" / "secrets.json"
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, RecursionError):
        return
    for place, entry in _keys_in(data) if isinstance(data, list) else []:
        if _is_published(entry):
            usable_key(entry, _KEY_AT.format(place), logger)


_KEY_AT = "Key {} in Indigo's secrets.json"


SECRETS_SHAPE = 'It should hold a list with a key in it, like ["REPLACE_WITH_A_LONG_RANDOM_KEY"].'

# Printed in this guide as an example key until 3.15.0, so anyone may know it.
_PUBLISHED_KEYS = frozenset({"a-long-random-phrase-of-your-own"})


def _is_published(key: str) -> bool:
    return is_placeholder_key(key) or key in _PUBLISHED_KEYS


def usable_key(key: str, where: str, logger) -> bool:
    """Whether a key can go into the proxy. One that cannot is an ERROR that
    says where it is and never what it is."""
    if _is_published(key):
        logger.error(
            f"[Config] {where} is an example from the guide or a starter file, not a key of "
            f"your own. Indigo's web server accepts it all the same, from anyone who has read "
            f"the example: take it out, put a random key in its place and restart the Indigo "
            f"Server. Step 3 of {GUIDE_URL} shows how. Until then a Claude that signs in with it "
            f"already goes on doing so, and Claude Bridge sets no new one up with it.")
        return False
    if any(unicodedata.category(ch) == "Cc" for ch in key):
        logger.error(
            f"[Config] {where} has a line break or another control character inside it, which "
            f"cannot be sent to a web server, so Claude cannot sign in with it. Take the "
            f"character out and restart the plugin.")
        return False
    return True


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


def _deployed_token(dest_proxy: Path, example_too: bool = False) -> str:
    """The real access key already in a deployed proxy, or "" if there is no
    file, no token line, or only the placeholder (or Indigo's keys-off marker,
    which an earlier version could write there). An example key counts only
    with example_too: it works while it stands in secrets.json."""
    try:
        match = _TOKEN_LINE.search(Path(dest_proxy).read_text(encoding="utf-8"))
        if not match:
            return ""
        token = json.loads(match.group(0)[len(match.group(1)):])
    except (OSError, ValueError, UnicodeDecodeError):
        return ""
    token = token.strip() if isinstance(token, str) else ""
    if (not token or token in (KEYS_OFF_MARKER, PLACEHOLDER_TOKEN)
            or (_is_published(token) and not example_too)
            or any(unicodedata.category(ch) == "Cc" for ch in token)):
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
                 web_server_url: Optional[str] = None,
                 plugin_version: str = "") -> Optional[bool]:
    """Copy the bundled proxy into Indigo's Scripts folder and patch the token
    and the web server's address.

    Returns True when the deployed proxy carries a token, False when it
    carries none, None when the bundle has no proxy to copy. The token comes
    from Indigo's secrets.json first, then from CLAUDEBRIDGE_BEARER_TOKEN in
    IndigoSecrets.py (``fallback_token``). The address comes from
    ``web_server_url`` (web_address.local_web_server_url()), falling back to
    http://localhost:8176."""
    return _deploy_proxy(bundle_dir, install_folder, fallback_token, logger,
                         web_server_url, plugin_version)[0]


def _deploy_proxy(bundle_dir, install_folder, fallback_token: str, logger,
                  web_server_url: Optional[str] = None,
                  plugin_version: str = "") -> Tuple[Optional[bool], bool]:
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
    if plugin_version:
        source = _patch_version(source, plugin_version, logger)
    if target != DEFAULT_TARGET:
        logger.debug(f"\tMCP proxy points at {target[0]}://{target[1]}:{target[2]}")

    fallback_token = str(fallback_token or "").strip()
    if fallback_token and not usable_key(
            fallback_token, "CLAUDEBRIDGE_BEARER_TOKEN in IndigoSecrets.py", logger):
        fallback_token = ""
    refused: list = []
    token = read_iws_token(install_folder, logger, refused)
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
        kept = _deployed_token(dest_proxy, example_too=True)
        token = kept or fallback_token or ""
    elif not token:
        token = fallback_token or ""
    if not token and not keys_off:
        # A start that cannot read a key (secrets.json mid-edit, say) must not
        # take a working key away from a proxy that already has one, and nor
        # must one that finds the guide's example: that has had its own ERROR.
        kept = _deployed_token(dest_proxy, example_too=bool(refused))
        token = kept
    patched = False
    if keys_off:
        logger.error(
            "[Config] Indigo's secrets.json holds only \"do-not-use-api-keys\", which "
            "tells Indigo to accept no access key at all, so Claude Code cannot sign in. "
            "Add a key of your own to that list, restart the Indigo Server and Claude "
            "Bridge will use it.")
    elif not token and not refused:
        # A key that was refused has had its own ERROR, with what to do.
        secrets_path = Path(install_folder) / "Preferences" / "secrets.json"
        example = '["REPLACE_WITH_A_LONG_RANDOM_KEY"]'
        todo = (f"{secrets_path} is there but gives no key. Put {example} in it"
                if secrets_path.exists() else
                f"Make a plain text file at {secrets_path} with one line in it, {example}")
        logger.error(
            f"[Config] No bearer token available: Claude cannot sign in to Indigo until there "
            f"is an access key. {todo}, with a random key of your own in place of those words, "
            f"and restart the Indigo Server. Step 3 of {GUIDE_URL} shows how to make a key, and "
            f"the other way, with a key from your Indigo account.")
    if token:
        new_source = _patch_source(source, token, logger)
        if new_source is not None:
            source, patched = new_source, True
        elif _deployed_token(dest_proxy):
            # The bundle's token line is missing: keep the working proxy
            # rather than replace it with one that cannot authenticate.
            return True, False
    if kept and patched and not refused:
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
            # Claude Code checks the certificate itself, and Indigo's most likely names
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


class Once:
    """Whether the plugin has put its entry in a file, kept by `keep(done, told)`
    where a restart does not lose it. An entry that has gone since from a file
    that is otherwise in order was taken out on purpose, and stays out. `told`
    is whether its owner has been told so."""

    def __init__(self, was_done: bool = False, keep=None, told: bool = False):
        self.was_done, self.told = bool(was_done), bool(told)
        self._keep = keep

    def _set(self, done: bool, told: bool) -> None:
        if (done, told) != (self.was_done, self.told):
            self.was_done, self.told = done, told
            if self._keep is not None:
                self._keep(done, told)

    def note(self) -> None:
        """The entry is there."""
        self._set(True, False)

    def forget(self) -> None:
        """What was put in is lost with the file, so put it in again."""
        self._set(False, False)

    def first_telling(self) -> bool:
        """True the first time since the entry went."""
        first = not self.told
        self._set(self.was_done, True)
        return first


def _load_dotfile(path: Path, shown: str, field: str, kind: type, logger,
                  once: Once) -> Optional[dict]:
    """One of Claude Code's settings files as a dict whose `field`, if it has
    one, is of `kind`. {} when there is no file. None, after a warning that
    says what was expected, for a file that is anything else: it is somebody's
    own, so it is never replaced on a guess. With no file, or one that holds
    nothing of use, our entry was not taken out: it went with the rest (or this
    is a new Mac), so `once` forgets it and it is put in when there is a file."""
    expected = (f'{{"{field}": {{}}}}' if kind is dict else f'{{"{field}": []}}')
    try:
        if not path.exists():
            once.forget()
            return {}
        text = path.read_text(encoding="utf-8-sig")
        if not text.strip():
            problem = "it is empty"
        else:
            data = json.loads(text)
            if isinstance(data, dict) and isinstance(data.get(field, kind()), kind):
                return data
            problem = (f'its "{field}" is not {"an object" if kind is dict else "a list"}'
                       if isinstance(data, dict) else "it does not hold a JSON object")
    except (ValueError, RecursionError) as exc:
        line = f" (see line {exc.lineno})" if isinstance(exc, json.JSONDecodeError) else ""
        problem = f"it is not valid JSON{line}"
    except OSError as exc:
        problem = f"it could not be read ({exc.strerror})"
        expected = ""
    if expected:
        once.forget()           # the file could be read, and our entry is not in it
    logger.warning(
        f"\t⚠️  Could not update {shown}: {problem}, so it is left as it is and Claude Code is "
        f"not set up there."
        + (f" Claude Code expects something like {expected}. Put the file right, or delete it "
           f"if you do not need it, and reload the plugin." if expected else
           " Fix that and reload the plugin."))
    return None


# The fields of an entry that belong to one way of connecting and mean nothing,
# or the wrong thing, in the other. Every other field is the owner's to keep.
_SCRIPT_FIELDS = ("command", "args")
_HTTP_FIELDS   = ("url", "headersHelper")


def _own_command(existing: dict, proxy_path: Path) -> Optional[dict]:
    """The owner's own command and args when they still run our proxy script (a
    python3 of their choosing, an option before the script), with the script's
    path brought up to date. None when they do not."""
    command, args = existing.get("command"), existing.get("args")
    if not (isinstance(command, str) and command and isinstance(args, list)
            and any(os.path.basename(str(a)) == PROXY_NAME for a in args)):
        return None
    return {"command": command,
            "args": [str(proxy_path) if os.path.basename(str(a)) == PROXY_NAME else a
                     for a in args]}


def merged_entry(existing, entry: dict, proxy_path: Path) -> dict:
    """The entry to write over the one that is there: ours in the fields that
    are ours, and whatever else its owner has added (env, a timeout) kept."""
    if not isinstance(existing, dict):
        return dict(entry)
    over_http = "url" in entry
    dropped = _SCRIPT_FIELDS if over_http else _HTTP_FIELDS
    merged = {k: v for k, v in existing.items() if k not in dropped}
    if not over_http:
        if merged.get("type") != "stdio":
            merged.pop("type", None)
        return {**merged, **(_own_command(existing, proxy_path) or entry)}
    merged.update(entry)
    helper = str(existing.get("headersHelper") or "")
    if str(proxy_path) in helper and "--headers" in helper:
        merged["headersHelper"] = existing["headersHelper"]
    return merged


def update_mcp_json(home, proxy_path: Path, logger, entry: Optional[dict] = None,
                    web_server_url: Optional[str] = None,
                    reflector_url: Optional[str] = None,
                    once: Optional[Once] = None) -> str:
    """Point the indigo-mcp entry in ~/.mcp.json at the deployed proxy, or at
    the web server over HTTP. "added" or "updated" when the file changed, else
    "". Other servers in it are left alone, and so are the fields the owner
    has added to ours, an entry they have pointed somewhere else, and one they
    have taken out (`once`)."""
    mcp_json_path = Path(home) / ".mcp.json"
    if entry is None:
        entry = mcp_entry(proxy_path)
    once = once or Once()
    data = _load_dotfile(mcp_json_path, "~/.mcp.json", "mcpServers", dict, logger, once)
    if data is None:
        return ""
    try:
        existing = data.get("mcpServers", {}).get(SERVER_KEY)
        if existing is None and once.was_done:
            say = logger.info if once.first_telling() else logger.debug
            say(f"\tThe {SERVER_KEY} entry has been taken out of ~/.mcp.json, so Claude Bridge "
                f"leaves it out. To have it back, untick Auto-configure Claude Code under "
                f"Configure and save, then tick it and save again.")
            return ""
        if points_elsewhere(existing, web_server_url, reflector_url):
            logger.debug(f"\tThe {SERVER_KEY} entry in ~/.mcp.json goes somewhere of your own "
                        f"choosing, so it is left as it is. To have the plugin look after it, "
                        f"untick Auto-configure Claude Code under Configure and save, take the "
                        f"entry out, then tick the box and save again.")
            return ""
        wanted = merged_entry(existing, entry, proxy_path)
        if existing == wanted:
            once.note()
            return ""
        data.setdefault("mcpServers", {})[SERVER_KEY] = wanted
        write_keeping_mode(mcp_json_path, json.dumps(data, indent=2) + "\n")
        once.note()
        return "added" if existing is None else "updated"
    except Exception as exc:
        logger.warning(f"\t⚠️  Could not update ~/.mcp.json: {exc}")
        return ""


SETTINGS_MARKER = "claude-settings-entry-added"


def update_claude_settings(home, logger, marker: Optional[Path] = None) -> bool:
    """Add indigo-mcp to enabledMcpjsonServers in ~/.claude/settings.json,
    once. That list is user-level, so it approves a project .mcp.json entry
    of that name in any folder the user trusts. `marker` records that it was
    added (or found): after that a user who takes it out is not overruled at
    the next start. True when the file changed; every other setting is left
    as it was."""
    settings_path = Path(home) / ".claude" / "settings.json"
    once = _once_by_marker(marker)
    data = _load_dotfile(settings_path, "~/.claude/settings.json", "enabledMcpjsonServers",
                         list, logger, once)
    if data is None:
        return False
    try:
        enabled = data.get("enabledMcpjsonServers", [])
        if SERVER_KEY in enabled:
            once.note()
            return False
        if once.was_done:
            logger.debug(f"\t{SERVER_KEY} was taken out of enabledMcpjsonServers; left out")
            return False
        enabled.append(SERVER_KEY)
        data["enabledMcpjsonServers"] = enabled
        settings_path.parent.mkdir(parents=True, exist_ok=True)
        write_keeping_mode(settings_path, json.dumps(data, indent=2) + "\n")
        once.note()
        return True
    except Exception as exc:
        logger.warning(f"\t⚠️  Could not update ~/.claude/settings.json: {exc}")
        return False


def _once_by_marker(marker: Optional[Path]) -> Once:
    """A Once kept as an empty file that is there when the entry was put in."""
    if marker is None:
        return Once()
    marker = Path(marker)

    def _keep(done: bool, _told: bool) -> None:
        try:
            if done:
                marker.parent.mkdir(parents=True, exist_ok=True)
                marker.touch()
            else:
                marker.unlink(missing_ok=True)
        except OSError:
            pass

    return Once(marker.exists(), _keep)


def settings_marker_for(install_folder) -> Path:
    """Where the plugin records that it added the settings.json entry."""
    return (Path(install_folder) / "Preferences" / "Plugins"
            / "com.clives.indigoplugin.claudebridge" / SETTINGS_MARKER)


def setup_claude_code_integration(logger, *, bundle_dir, install_folder, home,
                                  fallback_token: str = "",
                                  web_server_url: Optional[str] = None,
                                  transport: str = TRANSPORT_SCRIPT,
                                  reflector_url: Optional[str] = None,
                                  plugin_version: str = "",
                                  mcp_json_once: Optional[Once] = None,
                                  start_afresh: bool = False) -> List[str]:
    """Everything Claude Code needs to connect, with no Terminal steps: the
    proxy in Indigo's Scripts folder with the token and the web server's
    address in it, and the two dotfile entries. Each entry is put in once and
    a removal is respected (a file that has gone altogether is not one), unless `start_afresh` (the owner has just turned
    the setting back on). Returns the list of things it changed."""
    changed = []
    done = []           # the same, in words for the log
    marker = settings_marker_for(install_folder)
    if start_afresh:
        if mcp_json_once is not None:
            mcp_json_once.forget()
        _once_by_marker(marker).forget()
    # Only claim the proxy was configured when the token actually went in -
    # reporting success on the no-token and patch-failed paths is how a broken
    # deployment looks healthy.
    patched, proxy_changed = _deploy_proxy(bundle_dir, install_folder, fallback_token,
                                           logger, web_server_url=web_server_url,
                                           plugin_version=plugin_version)
    if patched and proxy_changed:
        changed.append("proxy script")
        done.append("the go-between script written")
    # The proxy is deployed for either transport: over HTTP it is what hands
    # Claude Code the access key.
    proxy_path = scripts_dir_for(install_folder) / PROXY_NAME
    entry = mcp_entry(proxy_path, transport, web_server_url)
    outcome = update_mcp_json(home, proxy_path, logger, entry, web_server_url, reflector_url,
                              once=mcp_json_once)
    if outcome:
        changed.append("~/.mcp.json")
        done.append(f"entry {outcome} in ~/.mcp.json")
        if (normalise_transport(transport) == TRANSPORT_HTTP
                and web_server_target(web_server_url)[:2] == ("https", "localhost")):
            logger.warning(
                "\t⚠️  Claude Code is set to connect straight to Indigo over https. It checks the "
                "web server's certificate itself, and refuses one this Mac does not trust, which "
                "Indigo's own may be. If indigo-mcp shows as failed, choose 'Through the "
                "go-between script' under Configure > Connect Claude Code.")
    if update_claude_settings(home, logger, marker=marker):
        changed.append("~/.claude/settings.json")
        done.append("entry added in ~/.claude/settings.json")

    if changed:
        logger.info(f"\t✅ Claude Code integration configured: {', '.join(done)}. Restart Claude "
                    f"Code to use it. The Claude desktop app needs one entry added by hand: "
                    f"{GUIDE_URL}#using-the-claude-desktop-app-instead")
    else:
        logger.debug("\tClaude Code integration already up to date")
    return changed
