#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_orphan_prefs_retired.py
# Description: Deep review finding 81. The start-up purge removes only
#              settings on the list of retired Configure fields. A setting the
#              running bundle does not know (a newer release's field, after a
#              downgrade) is kept, so going back a release and forward again no
#              longer loses the confirm-step device list. The log names the
#              keys removed, never their values.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import logging
import os

from conftest import SERVER_PLUGIN, load_plugin_module
from mcp_server import orphan_prefs

CONFIG_XML = os.path.join(SERVER_PLUGIN, "PluginConfig.xml")


def test_a_newer_releases_setting_survives_a_downgrade():
    prefs = {"confirm_devices": "52731904", "confirm_step_enabled": True,
             "some_future_field": "x", "anthropic_api_key": "sk-test-not-real"}
    older = os.path.join(os.path.dirname(CONFIG_XML), "PluginConfig.xml")
    removed = orphan_prefs.purge_orphan_prefs(prefs, older)
    assert removed == ["anthropic_api_key"]
    assert prefs["some_future_field"] == "x"


def test_a_dialog_without_the_confirm_fields_keeps_their_values(tmp_path):
    old_dialog = tmp_path / "PluginConfig.xml"
    old_dialog.write_text('<PluginConfig><Field id="log_level" type="menu"/></PluginConfig>')
    prefs = {"log_level": "20", "confirm_devices": "52731904", "confirm_step_enabled": True,
             "influx_password": "test-not-real"}
    removed = orphan_prefs.purge_orphan_prefs(prefs, str(old_dialog))
    assert removed == ["influx_password"]
    assert prefs == {"log_level": "20", "confirm_devices": "52731904",
                     "confirm_step_enabled": True}


def test_no_current_field_is_on_the_retired_list():
    current = orphan_prefs.config_field_ids(CONFIG_XML)
    assert current and not (current & orphan_prefs.RETIRED_KEYS)


def test_the_start_up_log_names_the_keys_and_no_value(caplog):
    mod = load_plugin_module()
    plugin = object.__new__(mod.Plugin)
    plugin.logger = logging.getLogger("test-orphan-names")
    plugin.pluginPrefs = {"influx_password": "value-that-must-not-show", "log_level": "20"}
    cwd = os.getcwd()
    os.chdir(SERVER_PLUGIN)
    try:
        with caplog.at_level(logging.INFO, logger="test-orphan-names"):
            plugin._purge_orphan_prefs()
    finally:
        os.chdir(cwd)
    text = " ".join(r.getMessage() for r in caplog.records)
    assert "influx_password" in text and "value-that-must-not-show" not in text
