#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_masking_lookalikes.py
# Description: Credential masking reaches settings held in containers that
#              behave like dicts and lists without being them (indigo.Dict
#              and indigo.List), URL passwords, bytes, and cookie / otp names.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0
#
# Audit C of 3.12.4, items C2 and C8. conftest makes indigo.Dict a plain dict,
# which is why the earlier tests could not see the gap: these classes are
# deliberately not dict or list subclasses.

from mcp_server.common import device_props, plugin_prefs
from mcp_server.common.device_props import MASK, device_dict, redact_entity_data
from mcp_server.security.secret_redactor import SecretRedactor


class LikeDict:
    """Behaves as indigo.Dict does: keys(), item access, iteration over keys."""

    def __init__(self, data):
        self._d = dict(data)

    def keys(self):
        return list(self._d.keys())

    def __getitem__(self, key):
        return self._d[key]

    def __iter__(self):
        return iter(self._d)

    def __len__(self):
        return len(self._d)

    def items(self):
        return list(self._d.items())


class LikeList:
    """Behaves as indigo.List does: iteration, len, index."""

    def __init__(self, items):
        self._l = list(items)

    def __iter__(self):
        return iter(self._l)

    def __len__(self):
        return len(self._l)

    def __getitem__(self, i):
        return self._l[i]


assert not isinstance(LikeDict({}), dict) and not isinstance(LikeList([]), list)


class FakeDevice(LikeDict):
    def __init__(self, props):
        self.pluginId = "com.example.cameras"
        self.globalProps = LikeDict({self.pluginId: props})
        self.pluginProps = props
        self.ownerProps = props
        self.address = ""
        super().__init__({"id": 902113457, "name": "Drive Camera",
                          "pluginId": self.pluginId, "pluginProps": props,
                          "ownerProps": props, "sharedProps": LikeDict({}),
                          "globalProps": self.globalProps,
                          "states": LikeDict({"onOffState": True})})


def _secret_props():
    return LikeDict({
        "accounts": LikeList([LikeDict({"user": "admin", "password": "hunter-two-9"})]),
        "cfg": LikeDict({"apiKey": "k-123456789"}),
        "streamUrl": "rtsp://admin:camera-pass-7@192.168.1.40:554/stream1",
        "sessionCookie": "abc123cookievalue",
        "otp": "424242",
        "blob": b'{"password": "bytes-secret-5"}',
        "ip_address": "192.168.1.40",
    })


def _flat(value):
    """Every leaf, as text, whatever the containers are (repr of LikeDict
    would hide its contents and let a test pass over a secret)."""
    if hasattr(value, "keys") and not isinstance(value, (str, bytes)):
        return " ".join(f"{k}={_flat(value[k])}" for k in value.keys())
    if hasattr(value, "__iter__") and not isinstance(value, (str, bytes)):
        return " ".join(_flat(v) for v in value)
    return repr(value)


def test_device_dict_masks_nested_lookalike_containers():
    out = device_dict(FakeDevice(_secret_props()))
    text = _flat(out)
    for secret in ("hunter-two-9", "k-123456789", "camera-pass-7", "abc123cookievalue",
                   "424242", "bytes-secret-5"):
        assert secret not in text, secret
    props = out["pluginProps"]
    assert props["accounts"][0]["user"] == "admin"
    assert props["streamUrl"] == f"rtsp://{MASK}@192.168.1.40:554/stream1"
    assert props["ip_address"] == "192.168.1.40"


def test_every_props_block_of_a_variable_is_masked():
    data = {"id": 77001234, "name": "camera_cfg",
            "pluginProps": LikeDict({"password": "var-secret-1"}),
            "sharedProps": LikeDict({"nested": LikeDict({"token": "var-secret-2"})}),
            "globalProps": LikeDict({"com.example": LikeDict({"pin": "var-secret-3"})})}
    text = _flat(redact_entity_data(data))
    for secret in ("var-secret-1", "var-secret-2", "var-secret-3"):
        assert secret not in text, secret


def test_plugin_prefs_mask_walks_lookalikes_too():
    prefs, hidden = plugin_prefs.mask(LikeDict({"servers": LikeList(
        [LikeDict({"host": "192.168.1.9", "password": "pref-secret"})])}), frozenset())
    assert "pref-secret" not in _flat(prefs)
    assert hidden == ["servers[0].password"]


def test_reply_redactor_walks_lookalikes():
    out = SecretRedactor.redact_obj(LikeDict({"a": LikeList(["x long-secret-value y"])}),
                                    {"long-secret-value": "MY_KEY"})
    assert "long-secret-value" not in _flat(out)


def test_ordinary_values_and_a_url_without_a_password_are_kept():
    props = {"url": "https://example.com/path", "mailto": "user@example.com",
             "pingInterval": 30, "copilot": "on"}
    assert device_props.mask_tree(props) == props


def test_empty_lookalike_is_not_worth_masking():
    assert device_props.mask_tree({"password": LikeDict({})}) == {"password": {}}
