#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_credential_masking.py
# Description: Credentials are hidden by name through nested settings (dicts,
#              lists of dicts, JSON text), in device props and states, and in
#              variable and action group props; ordinary props that only look
#              like a credential word are left alone; and the value redactor
#              finds secrets nested under a name that is not itself one. A
#              count of tokens (a number under a 'token' name) is shown.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json
from types import SimpleNamespace

import pytest

from mcp_server.adapters import indigo_data_provider as idp
from mcp_server.common import device_props, plugin_prefs
from mcp_server.common.device_props import MASK
from mcp_server.security.secret_redactor import credential_values_from_source


@pytest.mark.parametrize("name", [
    "expectedPasskey", "cameraLogins", "pw", "basicAuth", "pincode", "pinCode", "userPin",
    "networkKey", "DAHUA_PASS", "WIFI_PSK", "serverPassword", "accessToken", "alarmPIN",
])
def test_credential_names_are_secret(name):
    assert device_props.is_secret_name(name) is True
    assert plugin_prefs.is_secret_name(name) is True


@pytest.mark.parametrize("name", [
    "pingInterval", "signalThreshold", "assignedRoom", "gpioPin", "ledPin", "relayPin",
    "authMode", "compass", "bypassCache", "keyboard", "designation", "spinUp",
])
def test_ordinary_names_are_not(name):
    assert device_props.is_secret_name(name) is False


def test_device_props_keep_ordinary_numbers_and_hide_credentials_of_any_type():
    props = {"pingInterval": 30, "gpioPin": 4, "signalThreshold": -70, "assignedRoom": "Hall",
             "networkKey": [1, 2, 3], "account": {"user": "admin", "password": "s3cret-pw"},
             "credentials": {"a": 1}, "userPin": 1234}
    out = device_props.redact_props(props)
    assert out["pingInterval"] == 30 and out["gpioPin"] == 4
    assert out["signalThreshold"] == -70 and out["assignedRoom"] == "Hall"
    assert out["networkKey"] == MASK and out["credentials"] == MASK and out["userPin"] == MASK
    assert out["account"] == {"user": "admin", "password": MASK}


def test_settings_hide_passwords_in_lists_of_dicts_and_in_json_text():
    prefs = {"accounts": [{"user": "a", "password": "first-pw"},
                          {"user": "b", "password": "second-pw"}],
             "cameras": json.dumps({"192.168.1.20": {"user": "u", "password": "cam-pw-1"}}),
             "plainJson": json.dumps({"port": 80}),
             "cameraLogins": json.dumps({"192.168.1.21": {"user": "u", "password": "x"}}),
             "holdSeconds": "20"}
    out, hidden = plugin_prefs.mask(prefs, frozenset())
    assert [a["password"] for a in out["accounts"]] == [MASK, MASK]
    assert [a["user"] for a in out["accounts"]] == ["a", "b"]
    assert json.loads(out["cameras"]) == {"192.168.1.20": {"user": "u", "password": MASK}}
    assert out["plainJson"] == prefs["plainJson"]        # untouched text stays as it was
    assert out["cameraLogins"] == MASK and out["holdSeconds"] == "20"
    assert "accounts[0].password" in hidden and "cameras.192.168.1.20.password" in hidden
    text = json.dumps(out)
    for secret in ("first-pw", "second-pw", "cam-pw-1"):
        assert secret not in text


def test_states_with_a_credential_name_are_masked_and_others_kept():
    data = {"states": {"pincode": "123-45-678", "passkey": "ABCDEF123", "onOffState": True,
                       "keyCount": 3, "pinState": "high"},
            "pluginProps": {}}
    out = device_props.redact_device_data(data, "")["states"]
    assert out["pincode"] == MASK and out["passkey"] == MASK
    assert out["onOffState"] is True and out["keyCount"] == 3 and out["pinState"] == "high"


def test_a_count_of_tokens_is_shown_and_a_token_is_still_masked():
    # SigenEnergyManager's Battery Manager: a state and a setting that count
    # Octopus Happy Hour tokens read "********" until 3.12.12.
    data = {"states": {"happyHourTokens": 4, "happyHourTokens.ui": "4", "maxTokens": 2048.0,
                       "accessToken": "eyJhbGciOiJIUzI1NiJ9.abc", "refreshToken": "123456789",
                       "pinToken": 1234, "tokenSecret": 99, "bearerToken": 7},
            "pluginProps": {}}
    out = device_props.redact_device_data(data, "")["states"]
    assert out["happyHourTokens"] == 4 and out["happyHourTokens.ui"] == "4"
    assert out["maxTokens"] == 2048.0
    for name in ("accessToken", "refreshToken", "pinToken", "tokenSecret", "bearerToken"):
        assert out[name] == MASK, name

    prefs = {"happyHourTokensRequired": "2", "apiToken": "sk-live-abcdef123456",
             "pushoverToken": "12345", "tokenCount": 3, "deviceToken": True}
    shown, hidden = plugin_prefs.mask(prefs, frozenset({"tokenCount"}))
    assert shown["happyHourTokensRequired"] == "2"
    assert shown["apiToken"] == MASK and shown["pushoverToken"] == MASK
    assert shown["tokenCount"] == MASK            # a field marked secure stays hidden
    assert shown["deviceToken"] is True           # an on/off flag was never masked
    assert "happyHourTokensRequired" not in hidden and "apiToken" in hidden


@pytest.fixture()
def fake_house(monkeypatch):
    var = {"id": 100000601, "name": "door_code", "value": "on",
           "sharedProps": {"alarmPassword": "var-secret-1", "note": "kept"},
           "globalProps": {"com.example.x": {"apiKey": "var-secret-2", "port": 80}},
           "pluginProps": {}}
    group = {"id": 100000602, "name": "Speak",
             "sharedProps": {"token": "group-secret", "speakDelayTime": "5"},
             "globalProps": {"com.indigodomo.indigoserver": {"token": "group-secret",
                                                             "speakDelayTime": "5"}},
             "pluginProps": {}}
    fake = SimpleNamespace(variables={var["id"]: var}, actionGroups={group["id"]: group})
    monkeypatch.setattr(idp, "indigo", fake, raising=False)
    return var, group


def test_variable_and_action_group_replies_mask_their_props(fake_house):
    provider = idp.IndigoDataProvider.__new__(idp.IndigoDataProvider)
    provider.logger = SimpleNamespace(error=lambda *_: None, debug=lambda *_: None)
    replies = [provider.get_variable(100000601), provider.get_all_variables_unfiltered()[0],
               provider.get_action(100000602), provider.get_all_actions()[0]]
    text = json.dumps(replies)
    for secret in ("var-secret-1", "var-secret-2", "group-secret"):
        assert secret not in text
    assert replies[0]["sharedProps"]["note"] == "kept"
    assert replies[2]["sharedProps"]["speakDelayTime"] == "5"


def test_the_value_redactor_finds_secrets_nested_under_any_name():
    source = (
        'CAMERA_LOGINS = {"192.168.1.20": {"user": "admin", "password": "camera-pw-1"}}\n'
        'try:\n'
        '    ROUTER_PASSWORD = "router-pw-22"\n'
        'except Exception:\n'
        '    pass\n'
        'if True:\n'
        '    MQTT_TOKEN = "mqtt-token-33"\n'
        'API_KEY, OTHER_KEY = "first-key-44", "second-key-55"\n'
        'HOSTS = {"main": "192.168.1.30"}\n'
    )
    found = credential_values_from_source(source)
    for secret in ("camera-pw-1", "router-pw-22", "mqtt-token-33", "first-key-44",
                   "second-key-55"):
        assert secret in found, secret
    assert "admin" not in found and "192.168.1.30" not in found
