#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_plugin_restarts.py
# Description: restart_plugin tells the truth in few words, and list_plugins,
#              get_plugin_status and list_plugin_actions say what is running
#              as well as what is on disk, from a fresh look each time.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
import os
import plistlib
from datetime import date
from types import SimpleNamespace

import pytest

from conftest import call_tool
from mcp_server.common import device_props, plugin_prefs, restart_watch
from mcp_server.common.tool_cache import CACHEABLE_TOOLS
from mcp_server.tools.log_query import log_query_handler as lq
from mcp_server.tools.plugin_control import plugin_control_handler as pch
from mcp_server.tools.plugin_control import plugin_scanner

PID = "com.x.widget"
OWN_ID = "com.clives.indigoplugin.claudebridge"


def _app(text):
    return f"Application\t{text}"


STOPPING = [_app('Reloading plugin "Widget 1.0" using API v3.0'),
            _app('Stopping plugin "Widget 1.0" (pid 11)')]
STOPPED = [_app('Stopped plugin "Widget 1.0"')]
STARTING = [_app('Starting plugin "Widget 1.1" (pid 12)')]
STARTED = [_app('Started plugin "Widget 1.1"')]
CLEAN = STOPPING + STOPPED + STARTING + STARTED
DIED = ['Error\tplugin "Widget 1.1" (pid 12) unexpectedly stopped -- restarting in 5 seconds']
IGNORED = [_app("Plugin restart request ignored (plugin is currently stopping or starting)")]


class Plugin:
    """Indigo's answer about one plugin: a snapshot, as the real one is."""

    def __init__(self, house, pid):
        entry = house.plugins.get(pid, {})
        self.pluginId = pid
        self.pluginDisplayName = entry.get("name", "")
        self.pluginVersion = entry.get("loaded", "")
        self.pluginFolderPath = entry.get("path", "")
        self._entry, self._house = entry, house

    def isEnabled(self):
        return self._entry.get("enabled", False)

    def isRunning(self):
        answer = self._entry.get("running", False)
        if callable(answer):
            answer = answer()
        if isinstance(answer, Exception):
            raise answer
        return answer

    def restart(self, waitUntilDone=True):
        assert waitUntilDone is False
        self._house.restarts.append(self.pluginId)
        self._house.on_restart()


class House:
    """An Indigo folder of its own, with bundles, a log and a few devices."""

    def __init__(self, root):
        self.root, self.plugins, self.restarts, self.devices = root, {}, [], []
        self.on_restart = lambda: None
        for sub in ("Plugins", "Plugins (Disabled)", "Logs"):
            (root / sub).mkdir()
        self.log_file = root / "Logs" / f"{date.today():%Y-%m-%d} Events.txt"
        self.log_file.write_text("", encoding="utf-8")

    def bundle(self, folder, pid, name, version, *, disabled=False, **state):
        path = (self.root / ("Plugins (Disabled)" if disabled else "Plugins")
                / f"{folder}.indigoPlugin")
        (path / "Contents" / "Server Plugin").mkdir(parents=True, exist_ok=True)
        with open(path / "Contents" / "Info.plist", "wb") as fh:
            plistlib.dump({"CFBundleIdentifier": pid, "CFBundleDisplayName": name,
                           "PluginVersion": version, "CFBundleVersion": "1.0.0"}, fh)
        if pid not in self.plugins or state:
            self.plugins[pid] = {"name": name, "loaded": version, "path": str(path),
                                 "enabled": not disabled, "running": not disabled, **state}
        return path

    def log(self, lines):
        with open(self.log_file, "a", encoding="utf-8") as fh:
            for i, line in enumerate(lines):
                fh.write(f"{date.today()} 09:00:{i % 60:02d}.000\t{line}\n")


@pytest.fixture
def house(tmp_path, monkeypatch):
    h = House(tmp_path)

    class Devices:
        @staticmethod
        def iter(wanted=""):
            # As loose as a server may be: another plugin's device is in it.
            if isinstance(h.devices, Exception):
                raise h.devices
            assert wanted == PID
            return iter(h.devices)

    fake = SimpleNamespace(
        server=SimpleNamespace(getPlugin=lambda pid: Plugin(h, pid),
                               getInstallFolderPath=lambda: str(tmp_path)),
        devices=Devices)
    monkeypatch.setattr(pch, "indigo", fake)
    monkeypatch.setattr(plugin_scanner, "indigo", fake)
    monkeypatch.setattr(lq, "_LOG_ROOT", str(tmp_path / "Logs"))
    # A clock that moves only when the handler sleeps, so no test waits.
    h.now = 1000.0
    monkeypatch.setattr(pch, "time", SimpleNamespace(
        monotonic=lambda: h.now, sleep=lambda s: setattr(h, "now", h.now + s)))
    handler = pch.PluginControlHandler(None, logger=logging.getLogger("t-restarts"))
    handler.RESTART_SETTLE = 0.25
    h.reads = 0
    read = handler._read_restart

    def counted(watch):
        h.reads += 1
        return read(watch)
    handler._read_restart = counted
    h.handler = handler
    h.ctx = SimpleNamespace(logger=logging.getLogger("t"), plugin_control_handler=handler)
    h.call = lambda tool, **args: call_tool(h.ctx, tool, **args)

    def restart(lines=(), wait=0.6, plugin=PID):
        h.on_restart = lambda: h.log(lines)
        return h.call("restart_plugin", plugin_id=plugin, wait_seconds=wait)
    h.restart = restart
    h.bundle("Widget", PID, "Widget", "1.1", loaded="1.0")
    return h


def _device(i, name, error="", enabled=True, plugin=PID):
    return SimpleNamespace(id=i, name=name, errorState=error, enabled=enabled, pluginId=plugin)


# ── a restart that went well ─────────────────────────────────────────────────

def test_a_clean_restart_is_a_short_reply_with_no_log(house):
    house.devices = [_device(1, "One"), _device(2, "Two"), _device(9, "Not ours", "x", plugin="o")]
    out = house.restart(CLEAN + ["Widget\tHello"] * 80)
    assert out["success"] is True and out["started"] is True and out["running"] is True
    assert out["running_version"] == "1.1" and out["devices"] == 2
    assert out["errors"] == 0 and out["warnings"] == 0
    assert "Widget restarted as 1.1" in out["message"] and "2 devices, none in error" in out["message"]
    assert "log" not in out and "devices_in_error" not in out
    assert len(json.dumps(out)) < 450


def test_devices_in_error_are_named_and_a_disabled_one_is_not_a_fault(house):
    house.devices = [_device(1, "One", "offline"), _device(2, "Two"),
                     _device(3, "Off by choice", "offline", enabled=False)]
    out = house.restart(CLEAN)
    assert out["devices"] == 3
    assert out["devices_in_error"] == [{"id": 1, "name": "One", "error": "offline"}]
    assert "3 devices, 1 in error" in out["message"]


def test_only_so_many_devices_in_error_are_listed_and_all_are_counted(house):
    house.devices = [_device(i, f"D{i}", "offline") for i in range(1, 26)]
    out = house.restart(CLEAN)
    assert len(out["devices_in_error"]) == 20 and "25 devices, 25 in error" in out["message"]


def test_devices_that_cannot_be_read_are_not_reported_as_none(house):
    house.devices = RuntimeError("no")
    out = house.restart(CLEAN)
    assert out["success"] is True and out["devices"] is None
    assert "could not be read" in out["message"]


# ── a restart that did not ───────────────────────────────────────────────────

def test_a_plugin_that_dies_just_after_starting_is_a_failure_with_the_reason(house):
    out = house.restart(CLEAN + DIED)
    assert out["success"] is False and out["started"] is False
    assert "unexpectedly stopped" in out["error"]
    assert any("unexpectedly stopped" in e["Message"] for e in out["log"])


def test_a_plugin_that_stops_again_with_no_error_line_is_a_failure(house):
    out = house.restart(CLEAN + [_app('Stopping plugin "Widget 1.1" (pid 12)'),
                                 _app('Stopped plugin "Widget 1.1"')])
    assert out["success"] is False and "did not stay up" in out["error"]
    assert "log says" not in out["error"], "the log holds no such words"


# The first lines and their order as Indigo 2026.1 logged them for a small test
# plugin on 22-12-2026.
def _raised(where, error):
    return [f"Widget Error\tError in plugin execution {where}:\n\nTraceback (most recent call last):\n"
            f'  File "plugin.py", line 20, in {where}\n{error}']


def test_a_startup_that_raised_is_a_failure_although_indigo_calls_it_running(house):
    out = house.restart(CLEAN + _raised("startup", "ValueError: no port is set"))
    assert out["success"] is False and out["running"] is True
    assert out["startup_error"] == "ValueError: no port is set (plugin.py, line 20)"
    assert "startup() failed" in out["error"] and "no port is set" in out["error"]
    last = house.call("get_plugin_status", plugin_id=PID)["status"]["last_restart"]
    assert last["startup_error"] == "ValueError: no port is set (plugin.py, line 20)"
    assert "startup() failed" in last["message"]
    out = house.restart(CLEAN)
    assert out["success"] is True and "startup_error" not in out


def test_the_old_runs_startup_error_is_not_the_new_ones(house):
    house.restart(CLEAN + _raised("startup", "ValueError: no port is set"))
    house.log(CLEAN)
    last = house.call("get_plugin_status", plugin_id=PID)["status"]["last_restart"]
    assert last["stage"] == "started" and "startup_error" not in last


def test_a_plugin_that_cannot_be_loaded_gives_its_own_error_as_the_reason(house):
    house.plugins[PID]["running"] = False
    out = house.restart(STOPPING + STOPPED + STARTING
                        + _raised("InitializeMain", "ModuleNotFoundError: No module named 'ab'")
                        + [_app('Stopping plugin "Widget 1.1" (pid 12)'),
                           _app('Stopped plugin "Widget 1.1"')])
    assert out["success"] is False and out["started"] is False
    assert "did not stay up" in out["error"] and "No module named 'ab'" in out["error"]


def test_an_error_line_that_only_quotes_those_words_is_not_a_failed_startup(house):
    out = house.restart(CLEAN + ["Widget Error\tlast time: Error in plugin execution startup: x"])
    assert out["success"] is True and out["errors"] == 1 and "startup_error" not in out


def test_a_restart_whose_log_could_not_be_read_is_not_called_clean(house):
    """The start line, or an error, may be in the part nobody could read."""
    name = f"{date.today().isoformat()} Events.txt"
    log = house.root / "Logs" / name
    if log.exists():
        log.unlink()
    log.mkdir()                                     # there, and cannot be read
    house.on_restart = lambda: None
    out = house.call("restart_plugin", plugin_id=PID, wait_seconds=0.6)
    assert out["log_not_read"] == [name] and "could not be read" in out["message"]
    assert out["started"] is None and out["errors"] is None and out["warnings"] is None
    last = house.call("get_plugin_status", plugin_id=PID)["status"]["last_restart"]
    assert last["log_not_read"] == [name] and "could not be read" in last["message"]
    assert last["errors"] is None and last["warnings"] is None


def test_indigos_own_plugins_are_logged_as_an_interface(house):
    out = house.restart([line.replace(" plugin ", " interface ") for line in CLEAN])
    assert out["success"] is True and out["started"] is True and out["running_version"] == "1.1"


def test_a_start_that_timed_out_is_a_failure(house):
    out = house.restart(STOPPING + STOPPED + STARTING + [
        'Error\ttimeout waiting for plugin "Widget 1.1" (pid 12) to initialize'])
    assert out["success"] is False and "timeout waiting" in out["error"]


def test_started_and_not_running_yet_is_still_starting(house):
    """Indigo logs "Started plugin" as startup() begins, so a long one is not a
    failure, and it is not a finished restart either."""
    house.plugins[PID]["running"] = False
    out = house.restart(CLEAN)
    assert out["success"] is True and out["running"] is False and out["started"] is False
    assert out["stage"] == "starting" and out["running_version"] is None and "devices" not in out
    assert "still starting" in out["message"] and "get_plugin_status" in out["message"]
    assert "restarted" not in out["message"]


def test_a_slow_startup_has_the_whole_of_the_wait_to_finish(house):
    asked = []
    house.plugins[PID]["running"] = lambda: asked.append(1) or len(asked) > 16
    out = house.restart(CLEAN, wait=None)
    assert out["success"] is True and out["running"] is True and out["started"] is True
    assert len(asked) == 17, "asked again until it was running, and no longer"
    house.plugins[PID]["running"] = False
    assert house.restart(CLEAN, wait=None)["waited_seconds"] == 10, "and never past the wait"


def test_a_death_logged_while_it_is_not_running_ends_the_wait(house):
    asked = []
    house.plugins[PID]["running"] = \
        lambda: asked.append(1) or (house.log(DIED) if len(asked) == 2 else None) or False
    out = house.restart(CLEAN, wait=20)
    assert out["success"] is False and "unexpectedly stopped" in out["error"]
    assert len(asked) == 3


def test_started_and_not_running_long_after_is_a_failure_in_the_status(house):
    house.restart(CLEAN)
    house.plugins[PID]["running"] = False
    status = house.call("get_plugin_status", plugin_id=PID)["status"]
    assert status["last_restart"]["stage"] == "starting"
    assert "still starting" in status["last_restart"]["message"]
    house.now += 90
    last = house.call("get_plugin_status", plugin_id=PID)["status"]["last_restart"]
    assert last["stage"] == "failed" and "says it is not running" in last["message"]


# ── a plugin that keeps dying ────────────────────────────────────────────────

RELOADED = [_app('Reloading plugin "Widget 1.1" using API v3.0')]


def test_a_plugin_that_died_and_was_started_again_is_not_a_good_restart(house):
    out = house.restart(CLEAN + DIED + RELOADED + STARTING + STARTED)
    assert out["success"] is False and out["started"] is True and out["running"] is True
    assert out["crashes_since_restart"] == 1 and out["errors"] == 1
    assert "errors_while_stopping" not in out, "the new run died, not the old one"
    assert "failed once" in out["error"] and "unexpectedly stopped" in out["error"]
    assert any("unexpectedly stopped" in e["Message"] for e in out["log"])


def test_the_status_counts_the_crashes_since_a_good_restart(house):
    assert house.restart(CLEAN)["success"] is True
    status = lambda: house.call("get_plugin_status", plugin_id=PID)["status"]["last_restart"]
    assert status() == {"asked_seconds_ago": 0, "stage": "started", "errors": 0, "warnings": 0}
    house.log((DIED + RELOADED + STARTING + STARTED) * 3)
    last = status()
    assert last["stage"] == "started" and last["crashes_since_restart"] == 3
    assert "failed 3 times" in last["message"] and "unexpectedly stopped" in last["message"]
    # Between two of them it is on its way up, not shutting down.
    house.log(DIED + RELOADED)
    last = status()
    assert last["stage"] == "stopped" and last["crashes_since_restart"] == 4
    assert "is starting it again" in last["message"]


def test_a_stop_and_a_new_start_after_the_crashes_begin_afresh(house):
    out = house.restart(CLEAN + DIED + RELOADED + STARTING + STARTED + CLEAN)
    assert out["success"] is True and "crashes_since_restart" not in out and out["errors"] == 0


def test_the_status_tells_the_errors_of_the_new_run(house):
    house.restart(CLEAN)
    house.log(["Widget Error\tCould not reach the bridge: boom", "Widget Warning\thm"])
    last = house.call("get_plugin_status", plugin_id=PID)["status"]["last_restart"]
    assert last["stage"] == "started" and last["errors"] == 1 and last["warnings"] == 1
    assert "1 error and 1 warning" in last["message"] and "query_event_log" in last["message"]
    assert " in 0 s" not in last["message"], "it did not wait, so it cannot say how long it took"


def test_one_death_that_indigo_logs_twice_is_one(house):
    twice = DIED + ['Error\tplugin "Widget 1.1" (pid 12) failed to start']
    out = house.restart(CLEAN + twice)
    assert out["success"] is False and out["crashes_since_restart"] == 1
    assert "times" not in out["error"]
    out = house.restart(CLEAN + (twice + RELOADED + STARTING) + twice)
    assert out["stage"] == "failed" and out["crashes_since_restart"] == 2
    assert "failed 2 times since this restart" in out["error"]


def test_the_old_run_dying_before_the_new_one_began_is_not_counted(house):
    assert "crashes_since_restart" not in house.restart(DIED, wait=0.3)
    out = house.restart(DIED + RELOADED + STARTING + STARTED)
    assert out["success"] is True and out["errors"] == 0 and out["errors_while_stopping"] == 1


def test_a_late_start_is_not_counted_as_a_crash(house):
    out = house.restart(STOPPING + STOPPED + STARTING + [
        'Error\ttimeout waiting for plugin "Widget 1.1" (pid 12) to initialize'] + STARTED)
    assert out["success"] is True and "crashes_since_restart" not in out and out["errors"] == 1


def test_a_plugin_switched_off_since_is_said_to_be_switched_off(house):
    house.restart(CLEAN)
    house.plugins[PID].update(enabled=False, running=False)
    house.log([_app('Stopping plugin "Widget 1.1" (pid 12)'), _app('Stopped plugin "Widget 1.1"')])
    last = house.call("get_plugin_status", plugin_id=PID)["status"]["last_restart"]
    assert last["stage"] == "switched off" and "switched off since" in last["message"]
    assert "did not stay up" not in last["message"]


def test_running_that_cannot_be_told_is_null_and_said(house):
    house.plugins[PID]["running"] = AttributeError("old Indigo")
    out = house.restart(CLEAN)
    assert out["success"] is True and out["running"] is None
    assert "could not say" in out["message"]


# ── still on the way ─────────────────────────────────────────────────────────

@pytest.mark.parametrize("lines, stage, words", [
    (STOPPING, "stopping", "still shutting down"),
    (STOPPING + STOPPED, "stopped", "has not started again"),
    (STOPPING + STOPPED + STARTING, "starting", "still starting"),
    ([], "asked", "had not logged"),
])
def test_an_unfinished_restart_says_where_it_is_and_not_to_restart_again(house, lines, stage,
                                                                         words):
    out = house.restart(lines, wait=0.3)
    assert out["success"] is True and out["started"] is False and out["stage"] == stage
    assert words in out["message"] and "Do not restart it again" in out["message"]
    assert "get_plugin_status in" in out["message"]
    assert "running" not in out, "Indigo would still be answering for the old run"


def test_the_default_wait_is_not_longer():
    assert pch.PluginControlHandler.RESTART_WAIT_DEFAULT == 10
    assert pch.PluginControlHandler.RESTART_WAIT_MAX == 20


def test_a_longer_wait_than_the_most_is_cut(house):
    out = house.restart(STOPPING, wait=3600)
    assert out["stage"] == "stopping" and out["waited_seconds"] == 20


def test_a_restart_that_goes_back_a_step_is_waited_for_again(house):
    """The lines of a second restart can follow the first one's Started."""
    more = {2: STOPPING, 3: STOPPED + STARTING + STARTED}
    read = house.handler._read_restart

    def growing(watch):
        house.log(more.pop(house.reads + 1, []))
        return read(watch)
    house.handler._read_restart = growing
    out = house.restart(CLEAN, wait=10)
    assert out["started"] is True and house.reads == 4


def test_get_plugin_status_says_how_a_restart_that_outlasted_its_wait_went(house):
    house.restart(STOPPING, wait=0.1)
    last = house.call("get_plugin_status", plugin_id=PID)["status"]["last_restart"]
    assert last["stage"] == "stopping" and "still shutting down" in last["message"]
    house.log(STOPPED + STARTING + STARTED)
    assert house.call("get_plugin_status", plugin_id=PID)["status"]["last_restart"]["stage"] == \
        "started"
    house.log(DIED)
    last = house.call("get_plugin_status", plugin_id=PID)["status"]["last_restart"]
    assert "unexpectedly stopped" in last["message"]
    house.now += 601
    assert "last_restart" not in house.call("get_plugin_status", plugin_id=PID)["status"]


def test_a_restart_without_a_wait_is_followed_by_the_status_too(house):
    out = house.restart(CLEAN, wait=0)
    assert out["success"] is True and "started" not in out
    status = house.call("get_plugin_status", plugin_id=PID)["status"]
    assert status["last_restart"]["stage"] == "started"


# ── a request Indigo ignored ─────────────────────────────────────────────────

def test_an_ignored_request_is_not_the_other_restarts_success(house):
    out = house.restart(IGNORED + STOPPED + STARTING + STARTED, wait=5)
    assert out["success"] is False and out["restart_ignored"] is True
    assert out["started"] is False and "ignored" in out["error"]
    assert out["waited_seconds"] < 2, "nothing is gained by holding the web server"
    assert any("request ignored" in e["Message"] for e in out["log"])


def test_an_ignored_request_does_not_wait_for_the_other_restart_to_end(house):
    out = house.restart(IGNORED, wait=5)
    assert out["success"] is False and out["restart_ignored"] is True
    assert "Ask get_plugin_status" in out["error"]
    assert out["waited_seconds"] < 2


def test_an_ignored_request_ends_the_wait_even_when_the_plugin_is_not_running(house):
    house.plugins[PID]["running"] = False
    out = house.restart(IGNORED + STOPPED + STARTING + STARTED, wait=5)
    assert out["restart_ignored"] is True and house.reads < 6
    assert "running" not in out and "stage" not in out


def test_an_ignored_line_is_not_counted_as_a_warning(house):
    out = house.restart(IGNORED)
    assert out["restart_ignored"] is True and out["warnings"] == 0


def test_an_ignored_line_after_our_own_restart_began_is_someone_elses(house):
    out = house.restart(STOPPING + IGNORED * 6 + STOPPED + STARTING + STARTED)
    assert out["success"] is True and "restart_ignored" not in out
    assert "log" not in out


def test_an_ignored_line_just_before_our_restart_began_is_someone_elses(house):
    out = house.restart(IGNORED + CLEAN)
    assert out["success"] is True and "restart_ignored" not in out
    assert "log" not in out


# ── whose errors they are ────────────────────────────────────────────────────

def test_errors_of_the_old_run_are_kept_apart(house):
    out = house.restart(STOPPING + ["Widget Error\tshutdown went wrong",
                                    "Widget Warning\tstill busy"]
                        + STOPPED + STARTING + STARTED)
    assert out["success"] is True and out["errors"] == 0 and out["warnings"] == 0
    assert out["errors_while_stopping"] == 1 and out["warnings_while_stopping"] == 1
    assert "error" not in out["message"].replace("none in error", "")
    assert any("shutdown went wrong" in e["Message"] for e in out["log"])


def test_errors_before_the_new_run_has_begun_are_the_old_ones(house):
    out = house.restart(STOPPING + ["Widget Error\tshutdown went wrong"] + STOPPED, wait=0.2)
    assert out["stage"] == "stopped"
    assert out["errors"] == 0 and out["errors_while_stopping"] == 1


def test_a_process_that_dies_while_it_is_stopped_is_the_old_runs_end(house):
    old = ['Error\tplugin "Widget 1.0" (pid 11) unexpectedly stopped -- restarting in 5 seconds']
    for lines in (STOPPING + old, STOPPING + STOPPED + old):
        out = house.restart(lines, wait=0.2)
        assert out["success"] is True and out["stage"] == "stopped"
        assert "crashes_since_restart" not in out
    out = house.restart(STOPPING + STOPPED + old + STARTING + STARTED)
    assert out["success"] is True and out["errors"] == 0 and out["errors_while_stopping"] == 1


def test_a_device_with_the_plugins_name_is_not_the_plugin(house):
    out = house.restart(CLEAN + ['Error\tdevice "Widget" failed to start timer',
                                 'Error\tdevice "Widget 2" failed to start timer'])
    assert out["success"] is True and out["errors"] == 0


def test_a_forced_stop_is_followed_by_its_process_number(house):
    out = house.restart(STOPPING + [
        'Warning\tplugin "Widget 1.0" (pid 11) failed to quit after polite request '
        "-- forcing it to quit now",
        _app("Stopped plugin process (pid 99)")], wait=0.2)
    assert out["stage"] == "stopping", "process 99 is another plugin's"
    out = house.restart(STOPPING + [_app("Stopped plugin process (pid 11)")], wait=0.2)
    assert out["stage"] == "stopped"


def test_every_error_is_in_the_log_and_the_cut_is_said(house):
    out = house.restart(STOPPING + STOPPED + STARTING + ["Widget Error\tthe first fault"]
                        + ["Widget\tplain line"] * 60 + ["Widget Requirements Error\tpip failed"]
                        + STARTED)
    assert out["errors"] == 2 and "2 errors" in out["message"]
    said = [e["Message"] for e in out["log"]]
    assert "the first fault" in said and "pip failed" in said and "plain line" not in said
    assert out["log_lines_left_out"] == 60


def test_a_flood_of_errors_is_cut_in_the_middle_and_counted(house):
    out = house.restart(STARTING + [f"Widget Error\tfault {i} " + "x" * 5000 for i in range(200)]
                        + STARTED)
    assert out["errors"] == 200
    faults = [e for e in out["log"] if e["TypeStr"] == "Widget Error"]
    assert len(faults) == restart_watch.PROBLEM_LINES_MAX
    assert faults[0]["Message"].startswith("fault 0 ") and "fault 199" in faults[-1]["Message"]
    assert out["errors_and_warnings_left_out"] == 160
    assert "characters left out" in faults[0]["Message"]
    assert all(len(e["Message"]) < 1600 for e in out["log"])


# ── names and versions that change ───────────────────────────────────────────

def test_a_new_display_name_is_recognised(house):
    house.on_restart = lambda: (house.bundle("Widget", PID, "House Widget", "2.0"),
                                house.log(STOPPING + STOPPED + [
                                    _app('Starting plugin "House Widget 2.0" (pid 12)'),
                                    "House Widget Error\toops",
                                    _app('Started plugin "House Widget 2.0"')]))
    out = house.call("restart_plugin", plugin_id=PID, wait_seconds=0.6)
    assert out["started"] is True and out["running_version"] == "2.0"
    assert out["errors"] == 1 and "House Widget restarted" in out["message"]


def test_the_old_name_is_known_from_the_bundle_when_indigo_gives_none(house):
    house.plugins[PID].update(name="", loaded="")
    house.on_restart = lambda: (house.bundle("Widget", PID, "House Widget", "2.0"),
                                house.log([_app('Stopping plugin "Widget 1.1" (pid 11)')]))
    out = house.call("restart_plugin", plugin_id=PID, wait_seconds=0.3)
    assert out["stage"] == "stopping"


def test_of_two_names_the_longer_one_gives_the_version():
    entries = [{"TimeStamp": "", "TypeStr": "Application",
                "Message": 'Started plugin "Widget Pro 2.0"'}]
    for names in (["Widget", "Widget Pro"], ["Widget Pro", "Widget"]):
        assert restart_watch.summarise(entries, names)["version"] == "2.0"


def test_a_version_with_a_space_is_recognised(house):
    house.bundle("Widget", PID, "Widget", "1.1 beta 2")
    out = house.restart([_app('Starting plugin "Widget 1.1 beta 2" (pid 12)'),
                         _app('Started plugin "Widget 1.1 beta 2"')])
    assert out["started"] is True and out["running_version"] == "1.1 beta 2"


def test_a_similarly_named_plugin_is_still_not_this_one(house):
    house.bundle("Widget Pro", "com.x.pro", "Widget Pro", "2.0")
    out = house.restart([_app('Started plugin "Widget Pro 2.0"'), "Widget Pro Error\tno"], wait=0.2)
    assert out["started"] is False and out["errors"] == 0


def test_an_update_through_the_client_writes_the_name_without_quotes():
    entries = [{"TimeStamp": "", "TypeStr": "Application", "Message": m} for m in (
        "Stopping plugin Widget (pid 11)", "Stopped plugin Widget",
        "Upgrading plugin Widget to newer version 1.1 (previous version moved to trash)",
        'Loading plugin "Widget 1.1" using API v3.0', 'Starting plugin "Widget 1.1" (pid 12)')]
    assert [restart_watch.summarise(entries[:n], "Widget")["stage"] for n in (1, 2, 4, 5)] == \
        ["stopping", "stopped", "stopped", "starting"]


# ── which plugin ─────────────────────────────────────────────────────────────

@pytest.mark.parametrize("said", ["Widget", "widget", PID, "Widget.indigoPlugin"])
def test_a_restart_takes_a_name_as_well_as_an_id(house, said):
    out = house.restart(CLEAN, plugin=said)
    assert out["success"] is True and out["plugin_id"] == PID and house.restarts == [PID]


def test_an_unclear_name_restarts_nothing(house):
    house.bundle("Widget Pro", "com.x.pro", "Widget Pro", "2.0")
    out = house.restart(CLEAN, plugin="Widg")
    assert out["success"] is False and PID in out["error"] and "com.x.pro" in out["error"]
    assert house.restarts == []


def test_claude_bridge_is_refused_by_name_too(house):
    house.bundle("Claude Bridge", OWN_ID, "Claude Bridge", "3.0")
    for said in ("Claude Bridge", "claude-bridge", OWN_ID):
        out = house.restart(CLEAN, plugin=said)
        assert out["success"] is False and "Plugins menu" in out["error"]
    assert house.restarts == []


def test_folders_that_cannot_be_read_do_not_mean_not_installed(house, monkeypatch):
    monkeypatch.setattr(house.handler, "_scan_plugins",
                        lambda include_disabled: (_ for _ in ()).throw(OSError("denied")))
    assert house.call("get_plugin_status", plugin_id=PID)["status"]["running"] is True
    out = house.call("get_plugin_status", plugin_id="com.x.other")
    assert out["success"] is False and "Could not look" in out["error"] and "denied" in out["error"]


# ── running, and on disk ─────────────────────────────────────────────────────

def test_status_tells_the_running_version_from_the_one_on_disk(house):
    status = house.call("get_plugin_status", plugin_id="Widget")["status"]
    assert status["version"] == "1.1" and status["running_version"] == "1.0"
    assert status["restart_needed"] is True and "restart" in status["note"]
    house.plugins[PID]["loaded"] = "1.1"
    status = house.call("get_plugin_status", plugin_id=PID)["status"]
    assert status["restart_needed"] is False and "note" not in status


def test_versions_that_are_not_known_are_null_not_a_mismatch(house):
    house.plugins[PID]["loaded"] = ""
    status = house.call("get_plugin_status", plugin_id=PID)["status"]
    assert status["running_version"] is None and status["restart_needed"] is None
    house.plugins[PID].update(running=False, loaded="1.0")
    status = house.call("get_plugin_status", plugin_id=PID)["status"]
    assert status["running_version"] is None and status["restart_needed"] is False


def test_a_bundle_that_gives_no_version_is_not_a_mismatch(house):
    path = os.path.join(house.plugins[PID]["path"], "Contents", "Info.plist")
    with open(path, "wb") as fh:
        plistlib.dump({"CFBundleIdentifier": PID, "CFBundleDisplayName": "Widget"}, fh)
    status = house.call("get_plugin_status", plugin_id=PID)["status"]
    assert status["version"] == "Unknown" and status["restart_needed"] is None


def _elsewhere(house, version, actions=""):
    """A copy of the plugin outside Plugins, which the server runs it from."""
    path = house.root / "Elsewhere" / "Widget.indigoPlugin"
    (path / "Contents" / "Server Plugin").mkdir(parents=True, exist_ok=True)
    if version:
        with open(path / "Contents" / "Info.plist", "wb") as fh:
            plistlib.dump({"CFBundleIdentifier": PID, "PluginVersion": version}, fh)
    if actions:
        (path / "Contents" / "Server Plugin" / "Actions.xml").write_text(actions, encoding="utf-8")
    house.plugins[PID].update(path=str(path), loaded="0.3")
    return str(path)


def test_a_plugin_run_from_another_folder_is_compared_with_that_copy(house):
    path = _elsewhere(house, "0.3")
    status = house.call("get_plugin_status", plugin_id=PID)["status"]
    assert status["restart_needed"] is False and status["running_from"] == path
    assert status["version"] == "1.1" and status["running_version"] == "0.3"
    assert "another folder" in status["note"] and "restart" not in status["note"]
    out = house.call("list_plugins")
    row = next(p for p in out["plugins"] if p["id"] == PID)
    assert "restart_needed" not in out and "restart_needed" not in row
    assert row["running_version"] == "0.3" and row["running_from"] == path

    _elsewhere(house, "0.4")
    status = house.call("get_plugin_status", plugin_id=PID)["status"]
    assert status["restart_needed"] is True and "0.4 is on disk" in status["note"]


def test_another_folder_with_no_version_in_it_is_not_known(house):
    _elsewhere(house, "")
    status = house.call("get_plugin_status", plugin_id=PID)["status"]
    assert status["restart_needed"] is None and "another folder" in status["note"]


def test_the_plugins_folder_reached_by_a_link_is_not_another_folder(house):
    (house.root / "Link").symlink_to(house.root / "Plugins")
    real = house.plugins[PID]["path"]
    house.plugins[PID]["path"] = real.replace("/Plugins/", "/Link/")
    status = house.call("get_plugin_status", plugin_id=PID)["status"]
    assert "running_from" not in status and status["restart_needed"] is True


def test_the_actions_listed_are_those_of_the_copy_that_runs(house):
    _elsewhere(house, "0.3", "<Actions><Action id='here'><Name>Here</Name></Action></Actions>")
    out = house.call("list_plugin_actions", plugin_id=PID)
    assert [a["action_type_id"] for a in out["actions"]] == ["here"]


def test_the_installed_actions_are_listed_when_the_running_copy_keeps_none(house):
    installed = os.path.join(house.plugins[PID]["path"], "Contents", "Server Plugin")
    with open(os.path.join(installed, "Actions.xml"), "w", encoding="utf-8") as fh:
        fh.write("<Actions><Action id='there'><Name>There</Name></Action></Actions>")
    _elsewhere(house, "0.3")
    out = house.call("list_plugin_actions", plugin_id=PID)
    assert [a["action_type_id"] for a in out["actions"]] == ["there"]


# ── saved settings ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("disabled", [False, True])
def test_a_secure_setting_is_hidden_for_a_disabled_plugin_too(house, monkeypatch, disabled):
    path = house.bundle("Gate", "com.x.gate", "Gate", "1.0", disabled=disabled)
    prefs = house.root / "Prefs"
    prefs.mkdir()
    (prefs / "com.x.gate.indiPref").write_text(
        '<Prefs type="dict"><gate type="string">4711</gate></Prefs>', encoding="utf-8")
    monkeypatch.setattr(plugin_prefs, "PREFS_DIR_OVERRIDE", str(prefs))
    monkeypatch.setattr(device_props, "PLUGINS_DIR_OVERRIDE", str(house.root / "Plugins"))
    monkeypatch.setattr(device_props, "_CONTENTS_BY_PLUGIN", {})
    monkeypatch.setattr(device_props, "_PLUGIN_SCAN_AT", None)
    config = path / "Contents" / "Server Plugin" / "PluginConfig.xml"
    config.write_text('<PluginConfig><Field id="gate" secure="true"/></PluginConfig>',
                      encoding="utf-8")
    out = house.call("get_plugin_status", plugin_id="Gate", include_prefs=True)
    assert out["prefs"] == {"gate": plugin_prefs.MASK} and out["prefs_hidden"] == ["gate"]
    assert "marked secure" in out["prefs_note"]
    config.write_text("<PluginConfig><broken", encoding="utf-8")
    out = house.call("get_plugin_status", plugin_id="Gate", include_prefs=True)
    assert "could not be read" in out["prefs_note"]


def test_list_plugins_names_the_enabled_ones_that_are_not_running(house):
    house.bundle("Dead", "com.x.dead", "Dead One", "1.0", running=False)
    house.bundle("Off", "com.x.off", "Off One", "1.0", disabled=True)
    house.bundle("Odd", "com.x.odd", "Odd One", "1.0", running=AttributeError("?"))
    out = house.call("list_plugins", include_disabled=True)
    rows = {p["id"]: p for p in out["plugins"]}
    assert out["count"] == 4 and out["not_running"] == ["Dead One"]
    assert out["running_not_known"] == ["Odd One"] and rows["com.x.odd"]["running"] is None
    assert out["restart_needed"] == ["Widget"] and rows[PID]["running_version"] == "1.0"
    assert "restart_needed" not in rows["com.x.dead"]
    assert len(house.call("list_plugins")["plugins"]) == 3


def test_nothing_is_answered_from_an_old_scan(house):
    assert "list_plugins" not in CACHEABLE_TOOLS
    assert house.call("list_plugins")["count"] == 1
    house.call("get_plugin_status", plugin_id=PID)
    house.bundle("Widget", PID, "Widget", "3.0", loaded="1.0")
    house.bundle("New", "com.x.new", "New One", "1.0")
    assert {p["version"] for p in house.call("list_plugins")["plugins"]} == {"3.0", "1.0"}
    assert house.call("get_plugin_status", plugin_id=PID)["status"]["version"] == "3.0"
    assert house.call("get_plugin_status", plugin_id="com.x.new")["success"] is True
    house.plugins["com.x.new"]["enabled"] = False
    assert house.call("list_plugins")["count"] == 1


def test_an_old_copy_in_the_disabled_folder_is_not_a_second_plugin(house):
    old = house.root / "Plugins (Disabled)" / "Widget old.indigoPlugin"
    (old / "Contents").mkdir(parents=True)
    (old / "Contents" / "Info.plist").write_bytes(plistlib.dumps(
        {"CFBundleIdentifier": PID, "CFBundleDisplayName": "Widget", "PluginVersion": "0.1"}))
    out = house.call("list_plugins", include_disabled=True)
    assert [p["version"] for p in out["plugins"]] == ["1.1"]
    # Indigo says which one it uses.
    house.plugins[PID]["path"] = str(old)
    out = house.call("list_plugins", include_disabled=True)
    assert [p["version"] for p in out["plugins"]] == ["0.1"]


def test_actions_are_marked_as_read_from_a_bundle_that_is_not_running(house):
    path = os.path.join(house.plugins[PID]["path"], "Contents", "Server Plugin", "Actions.xml")
    with open(path, "wb") as fh:
        fh.write('<?xml version="1.0" encoding="ISO-8859-1"?><Actions><Action id="go">'
                 "<Name>D\u00e9marrer</Name><CallbackMethod>go</CallbackMethod></Action>"
                 "</Actions>".encode("latin-1"))
    out = house.call("list_plugin_actions", plugin_id="widget")
    assert out["success"] is True, out
    assert out["actions"][0]["name"] == "D\u00e9marrer"
    assert out["version"] == "1.1" and out["running_version"] == "1.0"
    assert any("needs a restart" in n for n in out["notes"])


@pytest.mark.parametrize("logged, said", [
    # As Indigo 2026.1.0 logged it on 22-12-2026.
    ('Error in plugin execution startup:\n\n  File "plugin.py", line 13, in startup\n'
     'type: test: dies in startup\n', "test: dies in startup (plugin.py, line 13)"),
    ('Error in plugin execution InitializeMain:\n\n  File "plugin.py", line 7, in <module>\n'
     'type: test: dies at import\n', "test: dies at import (plugin.py, line 7)"),
    # The plugin's own line, not the library's beneath it.
    ('Error in plugin execution startup:\n\nTraceback (most recent call last):\n'
     '  File "/x/Widget.indigoPlugin/Contents/Server Plugin/plugin.py", line 40, in startup\n'
     '  File "/usr/lib/python3.13/socket.py", line 850, in create_connection\n'
     'ConnectionRefusedError: [Errno 61] Connection refused',
     "ConnectionRefusedError: [Errno 61] Connection refused (plugin.py, line 40)"),
    ('Error in plugin execution startup:\n\n  File "/usr/lib/python3.13/json/decoder.py", line 9, in x\n'
     'ValueError: bad', "ValueError: bad (decoder.py, line 9)"),
    ("Error in plugin execution startup:\n\ntype: ", "type:"),
    ("Error in plugin execution startup:\n\nno place", "no place"),
    ("Error in plugin execution startup:", "Error in plugin execution startup"),
])
def test_what_was_raised_is_said_with_the_plugins_own_line(logged, said):
    assert restart_watch._what_was_raised(logged) == said


def test_another_plugins_words_about_this_one_are_not_its_failure(house):
    """A plugin that watches others may write Indigo's own words, of last week."""
    house.bundle("Widget", PID, "Widget", "1.1")
    out = house.restart(CLEAN + [
        'Watchdog Error\tplugin "Widget 1.1" unexpectedly stopped yesterday',
        'Server Watch Error\tplugin "Widget 1.1" unexpectedly stopped on Friday',
        'Watchdog\tplugin "Widget 1.1" failed to start last week'])
    assert out["success"] is True, out
    last = house.call("get_plugin_status", plugin_id=PID)["status"]["last_restart"]
    assert not last.get("crashes") and not last.get("errors") and "yesterday" not in str(last)
    assert "Friday" not in str(last)


# ── what is read in the log ──────────────────────────────────────────────────

def test_a_byte_that_is_not_utf8_does_not_lose_the_log(house):
    def write():
        house.log(CLEAN)
        with open(house.log_file, "ab") as fh:
            fh.write(f"{date.today()} 09:01:00.000\tWidget\tcaf".encode() + b"\xe9\n")
    house.on_restart = write
    out = house.call("restart_plugin", plugin_id=PID, wait_seconds=0.6)
    assert out["success"] is True and out["started"] is True, out


def test_only_indigo_says_that_a_plugin_stopped(house):
    said = ['My Script\tStopping plugin "Widget 1.1" (pid 12)',
            'My Script\tStopped plugin "Widget 1.1"']
    out = house.restart(CLEAN + said)
    assert out["success"] is True and out["started"] is True, out
