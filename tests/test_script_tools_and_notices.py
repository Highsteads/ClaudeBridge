#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_script_tools_and_notices.py
# Description: write_script and create_script leave nothing behind when the
#              content cannot be written; backups follow the script's own
#              spelling; an archive never replaces an earlier one; log_message
#              refuses a level it would not honour; send_notification refuses
#              a priority outside its list; and both senders say they handed
#              the message over, not that it arrived.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import logging
import os
from types import SimpleNamespace

import pytest

import indigo  # the conftest stub
from mcp_server.tools.script_tools import script_tools_handler as st

LOG = logging.getLogger("test-script-tools-notices")


@pytest.fixture()
def scripts(tmp_path, monkeypatch):
    install = tmp_path / "Indigo 2025.2"
    install.mkdir()
    folder = tmp_path / "Python Scripts"
    folder.mkdir()
    monkeypatch.setattr(indigo.server, "getInstallFolderPath", lambda: str(install),
                        raising=False)
    return folder


def _handler():
    return st.ScriptToolsHandler(data_provider=None, logger=LOG)


def _leftovers(folder):
    return sorted(n for n in os.listdir(folder) if n.startswith(".cb_write_"))


# ── finding 84: bad content leaves nothing behind ───────────────────────────

@pytest.mark.parametrize("content", [42, None, ["print(1)"], "caf\udce9"])
def test_write_script_refuses_bad_content_before_any_backup(scripts, content):
    (scripts / "Hall.py").write_text("print('old')\n", encoding="utf-8")
    out = _handler().write_script("Hall", content)
    assert out["success"] is False and "not written" in out["error"]
    assert (scripts / "Hall.py").read_text(encoding="utf-8") == "print('old')\n"
    assert not (scripts / st.BACKUP_DIR_NAME).exists(), "no needless backup"
    assert _leftovers(scripts) == []


@pytest.mark.parametrize("content", [42, "caf\udce9"])
def test_create_script_refuses_bad_content_and_makes_no_file(scripts, content):
    out = _handler().create_script("Hall", content)
    assert out["success"] is False and "not created" in out["error"]
    assert not (scripts / "Hall.py").exists()


def test_a_write_that_fails_part_way_removes_its_temp_file(scripts, monkeypatch):
    (scripts / "Hall.py").write_text("print('old')\n", encoding="utf-8")

    def boom(src, dst):
        raise RuntimeError("replace failed")
    monkeypatch.setattr(st.os, "replace", boom)
    out = _handler().write_script("Hall", "print('new')\n")
    assert out["success"] is False
    assert _leftovers(scripts) == []
    assert (scripts / "Hall.py").read_text(encoding="utf-8") == "print('old')\n"


def test_a_create_that_fails_part_way_leaves_no_empty_script(scripts, monkeypatch):
    real_fchmod = os.fchmod

    def boom(fd, mode):
        real_fchmod(fd, mode)
        raise OSError("disk full")
    monkeypatch.setattr(st.os, "fchmod", boom)
    out = _handler().create_script("Hall", "print('new')\n")
    assert out["success"] is False
    assert not (scripts / "Hall.py").exists()


# ── finding 90: one script, one set of backups ──────────────────────────────

def test_backups_follow_the_name_on_disk_whatever_the_caller_types(scripts):
    (scripts / "Kitchen_Lights_Off.py").write_text("v = 1\n", encoding="utf-8")
    h = _handler()
    out = h.write_script("kitchen_lights_off", "v = 2\n")
    assert out["success"] is True and out["name"] == "Kitchen_Lights_Off.py"
    h.write_script("KITCHEN_LIGHTS_OFF.py", "v = 3\n")
    listed = h.list_script_backups("Kitchen_Lights_Off.py")
    assert listed["count"] == 2
    assert all(b["filename"].startswith("Kitchen_Lights_Off.") for b in listed["backups"])
    assert h.list_script_backups("kitchen_lights_off")["count"] == 2


# ── finding 160: an archive never replaces an earlier one ───────────────────

def test_archiving_the_same_name_many_times_keeps_every_copy(scripts):
    h = _handler()
    for i in range(4):
        (scripts / "Foo.py").write_text(f"v = {i}\n", encoding="utf-8")
        assert h.delete_script("Foo")["success"] is True
    archived = scripts / st.BACKUP_DIR_NAME / "_archived"
    texts = sorted(p.read_text(encoding="utf-8") for p in archived.iterdir())
    assert texts == [f"v = {i}\n" for i in range(4)]


# ── finding 87: log_message honours its level or refuses ────────────────────

@pytest.mark.parametrize("level", ["WARNNG", 30, True, "SHOUT"])
def test_log_message_refuses_a_level_it_would_not_honour(monkeypatch, level):
    lines = []
    monkeypatch.setattr(indigo.server, "log", lambda *a, **k: lines.append((a, k)),
                        raising=False)
    out = _handler().log_message("hello", level)
    assert out["success"] is False and "level must be one of" in out["error"]
    assert lines == []


@pytest.mark.parametrize("level, expected", [("warning", "WARNING"), (None, "INFO"),
                                             (" debug ", "DEBUG"),
                                             # audit C6: honoured before 3.12.4
                                             ("WARN", "WARNING"), ("warn", "WARNING"),
                                             ("CRITICAL", "CRITICAL"), ("critical", "CRITICAL"),
                                             ("", "INFO")])
def test_log_message_logs_at_a_known_level(monkeypatch, level, expected):
    lines = []
    monkeypatch.setattr(indigo.server, "log", lambda *a, **k: lines.append((a, k)),
                        raising=False)
    out = _handler().log_message("hello", level)
    assert out["success"] is True and out["level"] == expected
    assert len(lines) == 1


# ── findings 85 and 86: notifications ───────────────────────────────────────

class _Plugin:
    def __init__(self, enabled=True, running=True):
        self.enabled, self.running, self.actions = enabled, running, []

    def isEnabled(self):
        return self.enabled

    def isRunning(self):
        return self.running

    def executeAction(self, action, props=None, waitUntilDone=True):
        self.actions.append((action, props))


def _provider(monkeypatch, plugin, sent=None):
    from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
    monkeypatch.setattr(indigo.server, "getPlugin", lambda pid: plugin, raising=False)
    monkeypatch.setattr(indigo.server, "sendEmailTo",
                        lambda *a, **k: (sent if sent is not None else []).append((a, k)),
                        raising=False)
    return IndigoDataProvider(logger=LOG)


@pytest.mark.parametrize("priority", ["2", 2, "-3", "high", True])
def test_a_priority_outside_the_list_is_refused(monkeypatch, priority):
    plugin = _Plugin()
    out = _provider(monkeypatch, plugin).send_notification("t", "m", priority)
    assert out["success"] is False and "priority must be one of" in out["error"]
    assert plugin.actions == []


@pytest.mark.parametrize("priority, sent", [("1", "1"), (1, "1"), (-2, "-2"), (None, "0")])
def test_a_listed_priority_is_sent_as_text(monkeypatch, priority, sent):
    plugin = _Plugin()
    out = _provider(monkeypatch, plugin).send_notification("t", "m", priority)
    assert out["success"] is True
    assert plugin.actions[0][1]["msgPriority"] == sent


def test_a_notification_reply_says_handed_over_not_delivered(monkeypatch):
    out = _provider(monkeypatch, _Plugin()).send_notification("t", "m")
    assert out["status"] == "handed to Pushover"
    assert "cannot see whether" in out["message"]


@pytest.mark.parametrize("plugin", [None, _Plugin(enabled=False), _Plugin(running=False)])
def test_nothing_is_sent_through_a_plugin_that_cannot_take_it(monkeypatch, plugin):
    sent = []
    provider = _provider(monkeypatch, plugin, sent)
    out = provider.send_notification("t", "m")
    assert out["success"] is False and "Not sent" in out["error"]
    mail = provider.send_email("someone@example.com", "s", "b")
    assert mail["success"] is False and "Email+" in mail["error"]
    assert sent == []


def test_an_email_reply_says_handed_over_not_delivered(monkeypatch):
    sent = []
    out = _provider(monkeypatch, _Plugin(), sent).send_email("someone@example.com", "s", "b")
    assert out["success"] is True and out["status"] == "handed to Email+"
    assert "cannot see whether" in out["message"] and len(sent) == 1


def test_the_log_line_of_an_email_names_nobody(monkeypatch, caplog):
    """A key without admin can read the event log."""
    provider = _provider(monkeypatch, _Plugin())
    with caplog.at_level(logging.DEBUG):
        provider.send_email("someone@example.com", "Secret subject", "b")

        def _fails(*_a, **_k):
            raise RuntimeError("someone@example.com was refused")
        monkeypatch.setattr(indigo.server, "sendEmailTo", _fails, raising=False)
        out = provider.send_email("someone@example.com", "Secret subject", "b")
    assert out["success"] is False
    assert "An email was handed to Email+" in caplog.text
    assert "Error handing an email to Email+" in caplog.text
    assert "someone" not in caplog.text and "Secret" not in caplog.text


@pytest.mark.parametrize("named, configured, sent", [
    (None, "", None), ("", "", None), (None, "vibrate", "vibrate"), ("bike", "vibrate", "bike"),
    (" magic ", "", "magic")])
def test_a_sound_nobody_chose_is_left_to_the_pushover_plugin(monkeypatch, named, configured,
                                                             sent):
    from mcp_server import runtime_config
    from test_toolsets import call_tool
    monkeypatch.setitem(runtime_config._config, "notification_sound", configured)
    plugin = _Plugin()
    ctx = SimpleNamespace(logger=LOG, data_provider=_provider(monkeypatch, plugin))
    args = {} if named is None else {"sound": named}
    reply = call_tool(ctx, "send_notification", title="t", message="m", **args)
    props = plugin.actions[0][1]
    assert props.get("msgSound") == sent and ("msgSound" in props) is (sent is not None)
    assert reply["sound"] == (sent or "the Pushover plugin's default")


def test_a_plugin_object_without_isrunning_is_judged_on_enabled(monkeypatch):
    plugin = SimpleNamespace(isEnabled=lambda: True, actions=[],
                             executeAction=lambda a, props=None, waitUntilDone=True:
                             plugin.actions.append(a))
    out = _provider(monkeypatch, plugin).send_notification("t", "m")
    assert out["success"] is True and plugin.actions == ["send"]


def test_archives_made_in_the_same_microsecond_get_a_counter(scripts, monkeypatch):
    # Audit C14: with the clock frozen the timestamped name repeats, and only
    # the counter keeps the copies apart.
    from datetime import datetime as _real

    class _Frozen(_real):
        @classmethod
        def now(cls, tz=None):
            return _real(2026, 12, 7, 10, 0, 0, 123456)
    monkeypatch.setattr(st, "datetime", _Frozen)
    h = _handler()
    for i in range(4):
        (scripts / "Foo.py").write_text(f"v = {i}\n", encoding="utf-8")
        assert h.delete_script("Foo")["success"] is True
    archived = scripts / st.BACKUP_DIR_NAME / "_archived"
    names = sorted(p.name for p in archived.iterdir())
    assert names == ["Foo.20261207_100000_123456.py", "Foo.20261207_100000_123456_1.py",
                     "Foo.20261207_100000_123456_2.py", "Foo.py"]
    texts = sorted(p.read_text(encoding="utf-8") for p in archived.iterdir())
    assert texts == [f"v = {i}\n" for i in range(4)]
