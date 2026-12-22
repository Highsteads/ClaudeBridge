#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    conftest.py
# Description: Shared pytest fixtures/path-wiring for the Claude Bridge test suite.
# Author:      CliveS & Claude Opus 4.8
# Date:        06-06-2026 (shared doubles and plugin loader added 24-09-2026)
# Version:     1.2
#
# The suite imports the plugin's own modules from the REPO bundle next to this
# folder, so a local run tests the code about to be committed. Set CB_SP to a
# Server Plugin folder to test another copy, e.g. the installed one:
#   CB_SP="/Library/Application Support/Perceptive Automation/Indigo 2025.2/Plugins/Claude Bridge.indigoPlugin/Contents/Server Plugin" python3 -m pytest -q

import glob
import os
import socket
import sys
import types
import urllib.parse
from unittest.mock import MagicMock
from unittest.mock import _deleted as _MOCK_DELETED

import pytest

REPO_ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), os.pardir))
REPO_SERVER_PLUGIN = os.path.join(REPO_ROOT, "Claude Bridge.indigoPlugin", "Contents", "Server Plugin")


def _resolve_server_plugin() -> str:
    env = os.environ.get("CB_SP")
    if env and os.path.isdir(env):
        return env
    return REPO_SERVER_PLUGIN


SERVER_PLUGIN = _resolve_server_plugin()
PACKAGES      = os.path.join(os.path.dirname(SERVER_PLUGIN), "Packages")

for _p in (PACKAGES, SERVER_PLUGIN):
    if os.path.isdir(_p) and _p not in sys.path:
        sys.path.insert(0, _p)


class StubMock(MagicMock):
    """The mock every part of the stub ``indigo`` is made of.

    pytest 9.2's ``monkeypatch`` undoes a ``setattr`` by deleting the name
    when it was not in the object's ``__dict__`` before the patch. A child a
    MagicMock hands out through ``__getattr__`` is not in ``__dict__``, and on
    a plain MagicMock a delete marks the name gone for good, so every later
    test that reads ``indigo.server.getPlugin`` gets AttributeError. The run
    on GitHub failed for 3.12.9 this way (14 tests) while pytest 9.0 here
    passed. On this class a delete puts back the child that was there before
    the patch, or forgets the name, so the next read works either way.
    Children are made of the same class, so it holds at any depth.
    So ``del`` on a stub part never makes a name vanish: a test that needs
    ``indigo`` to lack something deletes it from ``sys.modules["indigo"]``
    itself, or swaps in an object of its own. Magic methods patched straight
    onto a stub part are not covered.
    Guard: tests/test_harness_patch_restore.py.
    """

    def __setattr__(self, name, value):
        # A mock given as the patch is adopted as the child and replaces the
        # one that was there, so the earlier child is noted here, before the
        # patch lands. Without this an undo by delete would put the patch
        # itself back, and it would leak into every later test (audit I).
        children = self.__dict__.get("_mock_children")
        if children is not None and name not in self.__dict__:
            earlier = children.get(name)
            if earlier is not None and earlier is not _MOCK_DELETED:
                self.__dict__.setdefault("_stub_before_patch", {})[name] = earlier
        super().__setattr__(name, value)

    def __delattr__(self, name):
        earlier = self.__dict__.get("_stub_before_patch", {}).pop(name, None)
        super().__delattr__(name)
        if earlier is not None:
            self._mock_children[name] = earlier
        else:
            self._mock_children.pop(name, None)


def _install_indigo_stub() -> None:
    """Stub the `indigo` module so plugin modules that `import indigo` load
    standalone under plain pytest (outside IndigoPluginHost3)."""
    if "indigo" in sys.modules:
        return
    ind = types.ModuleType("indigo")

    class _PluginBase:
        """Just enough of indigo.PluginBase for plugin.py to import and for its
        callbacks to be called directly. Each change callback records that the
        base class was reached, since the real one does work (it starts and
        stops the plugin's own devices and triggers)."""

        def __init__(self, *a, **k):
            pass

        def _base_called(self, name, *args):
            calls = self.__dict__.setdefault("base_calls", [])
            calls.append(name)

    for _cb in ("deviceCreated", "deviceDeleted", "deviceUpdated",
                "variableCreated", "variableDeleted", "variableUpdated",
                "actionGroupCreated", "actionGroupDeleted", "actionGroupUpdated",
                "triggerStartProcessing", "triggerStopProcessing"):
        setattr(_PluginBase, _cb,
                (lambda name: lambda self, *a: self._base_called(name, *a))(_cb))

    ind.PluginBase = _PluginBase
    ind.Dict = dict
    ind.List = list
    for attr in ("server", "devices", "variables", "kStateImageSel",
                 "activePlugin", "kDeviceAction", "Variable", "Device",
                 # Enum namespaces the handlers read at call time. The real
                 # module always has these, so a stub without them models
                 # something that cannot exist and fails tests for the wrong
                 # reason.
                 "kHvacMode", "kFanMode", "thermostat", "dimmer", "device",
                 "actionGroups", "triggers", "schedules"):
        setattr(ind, attr, StubMock())
    sys.modules["indigo"] = ind


_install_indigo_stub()


# ── The house is out of bounds unless asked for ──────────────────────────────
# An audit hook notes every open, directory listing, glob and SQLite connect
# under the Perceptive Automation folder while a test runs. Unless
# CLAUDEBRIDGE_LIVE_TESTS=1, a test that touched one fails, so no ordinary run
# can read the house's database, logs, secrets or installed plugins (audit E8).
# A scratch folder never lies under it, so nothing legitimate is caught.
# The same goes for the network: a test may speak to a server it started itself,
# on a port the system picked, and to nothing else. A connection to Indigo's own
# ports or to another machine is stopped before it is made, and the test fails.

HOUSE_ROOT = "/Library/Application Support/Perceptive Automation"
_HOUSE_PREFIX = HOUSE_ROOT.lower() + "/"
_HOUSE_EVENTS = {"open", "os.listdir", "os.scandir", "glob.glob", "sqlite3.connect",
                 "os.chdir", "shutil.copyfile", "shutil.copytree"}
_HOUSE_TOUCHES = []
_HOUSE_WATCH = {"on": False}
_OWN_MACHINE = {"127.0.0.1", "::1", "localhost"}
_PICKED_PORTS = 32768                    # and above: what macOS and Linux give for port 0


def _refuse_a_connection_out(sock, address):
    """`address` is what a socket is about to be connected to. A path is a
    socket file on this machine, and connecting a UDP socket sends nothing."""
    if sock.type != socket.SOCK_STREAM or not isinstance(address, tuple) or len(address) < 2:
        return
    host, port = address[:2]
    if host in _OWN_MACHINE and isinstance(port, int) and port >= _PICKED_PORTS:
        return
    _HOUSE_TOUCHES.append(f"connect {host} {port}")
    raise ConnectionRefusedError(f"a test tried to connect to {host} port {port}")


def _house_hook(event, args):
    if event == "socket.connect" and _HOUSE_WATCH["on"]:
        _refuse_a_connection_out(*args)
        return
    if not _HOUSE_WATCH["on"] or event not in _HOUSE_EVENTS or not args:
        return
    path = args[0]
    if isinstance(path, int) or path is None:
        return
    try:
        text = os.fsdecode(path)
    except TypeError:
        return
    if event == "sqlite3.connect" and text.startswith("file:"):
        # A file address has its spaces and other marks written as %20 and so on.
        text = urllib.parse.unquote(text[5:].split("?", 1)[0])
        text = "/" + text.lstrip("/") if text.startswith("//") else text
    full = os.path.abspath(text).lower()
    if full == _HOUSE_PREFIX[:-1] or full.startswith(_HOUSE_PREFIX):
        _HOUSE_TOUCHES.append(f"{event} {text}")


sys.addaudithook(_house_hook)


def live_tests_switched_on() -> bool:
    return os.environ.get("CLAUDEBRIDGE_LIVE_TESTS") == "1"


@pytest.fixture(autouse=True)
def _house_untouched():
    if live_tests_switched_on():
        yield
        return
    start = len(_HOUSE_TOUCHES)
    _HOUSE_WATCH["on"] = True
    try:
        yield
    finally:
        _HOUSE_WATCH["on"] = False
    touched = _HOUSE_TOUCHES[start:]
    if touched:
        pytest.fail("this test read the house's own files, or connected to something that is not its own, without "
                    f"CLAUDEBRIDGE_LIVE_TESTS=1: {touched[:3]}", pytrace=False)


@pytest.fixture(autouse=True)
def _scratch_home(tmp_path_factory, monkeypatch):
    """Every test runs with HOME pointed at an empty scratch folder, so no test
    can read or write the real ~/.mcp.json, ~/.claude/settings.json or any
    other dotfile, whatever it calls."""
    monkeypatch.setenv("HOME", str(tmp_path_factory.mktemp("home")))


@pytest.fixture(autouse=True)
def _no_actions_left_stuck():
    """Which plugins are still busy with a call is kept for every caller alike."""
    from mcp_server.common import stuck_actions
    stuck_actions.clear()
    yield
    stuck_actions.clear()


@pytest.fixture(autouse=True)
def _no_timers_left_over():
    """The record of timers Claude Bridge has set lives as long as the plugin
    does, so a timed command in one test would put a note in another's reply."""
    from mcp_server.common import timed_commands
    timed_commands.RECORD.clear()
    yield


def call_tool(ctx, tool_name, /, **args):
    """Run a registry tool the way the handler does — the same wrapper that
    serialises a dict and turns an exception into a failure payload — and
    return the parsed reply. ctx needs a `logger` plus whatever the tool
    reaches (handler objects, data_provider and so on)."""
    import json
    from mcp_server import registry
    from mcp_server.mcp_handler import MCPHandler
    spec = registry.spec_for(tool_name)
    assert spec is not None, f"no registry tool called {tool_name!r}"
    return json.loads(MCPHandler._tool_function(ctx, spec)(**args))


# ── Installed Indigo (for the live tests only) ────────────────────────────────

INDIGO_ROOT = HOUSE_ROOT


def indigo_install_folders():
    """The versioned Indigo folders on this machine, newest first; empty on a
    machine (or CI runner) without Indigo."""
    return sorted(glob.glob(os.path.join(INDIGO_ROOT, "Indigo *")), reverse=True)


def installed_server_plugin():
    """The installed Claude Bridge Server Plugin folder, or None."""
    for d in indigo_install_folders():
        sp = os.path.join(d, "Plugins", "Claude Bridge.indigoPlugin",
                          "Contents", "Server Plugin")
        if os.path.isdir(sp):
            return sp
    return None


# ── Shared test doubles ───────────────────────────────────────────────────────

class FakeDevice:
    """A device double that carries whatever it is given. `states` defaults to
    an empty dict; `native` sets the native batteryLevel property; any other
    keyword becomes an attribute (name=, onState=, folderId= ...)."""

    def __init__(self, states=None, native=None, **attrs):
        self.states = states or {}
        if native is not None:
            self.batteryLevel = native
        for key, value in attrs.items():
            setattr(self, key, value)


# The real indigo.Dict and indigo.List are NOT dict/list subclasses, which is
# the whole reason the converters exist. So these doubles must not be either,
# or the tests would pass against code that only ever handled real dicts.

class FakeIndigoDict:
    """Stands in for indigo.Dict: has keys(), but NOT a dict subclass."""

    def __init__(self, data):
        self._d = dict(data)

    def keys(self):
        return self._d.keys()

    def __getitem__(self, k):
        return self._d[k]


class FakeIndigoList:
    """Stands in for indigo.List: iterable, but NOT a list subclass."""

    def __init__(self, items):
        self._items = list(items)

    def __iter__(self):
        return iter(self._items)


# ── plugin.py itself ──────────────────────────────────────────────────────────

_PLUGIN_MODULE = None


def load_plugin_module():
    """Import the bundle's plugin.py against the indigo stub, once.

    plugin.py reads IndigoSecrets.py and a shared plugin_utils.py from the
    Perceptive Automation folder by absolute path. Those are refused here, so a
    test never loads this Mac's real credentials and behaves the same on a CI
    runner; the bundled plugin_utils.py is still used.
    """
    global _PLUGIN_MODULE
    if _PLUGIN_MODULE is not None:
        return _PLUGIN_MODULE
    import importlib.util
    from unittest import mock

    real_spec = importlib.util.spec_from_file_location

    def _spec(name, location, *a, **k):
        if str(location).startswith(INDIGO_ROOT + "/") and "Server Plugin" not in str(location):
            return None
        return real_spec(name, location, *a, **k)

    path = os.path.join(SERVER_PLUGIN, "plugin.py")
    with mock.patch.object(importlib.util, "spec_from_file_location", _spec):
        spec = real_spec("cb_plugin_under_test", path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
    assert module.CLAUDEBRIDGE_BEARER_TOKEN == "", "a real IndigoSecrets.py was loaded"
    _PLUGIN_MODULE = module
    return module


# ── The real dispatcher, with the real registry tools ─────────────────────────

DISPATCH_KEY  = "dispatch-admin-key-5093"
DISPATCH_AUTH = {"authorization": f"Bearer {DISPATCH_KEY}"}


def refusal_of(resp):
    """Why a tools/call reply refused the arguments: it must be a tool result
    marked as an error whose one text is the reason, never a JSON-RPC error."""
    assert "error" not in resp and resp["result"]["isError"] is True, resp
    (part,) = resp["result"]["content"]
    assert part["type"] == "text" and not part["text"].startswith("{"), part
    return part["text"]


def dispatch_tool(tmp_path, tool_name, args, **ctx):
    """Call a registry tool through MCPHandler._handle_tools_call, the way a
    client's tools/call reaches it: scope check, argument coercion, the real
    tool function. `ctx` sets handler attributes the tool reaches
    (plugin_control_handler=..., data_provider=...). Returns the parsed reply.
    A refusal by the dispatcher has `success` and `error` as one by the tool
    itself has them: of the arguments, whose reply is plain text, and by a
    JSON-RPC error, which gives its `code` and `message` too."""
    import json
    import logging
    import threading
    from collections import deque
    from mcp_server.common.tool_cache import ToolCache
    from mcp_server.mcp_handler import MCPHandler
    from mcp_server.security import RateLimiter, ScopeManager

    scopes = tmp_path / "dispatch-scopes.json"
    scopes.write_text(json.dumps({"tokens": {DISPATCH_KEY: {
        "name": "desk", "scopes": ["read", "write", "admin"]}}}), encoding="utf-8")
    log = logging.getLogger("dispatch-tool")
    h = object.__new__(MCPHandler)
    h.logger = log
    h.scope_manager = ScopeManager(scopes_file=str(scopes), logger=log)
    h.rate_limiter = RateLimiter(per_minute=1000, per_day=10_000, admin_multiplier=1.0,
                                 logger=log)
    h.tool_cache = ToolCache(default_ttl=0, logger=log)
    h._telemetry_lock = threading.Lock()
    h._tool_call_log = deque(maxlen=50)
    h._tool_error_count = 0
    h.entity_index_manager = None
    h.change_log = None
    for key, value in ctx.items():
        setattr(h, key, value)
    h._tools = h._build_tools()
    resp = h._handle_tools_call(1, {"name": tool_name, "arguments": args},
                                headers=DISPATCH_AUTH)
    if "error" in resp:
        return {**resp["error"], "success": False, "error": resp["error"]["message"]}
    text = resp["result"]["content"][0]["text"]
    if resp["result"]["isError"] and not text.startswith("{"):
        return {"success": False, "error": text}
    return json.loads(text)
