#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    indigo_mcp_proxy.py
# Description: stdio-to-HTTP proxy for Indigo MCP Server plugin (no OAuth)
# Author:      CliveS & Claude Opus 5; Claude Opus 5.5 (1.6 - 1.13); Claude Opus 5.6 (1.14)
# Date:        22-12-2026
# Version:     1.14
#
# v1.14 (22-12-2026): the Mcp-Name header carries the task's id for the three tasks/ methods.
#
# v1.13 (07-12-2026, audit F): `confirm` is never sent twice, whatever a
#   tools/list says of it (it carries out the call it confirms). A reply cut
#   off inside its headers reads as an empty reply, and for a call that is not
#   safe to repeat it now also says the call may or may not have run.
#
# v1.12 (07-12-2026, audit E): a tools/call is sent once only. It always goes
#   on a fresh connection, never a reused idle one, and if that connection
#   drops after the call went out the client is told it may or may not have
#   run; it is never sent again. The one exception is a tool the last
#   tools/list this proxy passed on marked readOnlyHint, which may be sent a
#   second time like tools/list itself. Other methods keep the single resend
#   after a dropped reused connection. The key re-read after a 401 parses the
#   BEARER_TOKEN line as Python does, escapes included.
#
# v1.11 (07-12-2026, deep review batch E): a tools/call whose retry fails after
#   it was sent says it may have run; an initialize or server/discover also
#   waits out a 404 or 502 inside the boot window (the web server can answer
#   before Claude Bridge has loaded); a line that is not a JSON-RPC object is
#   answered -32700 or -32600 instead of killing the proxy, and one message's
#   fault never ends the loop; a 401 re-reads the key from this file once, so
#   a key changed while the client runs is picked up; a client's reply to a
#   server request (no method) is passed on and never answered; a body that is
#   not UTF-8 is read with replacement characters; a 5xx on a call that is not
#   safe to repeat says it may have run; and the 503 hint is given only for
#   Claude Bridge's own 503.
#
# v1.10 (29-09-2026): `--headers` prints the Authorization header as JSON and
#   exits, for a Claude Code that connects straight to Indigo over HTTP. Its
#   headersHelper runs `python3 indigo_mcp_proxy.py --headers`, so the access
#   key stays in this one owner-only file and never goes into ~/.claude.json
#   or ~/.mcp.json, which any account on the Mac can read. With no key patched
#   in it says so on stderr and exits 1, and Claude Code reports the helper.
#
# v1.9 (29-09-2026): speaks MCP 2026-07-28 as well as 2025-06-18. A message
#   whose params._meta names a protocol version is MODERN: the proxy sends the
#   headers that revision requires on every POST (MCP-Protocol-Version from
#   the body, Mcp-Method, and Mcp-Name for tools/call, resources/read and
#   prompts/get, Base64-wrapped when the value is not plain ASCII), sends no
#   Mcp-Session-Id, and never re-handshakes, because there is no session.
#   An error the server sends for a modern request (HTTP 400 or 404 with a
#   JSON-RPC error for that id) goes to the client as it came, code and all:
#   -32022 carries the versions to retry with, and a client told -32603
#   would not know. server/discover, the first thing a modern client sends,
#   waits out the boot race as initialize does. Everything legacy is as 1.8.
#
# v1.8 (25-09-2026): follows the plugin's MCP Streamable HTTP status codes
#   (3.3.0+). A session the server does not know now comes back as HTTP 404,
#   and a missing one as 400, where it used to be 200 with a JSON-RPC -32600;
#   either one re-handshakes and replays the request once, exactly as the
#   -32600 did (still recognised, for an older plugin). A notification is now
#   answered 202 Accepted with no body instead of 200 "{}". After a plugin
#   restart the old session id is still let through until some client
#   initializes, and from then on it gets the 404 and re-handshakes, so the
#   proxy carries on across a restart either way. The web server's scheme,
#   host and port are patched in by the plugin like the token, so an
#   HTTPS-only or non-default-port web server works.
#
# v1.7 (24-09-2026): every request gets a JSON-RPC answer. A reply that parsed
#   as JSON but was not JSON-RPC — the plugin's own 503 "MCP server unavailable"
#   body, a 500 — was passed through verbatim, so the client never saw an answer
#   for its request id and waited until its own timeout. Any HTTP status of 400
#   or more, and any body that is not a JSON-RPC message, now becomes a JSON-RPC
#   error for the pending id. So does a request answered with nothing at all.
#
# v1.6 (23-09-2026): tool arguments pass through UNTOUCHED. The proxy used to
#   convert any string that looked numeric or like JSON, without seeing the
#   tool's schema, so variable_update(value="21.50") stored "21.5" and a JSON
#   string value became a Python dict repr — all reporting success. The plugin
#   (2.27.3+) now converts against each tool's declared schema instead.
#
# v1.5 (04-08-2026): survive the boot race. An MCP client can start before
#   Indigo's web server is listening — most obviously after a Mac reboot, where
#   the app comes up seconds ahead of Indigo. The proxy's POST was refused, it
#   answered the initialize handshake with JSON-RPC -32603, and the client gave
#   up ("Could not attach to MCP server indigo-mcp"). The handshake now waits
#   for IWS to appear, up to BOOT_RETRY_SECONDS, and only while the failure is
#   "nothing is listening yet" — every other failure still surfaces at once.
#   Measured here on 04-08-2026: the app attached at 20:26:44 and IWS answered
#   at 20:27:07, a 23-second gap. Every occurrence of this error (09-07, 25-07,
#   04-08) fell within a minute of a reboot.
#
# v1.4 (09-06-2026): make the proxy resilient to the two failure modes that
#   survived v1.3 (broken pipe / connection reset / "Missing or invalid
#   Mcp-Session-Id" after idle gaps or an IWS reload).
#   1. Proactive idle-reconnect: if the cached keep-alive has been idle longer
#      than IDLE_RECONNECT_SECONDS it has very likely been closed by IWS, so we
#      drop it and open a fresh connection BEFORE writing. This removes the
#      dominant "first call after a long idle gap" race with zero risk of
#      double-executing a side-effecting call.
#   2. RemoteDisconnected retry (no longer for a tools/call that is not
#      read-only, from v1.12: a server could run the call and then drop the
#      connection without a reply): a stale keep-alive often surfaces at
#      getresponse() (the write buffered, then the server returned zero bytes)
#      as http.client.RemoteDisconnected. Zero bytes back means the server never
#      processed the request, so it is safe to retry on a fresh connection even
#      for a non-idempotent tools/call. v1.3 only retried failures raised before
#      the write completed; this closes the after-write-but-not-processed case.
#   3. Transparent session re-handshake: when IWS invalidates our session id the
#      server replies (HTTP 200) with JSON-RPC error -32600 "Missing or invalid
#      Mcp-Session-Id". The proxy now caches the initialize handshake, replays it
#      to mint a fresh session, then replays the original request once — instead
#      of surfacing the error to Claude Code.
#
# v1.3 (09-06-2026): retry a tools/call after a stale keep-alive drop when the
# failure happened BEFORE the request was sent (request never reached the server,
# so it didn't execute — safe to retry on a fresh connection). Fixes the
# intermittent "Connection error (not retried) [Errno 32] Broken pipe / [Errno 54]
# reset" seen on the first MCP call after a long idle gap or a plugin reload.

import ast
import base64
import errno
import ipaddress
import os
import re
import sys
import json
import ssl
import time
import socket
import threading
import http.client
from collections import deque
from urllib.parse import quote, quote_plus

# INDIGO_SCHEME, INDIGO_HOST and INDIGO_PORT are patched in by the plugin at
# start-up, like BEARER_TOKEN below, from its web_address.local_web_server_url():
# the host stays "localhost" when the web server is on this Mac. These are the
# defaults when it cannot tell.
INDIGO_SCHEME          = "http"
INDIGO_HOST            = "localhost"
INDIGO_PORT            = 8176
INDIGO_MCP_PATH        = "/message/com.clives.indigoplugin.claudebridge/mcp/"
# BEARER_TOKEN is patched in by the plugin at start-up.  The plugin's
# mcp_server/client_setup.py (setup_claude_code_integration) reads the live
# IWS token from
# <install>/Preferences/secrets.json (with IndigoSecrets.py
# CLAUDEBRIDGE_BEARER_TOKEN as a fallback) and rewrites this line in the
# destination copy at /Library/Application Support/Perceptive
# Automation/Scripts/indigo_mcp_proxy.py.  The placeholder value below is
# deliberately invalid — running this bundled file directly will fail
# authentication, which is the intended behaviour.  The deployed copy is
# chmod 600 by the plugin so the token is not group/world readable.
BEARER_TOKEN           = "REPLACE_AT_INSTALL"
INDIGO_PROTOCOL_VER    = "2025-06-18"
# The Claude Bridge version that wrote this copy, patched in like the lines
# above. It is sent with every request, so that Plugin Health can name a copy
# on another Mac that has fallen behind. --version prints it.
PROXY_VERSION          = "3.16.0"
PROXY_VERSION_HEADER   = "X-Claude-Bridge-Proxy"

# How long to wait for Indigo to answer: long, because a script or a slow
# plugin can take minutes. A request that runs out of it is never sent again.
REPLY_TIMEOUT          = 300

# MCP 2026-07-28: the _meta key that makes a request modern, and the body field
# each method's Mcp-Name header mirrors (basic/transports/streamable-http).
META_PROTOCOL_VERSION  = "io.modelcontextprotocol/protocolVersion"
_MCP_NAME_FIELD        = {"tools/call": "name", "prompts/get": "name", "resources/read": "uri",
                          "tasks/get": "taskId", "tasks/update": "taskId",
                          "tasks/cancel": "taskId"}

# A persistent keep-alive that has sat idle longer than this is assumed dead
# (IWS closes idle keep-alives), so we reconnect fresh before writing rather
# than risk a write to a half-closed socket. Localhost reconnects are cheap.
IDLE_RECONNECT_SECONDS = 10.0

# How long the initialize handshake waits for IWS to start listening, and how
# often it re-tries while it waits. Only the handshake waits: a tools/call must
# never stall for the best part of a minute, and by then IWS is up anyway.
# 45s comfortably covers the 23s measured here on a cold boot. Clients apply
# their own attach timeout (Claude Code allows 30s), so the wait cannot hold an
# attach open indefinitely — and a client that does give up is no worse off
# than with the instant failure this replaces.
BOOT_RETRY_SECONDS     = 45.0
BOOT_RETRY_INTERVAL    = 2.0

# errno values meaning "nothing is listening on that port YET", as opposed to a
# request that reached IWS and failed there. Only these are worth waiting out.
_BOOT_ERRNOS = {
    errno.ECONNREFUSED,   # 61 — the ordinary "IWS is not up yet"
    errno.ENETDOWN,       # 50 — network still coming up after a reboot
    errno.ENETUNREACH,    # 51
    errno.EHOSTDOWN,      # 64
    errno.EHOSTUNREACH,   # 65
}

session_id     = None    # current Mcp-Session-Id (captured from responses)
_connection    = None    # reused persistent HTTP connection
_last_exchange = None    # time.monotonic() of the last completed exchange
_last_init     = None    # cached initialize request, replayed to re-handshake
_read_only_tools = set() # tools the last tools/list marked readOnlyHint (v1.12)


class _HttpError(Exception):
    """The server answered, but not with JSON-RPC — an HTTP-level failure.

    A 401 (the placeholder token was never patched in), a 404 (wrong plugin id
    in the URL) or an IWS 500 all return an HTML or plain-text body. Writing that
    body to stdout would corrupt the client's JSON-RPC stream AND leave the
    pending request id unanswered, so the client waits for a reply that never
    comes. Raising instead turns it into a proper JSON-RPC error for that id.
    """

    def __init__(self, status: int, body: str = "", messages=None):
        self.status   = status
        self.body     = body
        self.messages = messages or []   # any JSON-RPC messages the body held
        hint = ""
        if status == 401:
            hint = (" — the bearer token was rejected. Check that the plugin "
                    "patched a real token into this proxy (Claude Bridge logs "
                    "an error if it could not), or the key was changed after "
                    "this client started: restart the client.")
        elif status == 404:
            hint = (" — not found: the session has expired, or the endpoint is missing. "
                    "Is the Claude Bridge plugin enabled?")
        elif status == 503 and "MCP server unavailable" in body:
            # Only Claude Bridge's own 503 says this; any other 503 is the web
            # server's, with a cause this proxy cannot know (U3).
            hint = (" — Claude Bridge is running but its MCP server did not start. "
                    "The Indigo event log says why; reload the plugin once it is fixed.")
        # The key is hidden before the text is cut, or half of it could be left.
        body   = _hide_key(body.strip())[:200]
        if 300 <= status < 400:
            hint = (" — it sent the request to another address, which this script does not "
                    "follow, so nothing was done. Check the address Indigo's web server uses.")
        detail = f": {body}" if body else ""
        super().__init__(f"HTTP {status} from Indigo's web server{hint}{detail}")


def _key_spellings() -> list:
    """Every way the access key can turn up in an error's text: as it is, as
    Python or JSON writes it with its odd characters escaped, and percent-
    encoded. Longest first, so that one spelling inside another is not left
    with its ends showing."""
    found = set()
    for key in {BEARER_TOKEN, BEARER_TOKEN.strip()}:
        if not key or key == "REPLACE_AT_INSTALL":
            continue
        raw = key.encode("utf-8", errors="replace")
        for text in (key, repr(key)[1:-1], repr(raw)[2:-1], ascii(key)[1:-1],
                     json.dumps(key)[1:-1], json.dumps(key, ensure_ascii=False)[1:-1]):
            found.update((text, text.replace("'", "\\'")))
        for text in (quote(raw, safe=""), quote(raw), quote_plus(raw)):
            found.add(text)
            found.add(re.sub(r"%[0-9A-F]{2}", lambda m: m.group(0).lower(), text))
    return sorted(found, key=len, reverse=True)


def _hide_key(text) -> str:
    """The text with the access key blanked out, however it is spelled."""
    text = str(text)
    for spelling in _key_spellings():
        text = text.replace(spelling, "***")
    return text


class _SendFailed(Exception):
    """A connection failure the proxy deliberately did NOT retry: it happened
    after the request was written, on a connection we cannot prove the server
    failed to process, for a non-idempotent method. Replaying could double a
    side effect, so we surface it instead."""


def _is_loopback_host(host: str) -> bool:
    if str(host).lower() == "localhost":
        return True
    try:
        return ipaddress.ip_address(str(host).strip("[]")).is_loopback
    except ValueError:
        return False


def _tls_context() -> ssl.SSLContext:
    """The TLS settings for an HTTPS web server. Over loopback the certificate
    is not checked: Indigo's certificate most likely names the Mac's network name (or is
    self-signed), never "localhost", and a loopback connection never leaves
    this Mac, so there is nobody in the middle for the check to catch. To any
    other host the certificate is verified as normal."""
    context = ssl.create_default_context()
    if _is_loopback_host(INDIGO_HOST):
        context.check_hostname = False
        context.verify_mode = ssl.CERT_NONE
    return context


def _get_connection():
    """Return a reusable persistent HTTP connection."""
    global _connection
    if _connection is None:
        if INDIGO_SCHEME == "https":
            _connection = http.client.HTTPSConnection(INDIGO_HOST, INDIGO_PORT,
                                                      timeout=REPLY_TIMEOUT,
                                                      context=_tls_context())
        else:
            _connection = http.client.HTTPConnection(INDIGO_HOST, INDIGO_PORT,
                                                     timeout=REPLY_TIMEOUT)
    return _connection


def _drop_connection():
    """Close and forget the cached connection (best effort)."""
    global _connection
    if _connection is not None:
        try:
            _connection.close()
        except Exception:
            pass
        _connection = None


# JSON-RPC methods safe to auto-retry after a dropped keep-alive connection —
# they are idempotent. A tools/call must NOT be retried on an ambiguous failure:
# the first attempt may already have executed server-side and replaying it would
# double a side effect (toggle a light twice, fire an event twice, run code
# twice). The RemoteDisconnected case below is the exception — there the server
# returned zero bytes, proving it never processed the request.
_IDEMPOTENT_METHODS = {
    "initialize", "server/discover", "ping", "tools/list",
    "resources/list", "resources/read", "prompts/list", "prompts/get",
}


# Tools never sent twice even if a tools/list marks them read-only: `confirm`
# carries out the call it confirms (v1.13; Claude Bridge 3.12.8 and later also
# stop marking it read-only).
_NEVER_REPEAT_TOOLS = frozenset({"confirm"})


def _empty_reply(repeatable: bool) -> str:
    """The error for a request answered with nothing. A reply cut off inside
    its headers reads this way too, after the call went out, so a call that
    is not safe to repeat says it may have run (v1.13)."""
    text = "Indigo's web server sent an empty reply"
    if not repeatable:
        text += (" (the call may or may not have run, as it may have already executed; "
                 "check before repeating it)")
    return text


def _repeatable(method, data, is_notification: bool) -> bool:
    """True when sending this message a second time can do no harm: a
    notification, an idempotent method, or a tools/call of a tool the last
    tools/list marked read-only. Anything else is sent once only (v1.12)."""
    if is_notification or method in _IDEMPOTENT_METHODS:
        return True
    if method == "tools/call" and isinstance(data, dict):
        params = data.get("params")
        name = params.get("name") if isinstance(params, dict) else None
        return (isinstance(name, str) and name in _read_only_tools
                and name not in _NEVER_REPEAT_TOOLS)
    return False


def _note_tool_list(data, messages) -> None:
    """Remember which tools a tools/list reply marked read-only. A first page
    (no cursor) starts the list afresh; a later page adds to it."""
    params = data.get("params") if isinstance(data, dict) else None
    if not (isinstance(params, dict) and params.get("cursor")):
        _read_only_tools.clear()
    for message in messages or []:
        result = message.get("result") if isinstance(message, dict) else None
        tools = result.get("tools") if isinstance(result, dict) else None
        for tool in tools if isinstance(tools, list) else []:
            if not isinstance(tool, dict) or not isinstance(tool.get("name"), str):
                continue
            notes = tool.get("annotations")
            if isinstance(notes, dict) and notes.get("readOnlyHint") is True:
                _read_only_tools.add(tool["name"])
            else:
                _read_only_tools.discard(tool["name"])


def _may_have_run(method, exc, retry: bool = False) -> "_SendFailed":
    """The error for a request that may have run and is not sent again."""
    where = "on the retry, after" if retry else "after"
    if method == "tools/call":
        return _SendFailed(
            f"Connection error {where} the request was sent (not retried: the call may or "
            f"may not have run, as it may have already executed; check before repeating "
            f"it): {exc}")
    return _SendFailed(
        f"Connection error {where} the request was sent (not retried — "
        f"'{method}' may have already executed): {exc}")


def _timed_out(exc) -> bool:
    """True when Indigo was reached for and simply did not answer in time.
    Python 3.9 has socket.timeout apart from TimeoutError."""
    return isinstance(exc, (TimeoutError, socket.timeout))


def _no_answer(exc, sent: bool, repeatable: bool) -> "_SendFailed":
    """The error for a request nobody answered in time. It is not sent again:
    the server may still be at work on it, and asking twice only adds to that."""
    text = (f"Indigo did not answer within {REPLY_TIMEOUT:.0f} seconds"
            if getattr(exc, "errno", None) is None else
            "Indigo could not be reached: the connection timed out")
    if sent and not repeatable:
        text += (" (not retried: the call may or may not have run, as it may have already "
                 "executed; check before repeating it)")
    return _SendFailed(text)


def _modern_version(data):
    """The protocol version a MODERN (2026-07-28) message names in its
    params._meta, or None for a legacy one."""
    params = data.get("params") if isinstance(data, dict) else None
    meta = params.get("_meta") if isinstance(params, dict) else None
    if isinstance(meta, dict) and META_PROTOCOL_VERSION in meta:
        return str(meta[META_PROTOCOL_VERSION])
    return None


def _header_value(text: str) -> str:
    """A header-safe form of an Mcp-Name value: as it is when it is plain
    visible ASCII with no space at either end, otherwise =?base64?...?= of its
    UTF-8. A plain value that already looks like the wrapper is wrapped too,
    so the server cannot misread it."""
    plain = (all(ch == "\t" or 0x20 <= ord(ch) <= 0x7E for ch in text)
             and text == text.strip()
             and not (text.startswith("=?base64?") and text.endswith("?=")))
    if plain:
        return text
    return "=?base64?" + base64.b64encode(text.encode("utf-8")).decode("ascii") + "?="


def _build_headers(data=None) -> dict:
    headers = {
        "Content-Type":  "application/json",
        "Accept":        "application/json, text/event-stream",
        "Authorization": f"Bearer {BEARER_TOKEN}",
        "Connection":    "keep-alive",
        PROXY_VERSION_HEADER: PROXY_VERSION,
    }
    version = _modern_version(data) if data is not None else None
    if version is not None:
        # 2026-07-28 has no session: never send one, even if a legacy
        # handshake in this same process left one behind.
        method = str(data.get("method", ""))
        headers["MCP-Protocol-Version"] = version
        headers["Mcp-Method"] = method
        field = _MCP_NAME_FIELD.get(method)
        params = data.get("params")
        value = params.get(field) if field and isinstance(params, dict) else None
        if value is not None:
            headers["Mcp-Name"] = _header_value(str(value))
    elif session_id:
        headers["Mcp-Session-Id"] = session_id
    return headers


def _same_id(one, other) -> bool:
    """Whether two JSON-RPC ids are the same one. By type as well as value:
    Python holds 1, 1.0 and true to be equal, and a client does not."""
    return type(one) is type(other) and one == other


def _matching_error(messages, req_id):
    """The JSON-RPC error response in an error body that answers this
    request, or None."""
    for m in messages or []:
        if (_is_jsonrpc(m) and isinstance(m.get("error"), dict)
                and _same_id(m.get("id"), req_id)):
            return m
    return None


def _reply_lines(messages, req_id):
    """The lines to pass to the client for one request: whatever came with the
    answer (a progress note), and exactly one answer, with the request's own
    id. None when nothing in the reply answers it."""
    lines, answered = [], False
    for m in messages:
        if "method" not in m:
            if m.get("id") is None and isinstance(m.get("error"), dict):
                m = {**m, "id": req_id}     # the server could not tell whose it was
            if answered or not _same_id(m.get("id"), req_id):
                continue
            answered = True
        # One line each, whatever line breaks the web server's text had.
        lines.append(json.dumps(m) + "\n")
    return lines if answered else None


def _read_response(resp):
    """
    Read a full MCP HTTP response. Capture any Mcp-Session-Id from the header,
    then parse the body into JSON-RPC messages, handling both plain JSON and the
    server's buffered SSE (text/event-stream) form. The Indigo MCP server buffers
    its SSE body fully before sending (it is not a live progressive stream), so
    reading it in one go loses nothing.

    Returns the list of parsed JSON-RPC messages, empty for an empty body.
    """
    global session_id
    sid = resp.getheader("Mcp-Session-Id")
    if sid:
        session_id = sid

    content_type = resp.getheader("Content-Type", "")
    messages = []

    status = resp.status

    if "text/event-stream" in content_type:
        done = False
        for raw in resp:
            if done:
                continue          # keep consuming so the response reaches EOF
            line = raw.decode("utf-8", errors="replace").rstrip("\r\n")
            if line.startswith("data:"):
                payload = line[5:].strip()
                if payload == "[DONE]":
                    # Do NOT break. An un-drained response leaves the keep-alive
                    # connection mid-message, so the NEXT getresponse() raises
                    # ResponseNotReady after that request has already been sent —
                    # which for a tools/call is reported as "may have already
                    # executed" while its real reply is lost.
                    done = True
                    continue
                try:
                    messages.append(json.loads(payload))
                except (ValueError, RecursionError):
                    pass
        try:
            resp.read()           # belt and braces if the server stopped early
        except Exception:
            pass
    else:
        body_str = resp.read().decode("utf-8", errors="replace").strip()
        if body_str:
            try:
                parsed = json.loads(body_str)
            except (ValueError, RecursionError):
                raise _HttpError(status, body_str)
            # "{}" is how a plugin before 3.3.0 acknowledged a notification —
            # nothing to pass on. (3.3.0 answers 202 with no body, which is the
            # empty case above.) Anything else is checked below: only a
            # JSON-RPC message is passed through to stdout. An HTML page, or
            # JSON that is not JSON-RPC, written verbatim corrupts the client's
            # stream AND leaves the pending request id unanswered.
            if not (isinstance(parsed, dict) and not parsed and status < 400):
                messages.append(parsed)

    if status >= 300:
        raise _HttpError(status, _error_text(messages), messages)
    for m in messages:
        if not _is_jsonrpc(m):
            raise _HttpError(status, json.dumps(m))

    return messages


def _is_jsonrpc(msg) -> bool:
    return isinstance(msg, dict) and msg.get("jsonrpc") == "2.0"


def _error_text(messages) -> str:
    """The most useful line from an error body: a JSON-RPC error message, a
    plain {"error": ...}, or the body itself."""
    for m in messages:
        if not isinstance(m, dict):
            continue
        err = m.get("error")
        if isinstance(err, dict) and err.get("message"):
            return str(err["message"])
        if isinstance(err, str) and err:
            return err
    # Whole: _HttpError hides the key and only then cuts, or a part could be left.
    return json.dumps(messages[0]) if messages else ""


def _attempt(body: bytes, headers: dict, method, is_notification: bool,
             repeatable=None):
    """
    Send one JSON-RPC request and read the response, transparently recovering
    from a stale keep-alive drop. Returns the reply's messages. Raises
    _SendFailed for a deliberately-not-retried failure, or the underlying
    exception if even the safe retry fails. `repeatable` (from _repeatable)
    says whether the request may be sent twice; a tools/call that may not is
    sent on a fresh connection and never again once it has gone (v1.12).
    """
    global _connection, _last_exchange
    if repeatable is None:
        repeatable = is_notification or method in _IDEMPOTENT_METHODS
    once_only = method == "tools/call" and not repeatable
    if once_only:
        # Never on a reused idle connection: a drop there could not be told
        # apart from a server that ran the call and then closed (v1.12).
        _drop_connection()

    # Proactive: a keep-alive idle longer than IDLE_RECONNECT_SECONDS has very
    # likely been closed by IWS. Reconnect fresh BEFORE writing so the common
    # "first call after an idle gap" never lands on a dead socket.
    if (_connection is not None
            and _last_exchange is not None
            and (time.monotonic() - _last_exchange) > IDLE_RECONNECT_SECONDS):
        _drop_connection()

    reused = _connection is not None
    sent = False
    try:
        conn = _get_connection()
        conn.request("POST", INDIGO_MCP_PATH, body=body, headers=headers)
        sent = True
        result = _read_response(conn.getresponse())
        _last_exchange = time.monotonic()
        return result
    except (http.client.HTTPException, OSError) as e:
        _drop_connection()
        if _timed_out(e):
            raise _no_answer(e, sent, repeatable) from e
        # Nothing there, or something that is not what it was: Indigo's web
        # server may have moved since this script started.
        _refresh_address()
        # Safe to retry only when the request did NOT execute server-side:
        #   not sent                       — the write never completed
        #   RemoteDisconnected on a reused — server closed an idle keep-alive
        #     connection                     and returned zero bytes, so it never
        #                                     processed the request
        #   idempotent method / notification — replay is harmless anyway
        safe_to_retry = (
            (not sent)
            or repeatable
            or (reused and not once_only
                and isinstance(e, http.client.RemoteDisconnected))
        )
        if not safe_to_retry:
            raise _may_have_run(method, e) from e
    except _HttpError:
        raise
    except Exception as e:
        # Anything else after the request went out (v1.11): the connection
        # may be part-way through a reply, so it is not used again.
        _drop_connection()
        if sent and not repeatable:
            if once_only:
                raise _may_have_run(method, e) from e
            raise _SendFailed(
                f"Error reading the reply (not retried — '{method}' may have already "
                f"executed): {e}") from e
        raise
    # One retry on a guaranteed-fresh connection. It has its own handling
    # (v1.11): once its request is written, a failure means the call may have
    # run, so a call that is not safe to repeat says so.
    sent = False
    try:
        conn = _get_connection()
        conn.request("POST", INDIGO_MCP_PATH, body=body, headers=headers)
        sent = True
        result = _read_response(conn.getresponse())
        _last_exchange = time.monotonic()
        return result
    except _HttpError:
        raise
    except Exception as e:
        _drop_connection()
        if _timed_out(e):
            raise _no_answer(e, sent, repeatable) from e
        if sent and not repeatable:
            raise _may_have_run(method, e, retry=True) from e
        raise


def _is_not_listening(exc) -> bool:
    """True if the exception means nothing is accepting connections on the port
    yet — the boot race — rather than a request that reached IWS and failed."""
    if isinstance(exc, ConnectionRefusedError):
        return True
    return isinstance(exc, OSError) and exc.errno in _BOOT_ERRNOS


def _attempt_initialize(body: bytes, headers: dict, method: str = "initialize"):
    """
    _attempt() for the first message of a connection (initialize, or a modern
    client's server/discover), tolerant of a client that started before
    Indigo's web server. Waits only while the failure is "nothing is listening
    yet" and only up to BOOT_RETRY_SECONDS; anything else (a bad token, an IWS
    500, a hang that exhausts the socket timeout) is raised straight away, so a
    genuine fault still fails fast instead of stalling the attach.
    """
    deadline = time.monotonic() + BOOT_RETRY_SECONDS
    waited   = False
    while True:
        try:
            result = _attempt(body, headers, method, is_notification=False)
        except Exception as e:
            # A 404 or 502 from a web server that is up but has not yet loaded
            # Claude Bridge is waited out too (v1.11). A plugin that really is
            # disabled then takes the whole window to report, which is the
            # price of not failing an attach made during a restart.
            loading = isinstance(e, _HttpError) and e.status in (404, 502)
            if not (_is_not_listening(e) or loading) or time.monotonic() >= deadline:
                raise
            if not waited:
                waited = True
                # One line to the client's MCP log so the wait is diagnosable.
                what = (f"Indigo's web server answered HTTP {e.status}" if loading else
                        f"nothing listening on {INDIGO_HOST}:{INDIGO_PORT}")
                sys.stderr.write(
                    f"indigo_mcp_proxy: {what} — waiting up to "
                    f"{BOOT_RETRY_SECONDS:.0f}s for Claude Bridge to answer (boot race)\n"
                )
                sys.stderr.flush()
            _drop_connection()
            time.sleep(BOOT_RETRY_INTERVAL)
            continue
        if waited:
            sys.stderr.write("indigo_mcp_proxy: Indigo's web server answered — attaching\n")
            sys.stderr.flush()
        return result


def _is_session_error(messages) -> bool:
    """True if any message is a JSON-RPC -32600 about the session id (the
    'Missing or invalid Mcp-Session-Id' reply after an IWS reload). Other -32600s
    ('Invalid Request', 'Batch requests not supported', 'Unsupported protocol
    version') are genuine and must NOT trigger a re-handshake."""
    for m in messages:
        if not isinstance(m, dict):
            continue
        err = m.get("error")
        if isinstance(err, dict) and err.get("code") == -32600:
            text = str(err.get("message", "")).lower()
            if "session" in text or "mcp-session-id" in text:
                return True
    return False


def _is_session_expired(exc: "_HttpError") -> bool:
    """True if an HTTP error means our session is gone and a fresh initialize
    will fix it: 404 Not Found for a session the server does not know, or 400
    naming the missing session id (MCP Streamable HTTP). A 404 that is really
    a missing endpoint is harmless here: the re-handshake gets the same 404,
    fails, and the original error is reported."""
    if session_id is None and exc.status == 404:
        return False          # nothing was sent that could have expired
    return exc.status == 404 or (exc.status == 400 and _is_session_error(exc.messages))


def _rehandshake() -> bool:
    """
    Mint a fresh MCP session by replaying the cached initialize handshake, used
    to transparently recover after IWS invalidated our session. Returns True if
    a new session id was obtained.
    """
    global session_id
    if _last_init is None:
        return False
    session_id = None  # force a clean initialize
    try:
        _attempt(json.dumps(_last_init).encode("utf-8"),
                 _build_headers(), "initialize", is_notification=False)
    except Exception:
        return False
    if not session_id:  # server returned no new id — give up, surface original error
        return False
    # Complete the handshake. The server ignores this, but it keeps us spec-correct.
    try:
        _attempt(json.dumps({"jsonrpc": "2.0", "method": "notifications/initialized"}).encode("utf-8"),
                 _build_headers(), "notifications/initialized", is_notification=True)
    except Exception:
        pass
    return True


# Two threads write to the client: the one that reads its messages (a ping, a
# line that is not JSON) and the one that waits for Indigo.
_stdout_lock = threading.Lock()


def _write_lines(lines):
    """Write whole lines to the client, never mixed with another thread's."""
    with _stdout_lock:
        for line in lines:
            sys.stdout.write(line)
        sys.stdout.flush()


def _answer(data, messages, method, repeatable: bool):
    """Pass Indigo's reply to a request on to the client. A request is always
    answered, once and with its own id, or the client waits for ever."""
    if not messages:
        _write_error(data.get("id"), _empty_reply(repeatable))
        return
    lines = _reply_lines(messages, data.get("id"))
    if lines is None:
        text = "Indigo's web server sent something that does not answer this request"
        if not repeatable:
            text += (" (the call may or may not have run, as it may have already executed; "
                     "check before repeating it)")
        _write_error(data.get("id"), text)
        return
    if method == "tools/list":
        _note_tool_list(data, messages)
    _write_lines(lines)


def _on_disk(*names) -> dict:
    """The values of those settings as they are written in this file now.
    Claude Bridge rewrites the lines when the key or the web server's address
    changes; a script started earlier still holds the old ones in memory. Each
    is read as Python reads it at start-up (escaped quotes, backslashes and
    \\u escapes included), so both reads of a line agree. A setting that
    cannot be read is left out."""
    found = {}
    try:
        with open(os.path.abspath(__file__), "r", encoding="utf-8") as f:
            for line in f:
                match = re.match(r'(\w+)\s*=\s*("(?:[^"\\\n]|\\.)*"|\d+)', line)
                if match and match.group(1) in names and match.group(1) not in found:
                    found[match.group(1)] = ast.literal_eval(match.group(2))
    except Exception:
        return {}
    return found


def _token_on_disk():
    """The access key written in this file now, or None."""
    value = _on_disk("BEARER_TOKEN").get("BEARER_TOKEN")
    return value if isinstance(value, str) else None


_address_written = (INDIGO_SCHEME, INDIGO_HOST, INDIGO_PORT)    # as this file last had it


def _refresh_address() -> bool:
    """Take a web server address rewritten in this file since it was last read.
    True when there was one."""
    global INDIGO_SCHEME, INDIGO_HOST, INDIGO_PORT, _address_written
    now = _on_disk("INDIGO_SCHEME", "INDIGO_HOST", "INDIGO_PORT")
    scheme, host, port = (now.get(n) for n in ("INDIGO_SCHEME", "INDIGO_HOST", "INDIGO_PORT"))
    if (scheme not in ("http", "https") or not isinstance(host, str) or not host
            or not isinstance(port, int) or (scheme, host, port) == _address_written):
        return False
    INDIGO_SCHEME, INDIGO_HOST, INDIGO_PORT = _address_written = (scheme, host, port)
    return True


def _refresh_token() -> bool:
    """Take a changed key from this file. True when it changed (v1.11)."""
    global BEARER_TOKEN
    fresh = _token_on_disk()
    if fresh and fresh != BEARER_TOKEN and fresh != "REPLACE_AT_INSTALL":
        BEARER_TOKEN = fresh
        return True
    return False


def _connection_error(exc, what: str = "Connection error") -> str:
    """The text for a request that never reached Indigo."""
    text = f"{what}: {exc}"
    if _is_not_listening(exc):
        text += (f" (nothing answered at {INDIGO_HOST}:{INDIGO_PORT}. Is Indigo running? If its "
                 f"web server has moved to another address or port, restart this client.)")
    return text


def _with_caveat(error: "_HttpError", method) -> str:
    """The error text, with a warning that the call may have run when a method
    that is not safe to repeat met a failure in the web server (5xx) or was
    accepted (2xx) and its reply could not be read."""
    text = str(error)
    if (error.status >= 500 or error.status < 300) and method not in _IDEMPOTENT_METHODS:
        text += " (the call may still have run: check before repeating it)"
    return text


def post_message(data):
    """POST a JSON-RPC message to Indigo MCP and write the response to stdout."""
    global _last_init

    if not isinstance(data, dict):
        # A batch array or a bare value: not a JSON-RPC message (v1.11).
        _write_error(None, "Invalid Request: each line must be one JSON-RPC object",
                     code=-32600)
        return

    method = data.get("method")
    # Only a request (a method and an id) is answered. A notification has no
    # id; a client's reply to a server request has an id but no method, and
    # writing anything back to it would invent an error (v1.11).
    is_notification = "id" not in data or "method" not in data

    # Downgrade protocol version (Claude Code sends newer than Indigo supports)
    # and cache the handshake so we can replay it to recover a lost session.
    if method == "initialize" and isinstance(data.get("params"), dict):
        data["params"]["protocolVersion"] = INDIGO_PROTOCOL_VER
        _last_init = json.loads(json.dumps(data))  # deep copy for later replay

    body = json.dumps(data).encode("utf-8")
    modern = _modern_version(data) is not None
    # Transparent session recovery is for a request whose session the server
    # no longer knows (the plugin restarted, or pruned an idle session). A
    # modern request has no session to lose.
    can_recover = (not modern and not is_notification and method != "initialize"
                   and _last_init is not None)

    repeatable = _repeatable(method, data, is_notification)

    def _send():
        if method == "initialize" or (modern and method == "server/discover"):
            # The first message of a connection may wait for IWS (see v1.5).
            return _attempt_initialize(body, _build_headers(data), method)
        return _attempt(body, _build_headers(data), method, is_notification, repeatable)

    try:
        try:
            messages = _send()
        except _HttpError as e:
            # A 401 is refused before anything runs, so sending again with a
            # key that changed on disk is safe (v1.11).
            if e.status == 401 and _refresh_token():
                messages = _send()
            else:
                raise
    except _SendFailed as e:
        if not is_notification:
            _write_error(data.get("id"), str(e))
        return
    except _HttpError as e:
        # A 404 for an unknown session, or a 400 for a missing one (v1.8):
        # re-handshake and replay once, as for the older -32600 below.
        if can_recover and _is_session_expired(e) and _rehandshake():
            _replay(data, body, method)
            return
        # A modern server's 400 or 404 carries a real JSON-RPC error for this
        # id (-32022 with the versions to retry, -32601, -32020). Pass it on
        # as it is: the client acts on the code (v1.9).
        if modern and not is_notification:
            answer = _matching_error(e.messages, data.get("id"))
            if answer is not None:
                _write_lines([json.dumps(answer) + "\n"])
                return
        # Answered, but not with JSON-RPC. Report it against the request id
        # rather than as a connection fault — the connection was fine.
        if not is_notification:
            _write_error(data.get("id"), _with_caveat(e, method))
        return
    except Exception as e:
        if not is_notification:
            _write_error(data.get("id"), _connection_error(e))
        return

    if is_notification:
        return              # MCP forbids answering one

    # Transparent session recovery, as a plugin before 3.3.0 reported it: HTTP
    # 200 with JSON-RPC -32600 "Missing or invalid Mcp-Session-Id". Re-handshake
    # with the cached initialize, then replay this request ONCE with the new
    # session id. Only attempted once — if the replay still errors we surface
    # whatever came back.
    if can_recover and _is_session_error(messages) and _rehandshake():
        _replay(data, body, method)
        return

    _answer(data, messages, method, repeatable)


def _replay(data: dict, body: bytes, method):
    """Send a request again after a re-handshake and write whatever comes back.
    Once only: a second session error is reported, not chased."""
    repeatable = _repeatable(method, data, False)
    try:
        messages = _attempt(body, _build_headers(), method, False, repeatable)
    except _SendFailed as e:
        _write_error(data.get("id"), str(e))
        return
    except _HttpError as e:
        _write_error(data.get("id"), _with_caveat(e, method))
        return
    except Exception as e:
        _write_error(data.get("id"), _connection_error(e, "Connection error after re-handshake"))
        return
    _answer(data, messages, method, repeatable)


def _write_error(req_id, message: str, code: int = -32603):
    err = {
        "jsonrpc": "2.0",
        "id":      req_id,
        "error":   {"code": code, "message": _hide_key(message)},
    }
    _write_lines([json.dumps(err) + "\n"])


def print_headers() -> int:
    """The headers Claude Code's headersHelper needs, as one JSON object."""
    if not BEARER_TOKEN or BEARER_TOKEN == "REPLACE_AT_INSTALL":
        sys.stderr.write("indigo_mcp_proxy: no access key has been written into this copy. "
                         "Claude Bridge does that when it starts; run the copy in Indigo's "
                         "Scripts folder, not the one inside the plugin.\n")
        return 1
    sys.stdout.write(json.dumps({"Authorization": f"Bearer {BEARER_TOKEN}"}) + "\n")
    sys.stdout.flush()
    return 0


_NOT_JSON = object()      # stands in the queue for a line that could not be read


class _Inbox:
    """The client's messages, read as they come while the one before is still
    waiting for Indigo. They are sent on one at a time and in order; reading
    ahead is what lets a request be cancelled before it is sent, and a ping be
    answered during a slow call."""

    def __init__(self):
        self._waiting = deque()
        self._ready   = threading.Condition()
        self._closed  = False

    def read_from(self, stream):
        """Take in every line until the client closes the stream."""
        try:
            for line in stream:
                line = line.strip()
                if line:
                    self._take_in(line)
        finally:
            with self._ready:
                self._closed = True
                self._ready.notify()

    def _take_in(self, line: str):
        try:
            data = json.loads(line)
        except (ValueError, RecursionError):
            data = _NOT_JSON
        if isinstance(data, dict):
            method = data.get("method")
            if method == "ping" and "id" in data and _modern_version(data) is None:
                # It asks whether this script is alive, and it is.
                _write_lines([json.dumps({"jsonrpc": "2.0", "id": data["id"], "result": {}}) + "\n"])
                return
            if method == "notifications/cancelled" and self._drop_cancelled(data):
                return
        with self._ready:
            self._waiting.append(data)
            self._ready.notify()

    def _drop_cancelled(self, cancel: dict) -> bool:
        """Take the named request out of the queue. False when it is not there:
        it has been sent already, and Indigo is told of the cancel instead. A
        cancelled request gets no answer, as MCP has it."""
        params = cancel.get("params")
        if not (isinstance(params, dict) and params.get("requestId") is not None):
            return False
        with self._ready:
            for place, data in enumerate(self._waiting):
                if (isinstance(data, dict) and "id" in data and "method" in data
                        and data["method"] != "initialize"
                        and _same_id(data["id"], params["requestId"])):
                    del self._waiting[place]
                    return True
        return False

    def __iter__(self):
        while True:
            with self._ready:
                while not self._waiting and not self._closed:
                    self._ready.wait()
                if not self._waiting:
                    return
                data = self._waiting.popleft()
            yield data


def main():
    if "--headers" in sys.argv[1:]:
        sys.exit(print_headers())
    if "--version" in sys.argv[1:]:
        print(PROXY_VERSION)
        return
    # UTF-8 whatever the client's own language settings are. A byte that is
    # not becomes a replacement character rather than the end of the script.
    if hasattr(sys.stdin, "reconfigure"):
        sys.stdin.reconfigure(encoding="utf-8", errors="replace")
    inbox = _Inbox()
    # Read as text: a thread left waiting in a binary read of stdin makes
    # Python stop with a crash report when the script ends.
    threading.Thread(target=inbox.read_from, args=(sys.stdin,), daemon=True).start()
    for data in inbox:
        if data is _NOT_JSON:
            # Answered, with no id to give (v1.11): a client waiting on the
            # request at least sees why.
            _write_error(None, "Parse error: the line is not valid JSON", code=-32700)
            continue
        try:
            post_message(data)
        except Exception as e:      # one message's fault must not end the proxy
            req_id = data.get("id") if isinstance(data, dict) else None
            if isinstance(data, dict) and "id" in data and "method" in data:
                _write_error(req_id, f"Proxy error: {e}")


if __name__ == "__main__":
    main()
