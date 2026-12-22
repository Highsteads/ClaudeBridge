#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_device_colour.py
# Description: set_color sends setColorLevels the argument names and ranges the
#              official docs give: redLevel/greenLevel/blueLevel/whiteLevel
#              0-100 and whiteTemperature 1200-15000 Kelvin. It used to send
#              rLevel/gLevel/bLevel at 0-255.
# Author:      CliveS & Claude Opus 5.5
# Date:        24-09-2026
# Version:     1.0

import logging

import pytest

from conftest import FakeDevice


class _Dimmer:
    def __init__(self):
        self.calls = []

    def setColorLevels(self, dev_id, **kwargs):
        self.calls.append((dev_id, kwargs))


@pytest.fixture()
def rig(monkeypatch):
    import indigo
    from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
    dimmer = _Dimmer()
    monkeypatch.setattr(indigo, "devices", {7: FakeDevice(id=7, name="Lamp")})
    monkeypatch.setattr(indigo, "dimmer", dimmer, raising=False)
    return IndigoDataProvider(), dimmer


def test_rgb_is_scaled_to_indigos_0_to_100_levels(rig):
    provider, dimmer = rig
    out = provider.set_color(7, 255, 128, 0)
    assert out["success"] is True
    assert dimmer.calls == [(7, {"redLevel": 100.0, "greenLevel": 50.2, "blueLevel": 0.0})]


def test_white_and_temperature_use_the_documented_names(rig):
    provider, dimmer = rig
    provider.set_color(7, 0, 0, 0, white=40, white_temperature=2700)
    assert dimmer.calls[0][1] == {"redLevel": 0.0, "greenLevel": 0.0, "blueLevel": 0.0,
                                  "whiteLevel": 40.0, "whiteTemperature": 2700}


@pytest.mark.parametrize("kwargs,needle", [
    ({"red": 300, "green": 0, "blue": 0}, "red must be 0-255"),
    ({"red": 0, "green": 0, "blue": 0, "white": 180}, "white must be 0-100"),
    ({"red": 0, "green": 0, "blue": 0, "white_temperature": 900}, "1200-15000"),
    ({"red": 0, "green": 0, "blue": 0, "white_temperature": 20000}, "1200-15000"),
    ({"red": True, "green": 0, "blue": 0}, "red must be a number"),
])
def test_out_of_range_values_are_refused_not_clamped(rig, kwargs, needle):
    provider, dimmer = rig
    out = provider.set_color(7, **kwargs)
    assert out["success"] is False and needle in out["error"]
    assert dimmer.calls == []


# ── white and white temperature without a colour ─────────────────────────────

class _Lamp(FakeDevice):
    def __init__(self, **attrs):
        super().__init__(id=7, name="Lamp")
        self.states, self.pluginId = {}, ""
        for key, value in attrs.items():
            setattr(self, key, value)


@pytest.fixture()
def lamp(rig, monkeypatch):
    """device_control's color action, on a lamp that does as it is told."""
    import indigo
    from types import SimpleNamespace
    from mcp_server.tools.device_control import DeviceControlHandler
    from test_toolsets import call_tool
    provider, dimmer = rig
    provider.ONOFF_CONFIRM_TIMEOUT_S = 0.05

    def _color(dev, **args):
        monkeypatch.setattr(indigo, "devices", {7: dev})

        def _send(dev_id, **levels):
            dimmer.calls.append((dev_id, levels))
            for name, value in levels.items():
                setattr(dev, name, value)
        monkeypatch.setattr(dimmer, "setColorLevels", _send)
        ctx = SimpleNamespace(logger=logging.getLogger("t"), data_provider=provider,
                              extended_tools_handler=None,
                              device_control_handler=DeviceControlHandler(provider))
        return call_tool(ctx, "device_control", device=7, action="color", **args), dimmer.calls
    return _color


@pytest.mark.parametrize("args, sent", [
    ({"white": 40}, {"whiteLevel": 40.0}),
    ({"white_temperature": 2700}, {"whiteTemperature": 2700}),
    ({"white": 0, "white_temperature": 6500}, {"whiteLevel": 0.0, "whiteTemperature": 6500})])
def test_white_alone_goes_to_a_white_spectrum_bulb(lamp, args, sent):
    """It has no colour, so asking for red, green and blue could never work."""
    reply, calls = lamp(_Lamp(supportsRGB=False, supportsWhite=True,
                              supportsWhiteTemperature=True, whiteLevel=10,
                              whiteTemperature=4000), **args)
    assert calls == [(7, sent)]
    assert reply["success"] is True and reply["confirmed"] is True, reply
    assert reply["levels_sent"] == reply["requested"] == reply["current"] == sent
    assert "requested_rgb" not in reply


@pytest.mark.parametrize("args, flag", [
    ({"color": "red"}, "supportsRGB"), ({"white": 40}, "supportsWhite"),
    ({"white_temperature": 2700}, "supportsWhiteTemperature"),
    ({"color": "red", "white_temperature": 2700}, "supportsWhiteTemperature")])
def test_what_the_lamp_does_not_support_is_refused_and_what_it_does_is_named(lamp, args, flag):
    every = {"supportsRGB": "RGB colour", "supportsWhite": "a white channel",
             "supportsWhiteTemperature": "white temperature", "supportsOnState": "on/off"}
    reply, calls = lamp(_Lamp(**{name: name != flag for name in every}), **args)
    assert calls == [] and reply["success"] is False
    assert reply["unsupported_capability"] == flag
    does = reply["error"].partition("It supports")[2]
    assert all((words in does) is (name != flag) for name, words in every.items()), does


@pytest.mark.parametrize("args, said", [
    ({"red": 255}, "all three"), ({"red": 255, "green": 0, "white": 20}, "all three"),
    ({}, "white_temperature")])
def test_half_a_colour_or_none_is_refused(lamp, args, said):
    reply, calls = lamp(_Lamp(), **args)
    assert calls == [] and reply["success"] is False and said in reply["error"]


@pytest.mark.parametrize("asked, sent", [(2700, True), (6500, True), (2000, False),
                                         (6600, False)])
def test_a_temperature_is_held_to_the_lamps_own_range(lamp, asked, sent):
    dev = _Lamp(pluginProps={"WhiteTemperatureMin": "2700", "WhiteTemperatureMax": 6500})
    dev.pluginId = "com.example.plugin"
    dev.globalProps = {"com.example.plugin": dict(dev.pluginProps)}
    reply, calls = lamp(dev, white_temperature=asked)
    assert bool(calls) is sent and reply["success"] is sent
    if not sent:
        assert "2700-6500" in reply["error"]


def test_a_range_the_wrong_way_round_is_not_used(lamp):
    dev = _Lamp(pluginId="com.example.plugin")
    dev.globalProps = {"com.example.plugin": {"WhiteTemperatureMin": 6500,
                                              "WhiteTemperatureMax": 2700}}
    dev.pluginProps = dev.globalProps["com.example.plugin"]
    assert lamp(dev, white_temperature=4000)[0]["success"] is True
    assert "1200-15000" in lamp(dev, white_temperature=900)[0]["error"]


def test_a_white_that_leaves_the_colours_lit_says_so(lamp):
    reply, _calls = lamp(_Lamp(redLevel=100, greenLevel=0, blueLevel=0, whiteLevel=0), white=50)
    assert "red, green and blue are still lit" in reply["note"]
    reply, _calls = lamp(_Lamp(redLevel=0, greenLevel=0, blueLevel=0, whiteLevel=0), white=50)
    assert "note" not in reply


def test_a_temperature_on_a_lamp_with_no_white_lit_says_so(lamp):
    reply, _calls = lamp(_Lamp(whiteLevel=0, whiteTemperature=4000), white_temperature=2700)
    assert "Its white level reads 0" in reply["note"]


def test_a_white_level_asked_for_as_0_is_not_remarked_on(lamp):
    reply, _calls = lamp(_Lamp(whiteLevel=10, whiteTemperature=4000), white=0,
                         white_temperature=2700)
    assert reply["current"]["whiteLevel"] == 0 and "note" not in reply
