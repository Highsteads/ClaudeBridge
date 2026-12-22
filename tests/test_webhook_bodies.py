#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_bodies.py
# Description: What leaves the house in a webhook message: nothing under a
#              secret name, anywhere in the body, and every ordinary reading as
#              it is. Read off the encoded body, from a change in the house to
#              the bytes that are posted.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json

import pytest

from masking_table import SETTING, names
from mcp_server.webhooks import blanking
from webhook_rig import Rig

_ID = 503918274                            # made up
# Long enough that no random part of a body (its id, its time, the keyed stand-in
# for a hidden value) holds the same digits by chance: with four, one run of
# this file in twelve failed.
PIN, NEW_PIN = "48210573", "73064918"


class _IndigoDict:
    """As indigo.Dict: keys() and item access, and not a dict."""

    def __init__(self, **items):
        self._items = items

    def keys(self):
        return list(self._items)

    def __getitem__(self, key):
        return self._items[key]

    def __len__(self):
        return len(self._items)


class _IndigoList:
    def __init__(self, *items):
        self._items = items

    def __iter__(self):
        return iter(self._items)

    def __len__(self):
        return len(self._items)


@pytest.fixture
def rig(monkeypatch):
    return Rig(monkeypatch)


def _device(states, **fields):
    return {"id": _ID, "name": "Side Door", "deviceTypeId": "lock", "states": states, **fields}


def _bodies(rig, kind, *steps):
    """The posted bodies as text, for each change from one step to the next."""
    evaluate = getattr(rig.manager, f"evaluate_{kind}_change")
    for old, new in zip(steps, steps[1:]):
        for sub, event in evaluate(old, new):
            rig.dispatcher.dispatch(sub, event)
        rig.run(0)
    return [body.decode() for *_, body in rig.sent]


@pytest.mark.parametrize("state", ["pincode", "userPin", "userPinCode", "doorPassword", "apiKey",
                                   "accessToken", "passkey"])
def test_a_secret_state_is_nowhere_in_the_body(rig, state):
    rig.webhook(conditions={"any_change": True})
    body, = _bodies(rig, "device", _device({state: PIN + "x"}), _device({state: NEW_PIN + "x"}))
    assert PIN not in body and NEW_PIN not in body
    sent = json.loads(body)
    assert sent["state"]["new"] == {f"states.{state}": "[redacted]"}
    assert sent["state"]["changed"] == [f"states.{state}"]          # that it changed is said
    assert sent["human"]["summary"] == f"Side Door: states.{state}=[redacted]"


@pytest.mark.parametrize("state,value", [
    ("signalStrength", -90), ("zoneBypass", "on"), ("sleeping", "yes"), ("keypadStatus", "ready"),
    ("pingTime", 12), ("bypassed", "2"), ("assignedRoom", "hall"), ("happyHourTokens", 4),
    ("tokenValid", True)])
def test_an_ordinary_reading_is_sent_as_it_is(rig, state, value):
    rig.webhook(conditions={"any_change": True})
    body, = _bodies(rig, "device", _device({state: None}), _device({state: value}))
    sent = json.loads(body)
    assert sent["state"]["new"] == {f"states.{state}": value}
    assert sent["human"]["summary"] == f"Side Door: states.{state}={value}"
    assert sent["dedupe_key"] == f"indigo:device:{_ID}:states.{state}:{value}"


def test_what_a_secret_is_compared_with_is_not_sent(rig):
    rig.webhook(conditions={"pincode": NEW_PIN, "battery": {"lt": 20}})
    rig.webhook(conditions={"pincode": {"eq": NEW_PIN}})
    rig.webhook(conditions={"states": {"pincode": {"eq": NEW_PIN}}, "any_change": True})
    old, new = _device({"pincode": PIN, "battery": 5}), _device({"pincode": NEW_PIN, "battery": 5})
    bodies = _bodies(rig, "device", old, new)
    assert len(bodies) == 3 and not any(NEW_PIN in b for b in bodies)
    conditions = [json.loads(b)["trigger"]["conditions"] for b in bodies]
    assert conditions[0] == {"pincode": "[redacted]", "battery": {"lt": 20}}
    assert conditions[1] == {"pincode": {"eq": "[redacted]"}}
    assert [s.conditions for s in rig.manager.list_all()][0]["pincode"] == NEW_PIN   # still matches


def test_a_dwell_message_hides_it_too(rig):
    rig.webhook(conditions={"onState": True}, duration_seconds=60)
    old = _device({"pincode": PIN}, onState=False)
    new = _device({"pincode": NEW_PIN}, onState=True)
    rig.manager.set_entity_reader(lambda kind, eid: new)
    rig.manager.evaluate_device_change(old, new)
    timer = next(iter(rig.manager._dwell._timers.values()))
    timer.cancel()
    timer.function()
    rig.run(0)
    body = rig.sent[0][-1].decode()
    assert NEW_PIN not in body and json.loads(body)["state"]["dwell_seconds"] == 60


# ── variables: the variable's own name decides ───────────────────────────────

def _variable(value, name="alarm_pin"):
    return {"id": _ID, "name": name, "value": value}


def test_a_secret_variable_is_nowhere_in_the_body(rig):
    rig.webhook(entity_type="variable", conditions={"any_change": True})
    rig.webhook(entity_type="variable", conditions={"value": {"eq": NEW_PIN}})
    rig.webhook(entity_type="variable", conditions={"value": NEW_PIN})
    bodies = _bodies(rig, "variable", _variable(PIN), _variable(NEW_PIN))
    assert len(bodies) == 3
    for body in bodies:
        assert PIN not in body and NEW_PIN not in body
        assert json.loads(body)["human"]["summary"] == "alarm_pin: [redacted] -> [redacted]"
    assert json.loads(bodies[1])["trigger"]["conditions"] == {"value": {"eq": "[redacted]"}}


def test_an_ordinary_variable_is_sent_as_it_is(rig):
    rig.webhook(entity_type="variable", conditions={"value": {"eq": "wet"}})
    body, = _bodies(rig, "variable", _variable("dry", "Shopping_Pinned"), _variable("wet", "Shopping_Pinned"))
    sent = json.loads(body)
    assert sent["state"] == {"changed": ["value"], "old": {"value": "dry"}, "new": {"value": "wet"}}
    assert sent["dedupe_key"] == f"indigo:variable:{_ID}:value:wet"
    assert sent["trigger"]["conditions"] == {"value": {"eq": "wet"}}


# ── the dedupe key ───────────────────────────────────────────────────────────

@pytest.mark.parametrize("kind,step", [("device", lambda v: _device({"pincode": v})),
                                       ("variable", _variable)])
def test_two_secret_values_have_two_dedupe_keys(rig, kind, step):
    rig.webhook(entity_type=kind, conditions={"any_change": True})
    keys = [json.loads(b)["dedupe_key"] for b in
            _bodies(rig, kind, step(PIN), step(NEW_PIN), step(PIN), step(NEW_PIN))]
    assert keys[0] == keys[2] != keys[1]


def test_a_receiver_cannot_work_a_code_out_from_its_dedupe_key(rig):
    """It holds the signing key, so that key must not be the one used."""
    import hashlib
    import hmac
    sub = rig.webhook(conditions={"any_change": True})
    body, = _bodies(rig, "device", _device({"pincode": PIN}), _device({"pincode": NEW_PIN}))
    mark = json.loads(body)["dedupe_key"].rsplit("hidden-", 1)[1]
    parts = "\x00".join(["device", str(_ID), "states.pincode", NEW_PIN]).encode()
    for guess in (hashlib.sha256(parts), hmac.new(sub.signing_key.encode(), parts, "sha256"),
                  hashlib.sha256(NEW_PIN.encode()),
                  hmac.new(sub.signing_key.encode(), NEW_PIN.encode(), "sha256")):
        assert not guess.hexdigest().startswith(mark)


def test_the_first_change_named_is_always_the_same(rig):
    states = {f"s{i}": 0 for i in range(40)}
    changed = rig.manager._changed_keys(_device(states), _device({k: 1 for k in states}))
    assert changed == [f"states.s{i}" for i in range(40)]


# ── Indigo's own containers ──────────────────────────────────────────────────

def test_a_plugins_settings_block_is_never_sent(rig):
    """A webhook stored before such a condition was refused."""
    rig.webhook(conditions={"pluginProps": {"ne": ""}, "any_change": True})
    old = _device({}, pluginProps=_IndigoDict(login="a", host="h1"), onState=False)
    new = _device({}, pluginProps=_IndigoDict(login="hunter3", host="h2"), onState=True)
    body, = _bodies(rig, "device", old, new)
    assert "hunter3" not in body and "h2" not in body


def test_indigos_containers_are_looked_into():
    value = _IndigoDict(door=_IndigoDict(pincode=PIN, open=True), rows=_IndigoList(
        _IndigoDict(password="p4ss"), 3))
    assert blanking.blank(value) == {"door": {"pincode": "[redacted]", "open": True},
                                     "rows": [{"password": "[redacted]"}, 3]}


# ── what may be shown to somebody at home and still not leave the house ──────

@pytest.mark.parametrize("name,value,hidden_as_a_setting", names(SETTING))
def test_every_name_the_shared_rule_hides_is_hidden_here(name, value, hidden_as_a_setting):
    if hidden_as_a_setting:
        # How many there are, and the level of a board's pin, are not the secret.
        shown = name in ("userPinCount", "keyCount", "pinState")
        assert blanking.is_hidden(f"states.{name}", value) is not shown
        assert blanking.is_hidden(name, value) is not shown


@pytest.mark.parametrize("name, value, hidden", [
    ("lastKeyPressed", 3, False), ("lastKeyPressed", "3", False), ("keyPressed", "KEY_VOLUMEUP", False),
    ("key", "Volume Up", False), ("key", "F10", False), ("keyFobBattery", 87.5, False),
    ("keyLock", "off", False), ("last_key_pressed", "11", False), ("pinStatus", "ok", False),
    ("pin1State", 1, False), ("pinNumber", 17, False), ("lastKeyTime", "2026-12-22 08:31:05", False),
    ("lastKeyTime", "2026-12-22T08:31:05", False), ("userCodeCount", 4, False), ("passCount", 12, False),
    ("signature", "none", False),
    ("key", "zq7MadeUp19x", True), ("octopus_key", "zq7-Made-Up-19", True), ("lastPin", "4821", True),
    ("pin", 4821, True), ("pinNumber", "48 21", True), ("house_key", "123-45-678", True),
    ("signature", "zq7MadeUp19x==", True), ("keys", ["zq7MadeUp19x"], True),
    # Certain whatever they hold.
    ("userPin", "3", True), ("wifiKey", "abc", True), ("doorCode", "12", True), ("pass", "open", True),
    ("otp", 7, True), ("basicAuth", "on", True), ("lastUserCode", 2, True)])
def test_a_key_or_a_pin_is_hidden_when_it_could_be_a_secret(rig, name, value, hidden):
    """The key last pressed on a remote is what such a webhook is for."""
    assert blanking.is_hidden(f"states.{name}", value) is hidden
    rig.webhook(conditions={"any_change": True})
    body, = _bodies(rig, "device", _device({name: None}), _device({name: value}))
    assert json.loads(body)["state"]["new"] == {f"states.{name}": "[redacted]" if hidden else value}


# ── a login inside an ordinary value ─────────────────────────────────────────

@pytest.mark.parametrize("text, secret", [
    ("rtsp://me:hunter2@192.0.2.9/1", "hunter2"),
    ("https://example.com/a?token=hunter2", "hunter2"),
    ("Authorization: Bearer hunter2hunter2", "hunter2hunter2")])
@pytest.mark.parametrize("kind", ["device", "variable"])
def test_a_login_inside_a_value_is_not_sent(rig, kind, text, secret):
    rig.webhook(entity_type=kind, conditions={"any_change": True})
    rig.webhook(entity_type=kind, conditions={"value" if kind == "variable" else "stream": {"eq": text}})
    make = (lambda v: _variable(v, "camera_feed")) if kind == "variable" else \
        (lambda v: _device({"stream": v}))
    bodies = _bodies(rig, kind, make("none"), make(text))
    assert len(bodies) == 2 and not any(secret in b for b in bodies)
    assert not any(secret in b for b in _bodies(rig, kind, make(text), make("none")))
    assert "hidden-" in json.loads(bodies[0])["dedupe_key"]


def test_two_logins_in_one_place_have_two_dedupe_keys(rig):
    rig.webhook(conditions={"any_change": True})
    first, second = (_device({"stream": f"rtsp://me:{p}@192.0.2.9/1"}) for p in ("one1", "two2"))
    keys = [json.loads(b)["dedupe_key"] for b in _bodies(rig, "device", first, second, first)]
    assert len(set(keys)) == 2


@pytest.mark.parametrize("name", [
    "userCode", "lockCode", "doorCode", "alarmCode", "keypadCode", "accessCode", "bypass_code",
    "entryCode", "armCode", "disarm_code", "usercode", "UserCodes", "lastUserCode", "lock 3 code",
    "code_user_3", "code user", "authorization", "authorizationHeader", "proxy_authorisation",
    "oauth", "oauth2", "OAuth", "oauthState"])
@pytest.mark.parametrize("value", [NEW_PIN, int(NEW_PIN)])
def test_a_lock_code_or_a_login_is_not_sent(rig, name, value):
    rig.webhook(conditions={"any_change": True})
    body, = _bodies(rig, "device", _device({name: PIN}), _device({name: value}))
    assert PIN not in body and NEW_PIN not in body


@pytest.mark.parametrize("name,value,hidden", names(SETTING, only=False))
def test_the_ordinary_names_of_the_shared_list_are_sent(name, value, hidden):
    if name not in ("userCode", "lockCode", "keypadCode", "usercode"):
        assert not blanking.is_hidden(f"states.{name}", value)


@pytest.mark.parametrize("name", ["errorCode", "weatherCode", "eventCode", "code", "modelCode",
                                  "zoneBypass", "signalStrength", "doorStatus", "userName",
                                  "alarmState", "authorised", "decoder", "encodedAt", "noauthority"])
def test_an_ordinary_code_is_still_sent(name):
    assert not blanking.is_hidden(name, "17")


def test_clearing_a_secret_variable_does_not_send_what_it_was(rig):
    rig.webhook(entity_type="variable", conditions={"any_change": True})
    body, = _bodies(rig, "variable", _variable(PIN), _variable(""))
    sent = json.loads(body)
    assert PIN not in body and sent["state"]["old"] == {"value": "[redacted]"}
    assert sent["state"]["new"] == {"value": ""}


def test_clearing_a_secret_state_does_not_send_what_it_was(rig):
    rig.webhook(conditions={"any_change": True})
    body, = _bodies(rig, "device", _device({"pincode": PIN}), _device({"pincode": ""}))
    assert PIN not in body and json.loads(body)["state"]["old"] == {"states.pincode": "[redacted]"}
