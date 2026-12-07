#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_audit_d_mends.py
# Description: Audit D of 3.12.5, items D5 to D13 (D1 to D4 have their own
#              files: test_exec_capture_threads.py and test_regex_bound.py).
#              On/off waits half a second; a name written another way still
#              finds its one device; URL passwords holding "/" or "@" are
#              masked whole; home_status converts a power figure only when its
#              unit is stated; one hung plugin action blocks that plugin only
#              for a short wait and a bounded time; run_script keeps a change
#              made straight to the original sys.path list; a failed event-log
#              read is logged once; and the two surviving mutants (28, 48).
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import builtins
import logging
import sys
import threading
import time
from types import SimpleNamespace

import pytest

from mcp_server.common.device_props import mask_tree
from mcp_server.toolsets.devices import resolve_device_for_control

from test_device_action_deadline import rig  # noqa: F401  (fixture)
from test_exec_capture_and_ownership import _script_handler, _wait_finished
from test_onoff_replies import _dev, _provider
from test_status_honesty import _fake_indigo, _home, _inverter

# ── D5: on/off waits 0.5 s for a device that never reports back ─────────────

@pytest.mark.parametrize("on,command", [(True, "turn_off_device"), (False, "turn_on_device")])
def test_an_onoff_that_is_never_confirmed_waits_half_a_second(monkeypatch, on, command):
    # The upper bound is tight enough that a 1 s wait fails (audit E10,
    # mutant 50), with room for a busy machine.
    p, _ = _provider(monkeypatch, _dev(on=on), follows=False)
    p.CONFIRM_TIMEOUT_S = 5.0            # setpoints and locks; on/off must not use it
    started = time.monotonic()
    reply = getattr(p, command)(52731904)
    took = time.monotonic() - started
    assert reply["confirmed"] is False
    assert 0.4 <= took < 0.85


# ── D13, mutant 28: a plugin object with no isRunning lets the command go ───

def test_a_plugin_without_is_running_lets_the_command_go(monkeypatch):
    plugin = SimpleNamespace(isEnabled=lambda: True)          # no isRunning at all
    p, device_ns = _provider(monkeypatch, _dev(pluginId="com.example.lamps"), plugin=plugin)
    reply = p.turn_on_device(52731904)
    device_ns.turnOn.assert_called_once()
    assert reply["success"] is True


# ── D6: the same name written another way ───────────────────────────────────

def _cand(i, name, score=0.6, partial=True):
    return {"id": i, "name": name, "relevance_score": score, "partial_match": partial}


@pytest.mark.parametrize("asked", ["Janes Lamp", "jane’s lamp", "JANE'S   LAMP"])
def test_a_name_differing_only_in_case_apostrophe_or_spaces_finds_its_device(asked):
    devices = [_cand(48211037, "Jane's Lamp"), _cand(48211038, "Jane's Lamp Plug", 0.55)]
    device, refusal = resolve_device_for_control(asked, devices)
    assert refusal is None and device["id"] == 48211037


def test_two_devices_folding_to_the_same_name_are_refused():
    devices = [_cand(48211037, "Jane's Lamp"), _cand(48211039, "Janes' Lamp")]
    device, refusal = resolve_device_for_control("janes lamp", devices)
    assert device is None and "use the device id" in refusal["error"]


def test_a_looser_name_is_refused_naming_the_nearest_with_ids():
    devices = [_cand(48211037, "Jane's Lamp", 0.7)]
    device, refusal = resolve_device_for_control("Jane Lamp", devices)
    assert device is None and "ID 48211037" in refusal["error"]
    devices = [_cand(48211037, "Jane's Lamp", 0.3), _cand(48211040, "Hall Lamp", 0.2)]
    device, refusal = resolve_device_for_control("Bedroom Lamp", devices)
    assert device is None and "ID 48211037" in refusal["error"]
    assert refusal["candidates"][0]["id"] == 48211037


# ── D7: a URL password holding "/" or "@" ───────────────────────────────────

@pytest.mark.parametrize("url,masked", [
    ("rtsp://user:pa/ss@example.com/stream", "rtsp://********@example.com/stream"),
    ("rtsp://user:p@ss@example.com/stream", "rtsp://********@example.com/stream"),
    ("redis://:secret@192.0.2.7:6379", "redis://********@192.0.2.7:6379"),
])
def test_a_url_password_is_masked_whole(url, masked):
    assert mask_tree({"streamUrl": url})["streamUrl"] == masked


@pytest.mark.parametrize("url", [
    "https://maps.example.com/@54.88,-1.81,15z", "https://medium.com/@user:abc/post",
    "mailto:someone@example.com", "mqtt://broker.local:1883",
    "http://host:8080/path?email=a@example.com", "http://[::1]:8080/@x",
])
def test_urls_without_a_login_are_left_alone(url):
    assert mask_tree({"link": url})["link"] == url


# ── D8 and mutant 48: a power figure is converted only when its unit is known

def _energy_text(tmp_path, monkeypatch, devices=(), variables=()):
    fake = _fake_indigo(list(devices), list(variables))
    return _home(tmp_path, monkeypatch, fake, section="report",
                 report_sections=["energy"])["report"]


def test_a_power_variable_with_no_unit_is_shown_as_it_reads(tmp_path, monkeypatch):
    text = _energy_text(tmp_path, monkeypatch,
                        variables=[SimpleNamespace(id=5, name="solar_power", value="3.2")])
    assert "solar reads **3.2** (unit unknown)" in text
    assert "0.00 kW" not in text


def test_a_kw_variable_is_converted(tmp_path, monkeypatch):
    text = _energy_text(tmp_path, monkeypatch,
                        variables=[SimpleNamespace(id=5, name="solar_power_kw", value="3.2"),
                                   SimpleNamespace(id=6, name="grid_power_kW", value="-1.5")])
    assert "solar is generating **3.20 kW**" in text
    assert "exporting **1500 W to the grid**" in text


def test_a_watts_variable_is_read_as_watts(tmp_path, monkeypatch):
    text = _energy_text(tmp_path, monkeypatch,
                        variables=[SimpleNamespace(id=6, name="grid_watts", value="900")])
    assert "drawing **900 W from the grid**" in text


def test_a_device_state_with_no_unit_in_its_name_is_not_converted(tmp_path, monkeypatch):
    text = _energy_text(tmp_path, monkeypatch, devices=[_inverter({"pvPower": 3.2})])
    assert "solar reads **3.2** (unit unknown)" in text


# ── D9: a hung action holds back its plugin only briefly and for a bounded time

def test_a_later_action_is_refused_after_a_short_wait_then_sent_once_expired(rig):  # noqa: F811
    release = threading.Event()
    plugin = rig.install(lambda: release.wait(5) and "late")
    rig.handler.STUCK_GRACE_SECONDS = 0.3
    try:
        first = rig.handler.execute_device_action("open_valve", plugin_id="com.acme.valves")
        assert first["timed_out"] is True
        started = time.monotonic()
        again = rig.handler.execute_device_action("open_valve", plugin_id="com.acme.valves")
        waited = time.monotonic() - started
        assert again["success"] is False and "still busy with an earlier action" in again["error"]
        assert 0.25 <= waited < 2.0
        assert len(plugin.calls) == 1
        rig.handler.STUCK_EXPIRY_SECONDS = 0.0          # the block has run its course
        rig.handler.execute_device_action("open_valve", plugin_id="com.acme.valves")
        assert len(plugin.calls) == 2, "an expired block must not hold the plugin for ever"
        assert any("no longer holding back" in m for m in rig.rec.lines)
    finally:
        release.set()


def test_an_action_finishing_during_the_wait_is_not_refused(rig):  # noqa: F811
    release = threading.Event()
    rig.install(lambda: release.wait(5) and "late")
    rig.handler.STUCK_GRACE_SECONDS = 3.0
    first = rig.handler.execute_device_action("open_valve", plugin_id="com.acme.valves")
    assert first["timed_out"] is True
    threading.Timer(0.2, release.set).start()
    rig.install(lambda: "quick")
    after = rig.handler.execute_device_action("open_valve", plugin_id="com.acme.valves")
    assert after["success"] is True


# ── D10: a change made straight to the original sys.path list is kept ───────

def test_run_script_keeps_an_entry_added_to_the_original_path_list(tmp_path, monkeypatch):
    gate = threading.Event()
    monkeypatch.setattr(builtins, "_cb_gate", gate, raising=False)
    mine = str(tmp_path / "script-lib")
    theirs = str(tmp_path / "held-reference-lib")
    body = ("import builtins, sys\n"
            f"sys.path.insert(0, {mine!r})\n"
            "builtins._cb_gate.wait(5)\n")
    handler = _script_handler(tmp_path, monkeypatch, body)
    original = sys.path                  # a reference kept from before the run
    try:
        first = handler.run_script("Job.py", wait_seconds=0.1)
        assert first["status"] == "running"
        original.append(theirs)          # straight to the original object, meanwhile
        gate.set()
        _wait_finished()
        assert sys.path is original
        assert theirs in sys.path and mine not in sys.path
    finally:
        gate.set()
        _wait_finished()
        while theirs in sys.path:
            sys.path.remove(theirs)


# ── D11: a failed event-log read is logged once, by the caller ──────────────

def test_a_failed_event_log_read_logs_no_error_in_the_provider(monkeypatch, caplog):
    from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
    server = SimpleNamespace(getEventLogList=lambda **k: (_ for _ in ()).throw(
        RuntimeError("log unreadable")))
    monkeypatch.setattr(sys.modules["indigo"], "server", server, raising=False)
    p = object.__new__(IndigoDataProvider)
    p.logger = logging.getLogger("test-d11")
    with caplog.at_level(logging.DEBUG, logger="test-d11"):
        with pytest.raises(RuntimeError):
            p.get_event_log_list(line_count=5)
    assert not [r for r in caplog.records if r.levelno >= logging.ERROR]
