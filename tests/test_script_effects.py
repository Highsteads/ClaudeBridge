#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_script_effects.py
# Description: What a script can log, and what it does to one device, read from
#              its text without running it.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import pytest

from mcp_server.common.script_effects import TELLING_LETTERS, read_script

LAMP, OTHER = 111222333, 444555666


def _effect(source):
    return read_script(source).effect_on(LAMP, "Reading Lamp")


@pytest.mark.parametrize("source, ways", [
    (f"indigo.device.turnOff({LAMP})", {"off"}),
    (f"LAMP = {LAMP}\nindigo.device.turnOn(LAMP)", {"on"}),
    ("indigo.device.turnOn('Reading Lamp')", {"on"}),
    (f"IDS = [{OTHER}, {LAMP}]\nfor i in IDS:\n    indigo.device.turnOff(i)", {"off"}),
    (f"R = {{'a': {LAMP}}}\nfor n, i in R.items():\n    indigo.device.turnOff(i)", {"off"}),
    (f"def off(d):\n    indigo.device.turnOff(d)\noff({LAMP})", {"off"}),
    (f"def off(d):\n    indigo.device.turnOff(d.id)\noff(d=indigo.devices[{LAMP}])", {"off"}),
    (f"def lamp():\n    return indigo.devices[{LAMP}]\nindigo.device.turnOn(lamp())", {"on"}),
    (f"L = {LAMP}\nif x:\n    indigo.device.turnOn(L)\nelse:\n    indigo.device.turnOff(L)",
     {"on", "off"}),
    (f"indigo.device.toggle({LAMP})", {None}),
    (f"indigo.device.turnOn({LAMP}, duration=60)", {None}),
    (f"indigo.dimmer.setBrightness({LAMP}, value=0)", {"off"}),
    (f"indigo.dimmer.setBrightness({LAMP}, value=30)", {"on"}),
    (f"indigo.dimmer.setBrightness({LAMP}, value=level)", {None}),
    (f"plugin.executeAction('go', deviceId={LAMP}, props={{}})", {None}),
    (f"indigo.device.unlock({LAMP})", {"unlocked"}),
])
def test_what_it_does_to_the_device(source, ways):
    effect = _effect(source)
    assert (effect.verdict, set(effect.ways)) == ("acts", ways)


@pytest.mark.parametrize("source", [
    f"if indigo.devices[{LAMP}].onState:\n    indigo.device.turnOn({OTHER})",
    f"LAMP = {LAMP}\nFAN = {OTHER}\nlit = indigo.devices[LAMP].onState\nindigo.device.turnOff(FAN)",
    f"R = {{'lamp': {LAMP}, 'fan': {OTHER}}}\nindigo.device.turnOff(R['fan'])",
    f"print(str({LAMP}))",
    f"indigo.device.statusRequest({LAMP})",
    f"def off(d):\n    indigo.device.turnOff(d)\noff({OTHER})\nlog({LAMP})",
    f"indigo.variable.updateValue({OTHER}, str(indigo.devices[{LAMP}].onState))",
])
def test_a_script_that_only_looks_at_it(source):
    assert _effect(source).verdict == "reads"


@pytest.mark.parametrize("source", [
    f"lamps.look_after({LAMP})",                         # not in this file
    f"LAMP = {LAMP}\nlit = indigo.devices[LAMP].onState\nclient.publish('lamp/set', 'ON')",
    f"lit = indigo.devices[{LAMP}].onState\nindigo.actionGroup.execute({OTHER})",
])
def test_one_that_cannot_be_told(source):
    assert _effect(source).verdict == "unknown"


def test_one_brightness_is_kept_and_two_are_not():
    one = f"indigo.dimmer.setBrightness({LAMP}, value=30)\n"
    assert _effect(one).level == 30
    assert _effect(one + one.replace("30", "60")).level is None


def test_a_script_python_cannot_read_is_none():
    assert read_script("print 'old'") is None and read_script("x = (") is None


LOG = "def log(message, level='INFO'):\n    indigo.server.log(f'[{now()}] {message}', level=level)\n"


@pytest.mark.parametrize("source, line, fits", [
    ("log('Reading Lamp turned off')", "Reading Lamp turned off", True),
    ("log(f'{n} turned off: the {room} is empty')", "Lamp turned off: the hall is empty", True),
    ("log(f'{n} turned off: the {room} is empty')", "Lamp turned on: the hall is empty", False),
    ("log('%s went off after %d minutes' % (n, m))", "Lamp went off after 10 minutes", True),
    ("log('{} went off after {:.1f} s'.format(n, m))", "Lamp went off after 1.0 s", True),
    ("log('Lights: ' + ', '.join(n) + ' turned off')", "Lights: a, b turned off", True),
    ("say = 'off' if x else 'on'\nlog(f'{n} was put {say} for the night')",
     "Lamp was put on for the night", True),
    ("say = 'off' if x else 'on'\nlog(f'{n} was put {say} for the night')",
     "Lamp was put out for the night", False),
    ("log('Reading Lamp turned on')", "Reading Lamp turned on at 60%", False),
    ("logger.warning('Reading Lamp would not go off')", "Reading Lamp would not go off", True),
    ("def tell(m):\n    log(m)\ntell('the hall is quiet again')", "the hall is quiet again", True),
    ("def off(n):\n    log(f'{n} turned off')\noff('Reading Lamp')", "Reading Lamp turned off", True),
    ("def off(n):\n    log(f'{n} turned off')\noff('Hall Fan')", "Reading Lamp turned off", False),
    ("log(f'00:{n} turned off')", "Lamp turned off", False),        # 00: is only in the stamp
    ("x = 'Reading Lamp turned off'", "Reading Lamp turned off", False),     # never logged
])
def test_the_lines_it_can_write(source, line, fits):
    assert bool(read_script(LOG + source).can_log(f"[12:00:01.234] {line}")) is fits


def test_a_text_that_is_nearly_all_gaps_says_too_little():
    script = read_script(LOG + "log(f'{name} turned {state}')\nlog(f'{name} off: the hall is quiet')")
    assert 0 < script.can_log("Lamp turned on") < TELLING_LETTERS
    assert script.can_log("Lamp off: the hall is quiet") >= TELLING_LETTERS


# ── "Only looks at it" is said when it is proved, and not before ─────────────

@pytest.mark.parametrize("source, ways", [
    (f"todo = []\ntodo.append({LAMP})\nfor d in todo:\n    indigo.device.turnOff(d)", {"off"}),
    (f"s = set()\ns.add({LAMP})\nfor d in s:\n    indigo.device.turnOff(d)", {"off"}),
    (f"s = []\ns.extend([{LAMP}])\nfor d in s:\n    indigo.device.turnOff(d)", {"off"}),
    (f"s = []\ns.insert(0, {LAMP})\nfor d in s:\n    indigo.device.turnOff(d)", {"off"}),
    (f"s = {{}}\ns.update({{'a': {LAMP}}})\nfor d in s.values():\n    indigo.device.turnOff(d)",
     {"off"}),
    (f"s = {{}}\ns.setdefault('a', {LAMP})\nindigo.device.turnOff(s['a'])", {"off"}),
    (f"s = dict(a={LAMP})\nindigo.device.turnOff(s['a'])", {"off"}),
    (f"def fill(out):\n    out.append({LAMP})\ntodo = [{OTHER}]\nfill(todo)\n"
     f"for d in todo:\n    indigo.device.turnOff(d)", {"off"}),
    (f"def turnOff(dev):\n    indigo.device.turnOff(dev)\nturnOff({LAMP})", {"off"}),
    (f"def toggle(dev):\n    indigo.device.toggle(dev)\ntoggle({LAMP})", {None}),
    (f"def lock(x):\n    pass\nindigo.device.lock({LAMP})", {"locked"}),
    (f"IDS = '{LAMP},{OTHER}'\nfor i in IDS.split(','):\n    indigo.device.turnOff(int(i))",
     {"off"}),
    (f"def off(**kw):\n    indigo.device.turnOff(kw['dev'])\noff(dev={LAMP})", {"off"}),
    (f"def off(*devs):\n    for d in devs:\n        indigo.device.turnOff(d)\noff(5, {LAMP})",
     {"off"}),
    (f"def off(a, b):\n    indigo.device.turnOff(b)\nIDS = ({OTHER}, {LAMP})\noff(*IDS)", {"off"}),
    (f"def off(a, b):\n    indigo.device.turnOff(b)\nW = {{'a': 5, 'b': {LAMP}}}\noff(**W)",
     {"off"}),
    (f"class R:\n    lamp = {LAMP}\nindigo.device.turnOff(R.lamp)", {"off"}),
    (f"class R:\n    def __init__(self):\n        lamp = {LAMP}\n        self.lamp = lamp\n"
     f"    def off(self):\n        indigo.device.turnOff(self.lamp)\nR().off()", {"off"}),
    (f"def g():\n    yield {LAMP}\nfor d in g():\n    indigo.device.turnOff(d)", {"off"}),
    (f"def g():\n    yield from [{LAMP}]\nfor d in g():\n    indigo.device.turnOff(d)", {"off"}),
    (f"def main():\n    lamp = {LAMP}\n    def off():\n        indigo.device.turnOff(lamp)\n"
     f"    off()\nmain()", {"off"}),
    (f"def main():\n    lamp = {OTHER}\n    def pick():\n        nonlocal lamp\n"
     f"        lamp = {LAMP}\n    pick()\n    indigo.device.turnOff(lamp)\nmain()", {"off"}),
    (f"lamp = 5\ndef pick():\n    global lamp\n    lamp = {LAMP}\npick()\n"
     f"indigo.device.turnOff(lamp)", {"off"}),
    (f"for row in [(5, {LAMP}), (6, {OTHER})]:\n    indigo.device.turnOff(row[1])", {"off"}),
    (f"class A:\n    def off(self, d):\n        indigo.device.turnOff(d)\nA().off({LAMP})", {"off"}),
    # A switch that could not be followed may be of this device too.
    (f"indigo.device.turnOff({LAMP})\nfor d in found():\n    indigo.device.turnOn(d)",
     {"off", "on"}),
    (f"ROOMS = {{}}\nROOMS['hall'] = {LAMP}\nindigo.device.turnOff(ROOMS['hall'])", {"off"}),
    # A name for Indigo's own commands, beside a function called the same.
    (f"dev = indigo.device\ndef turnOff(x):\n    pass\ndev.turnOff({LAMP})", {"off"}),
])
def test_the_device_is_followed_through_what_gathers_and_hands_it_on(source, ways):
    effect = _effect(source)
    assert (effect.verdict, set(effect.ways)) == ("acts", ways)


LOOK = f"lit = indigo.devices[{LAMP}].onState\n"


@pytest.mark.parametrize("source", [
    f"IDS = [{LAMP}, 5]\nfor dev in indigo.devices.iter('indigo.dimmer'):\n"
    f"    if dev.id in IDS:\n        indigo.device.turnOff(dev.id)",
    "for dev in indigo.devices:\n    if dev.name == 'Reading Lamp':\n        "
    "indigo.device.turnOff(dev)",
    f"KEEP = [{LAMP}]\nfor dev in indigo.devices:\n    if dev.id not in KEEP:\n        "
    f"indigo.device.turnOff(dev)",
    f"list(map(indigo.device.turnOff, IDS))\n{LOOK}",
    f"off = indigo.device.turnOff\nfor d in found():\n    off(d)\n{LOOK}",
    f"getattr(indigo.device, 'turnOff')(which)\n{LOOK}",
    f"{LOOK}indigo.device.turnOff(int(indigo.variables[5].value))",
    f"{LOOK}for d in find():\n    indigo.device.turnOff(d)",
    f"{LOOK}todo = []\nfind(todo)\nfor d in todo:\n    indigo.device.turnOff(d)",
    f"{LOOK}indigo.device.turnOff(f'{{room}} Lamp')",
    f"{LOOK}indigo.device.turnOff('Reading ' + 'Lamp')",
    f"{LOOK}(lambda d: indigo.device.turnOff(d))(pick())",
    f"d = {OTHER}\n{LOOK}each(lambda d: indigo.device.turnOff(d))",
    f"{LOOK}plugin.executeAction('off', deviceId=which)",
    f"{LOOK}plugin.executeAction('off', props=settings())",
    f"{LOOK}indigo.device.allOff()",
    f"{LOOK}indigo.dimmer.allLightsOff()",
    f"{LOOK}indigo.trigger.execute({OTHER})",
    f"{LOOK}import lamps\nlamps.all_off()",
    f"{LOOK}from lamps import *",
    f"import lamps\nlamps.update({LAMP}, 'off')",
    f"import lamps\ndef off(x):\n    pass\nlamps.off({LAMP})",
])
def test_a_switch_that_cannot_be_followed_is_not_only_looking(source):
    assert _effect(source).verdict == "unknown"


@pytest.mark.parametrize("source", [
    f"FANS = [{OTHER}]\nFANS.append(5)\n{LOOK}for f in FANS:\n    indigo.device.turnOff(f)",
    f"def off(d):\n    indigo.device.turnOff(d)\nfor f in ({OTHER}, 5):\n    off(f)\n{LOOK}",
    f"{LOOK}indigo.device.turnOff(indigo.devices['Hall Fan'].id)",
    f"R = {{'fan': {{'id': {OTHER}}}}}\n{LOOK}indigo.device.turnOff(R['fan']['id'])",
    f"class R:\n    fan = {OTHER}\n    def off(self):\n        indigo.device.turnOff(self.fan)\n"
    f"R().off()\n{LOOK}",
    f"{LOOK}plugin.executeAction('send', props={{'msgBody': 'it is lit'}})",
    f"import threading\nt = threading.Thread(target=main)\nt.run()\n{LOOK}",
    f"seen = []\nseen.append({LAMP})\nindigo.device.turnOff({OTHER})",
])
def test_every_switch_followed_to_another_device_is_only_looking(source):
    assert _effect(source).verdict == "reads"


# ── A device seen switched on may be switched off in a way not followed ──────

ON = f"if dark:\n    indigo.device.turnOn({LAMP})\nelse:\n    "


@pytest.mark.parametrize("source", [
    f"import threading\nindigo.device.turnOn({LAMP})\n"
    f"threading.Timer(60, indigo.device.turnOff, [{LAMP}]).start()",
    f"off = indigo.device.turnOff\n{ON}off({LAMP})",
    f"{ON}getattr(indigo.device, 'turnOff')({LAMP})",
    f"{ON}indigo.actionGroup.execute(777888999)",
    f"group = indigo.actionGroup\n{ON}group.execute(777888999)",
    f"import requests\n{ON}requests.get('http://192.0.2.4/relay/0?turn=off')",
    f"from urllib.request import urlopen\n{ON}urlopen('http://192.0.2.4/off')",
    f"from subprocess import run\n{ON}run(['curl', 'http://192.0.2.4/off'])",
    f"import http.client\n{ON}http.client.HTTPConnection('192.0.2.4').request('GET', '/off')",
    f"from http.client import HTTPConnection\n{ON}HTTPConnection('192.0.2.4').request('GET', '/')",
    f"{ON}client.publish('lamp/set', 'OFF')",
    f"import lamps\n{ON}lamps.all_off()",
    f"import lamps\n{ON}lamps.set({LAMP}, 0)",
    f"{ON}look_after({LAMP})",
    f"{ON}ACTIONS[which]({LAMP})",
    f"{ON}indigo.device.someNewCommand({LAMP})",
    f"{ON}getattr(indigo.device, act)(other)",
    f"{ON}getattr(indigo, 'actionGroup').execute(777888999)",
    f"run = indigo.trigger.execute\n{ON}run(777888999)",
    f"import yeelight\nbulb = yeelight.Bulb('192.0.2.4')\n{ON}bulb.turn_off()",
    f"import importlib\n{ON}importlib.import_module('lamps').off()",
    f"from socket import create_connection\n{ON}create_connection(('192.0.2.4', 80))",
    f"import socket as s\n{ON}s.socket()",
    f"import subprocess as sp\n{ON}sp.run(['curl', 'http://192.0.2.4/off'])",
    f"import requests as rq\n{ON}rq.get('http://192.0.2.4/off')",
    f"from requests import get\n{ON}get('http://192.0.2.4/off')",
    f"import httpx\n{ON}httpx.get('http://192.0.2.4/off')",
    f"import http.client as hc\n{ON}hc.HTTPConnection('192.0.2.4')",
    f"{ON}lamps.set_level(0)",
    f"from lamps import divmod\n{ON}divmod({LAMP}, 0)",
    f"{ON}hue.executeAction('recallScene', props={{'sceneId': 'abc'}})",
])
def test_a_device_or_a_command_that_leaves_the_script_may_go_either_way(source):
    effect = _effect(source)
    assert (effect.verdict, set(effect.ways), effect.direction) == ("acts", {"on", None}, None)
    assert _effect(f"indigo.dimmer.setBrightness({LAMP}, value=30)\n{source}").level is None


@pytest.mark.parametrize("more", [
    f"level = getattr(indigo.devices[{LAMP}], 'brightness', 0)",
    f"lamp = indigo.devices[{LAMP}]\nlevel = getattr(lamp, 'brightness', 0)",
    "names = getattr(indigo, 'devices')",
    "pushover.executeAction('send', props={'msgBody': 'the lamp is ' + state})",
    "pushover.executeAction('send', deviceId=0, props={'msgBody': text})",
    f"pushover.executeAction('open', deviceId={OTHER}, props={{'level': 5}})",
    f"log(f'{{indigo.devices[{LAMP}].name}} is on')",
    f"import time, json, os\ntime.sleep(5)\njson.dumps([1])\nos.path.exists('x')\nstr({LAMP})",
    "from house_log import log\nlog('done')",
    f"indigo.device.statusRequest({LAMP})",
    f"seen = []\nseen.append({LAMP})",
    f"lamp = indigo.devices[{LAMP}]\nindigo.variable.updateValue(55, lamp.name)",
    f"indigo.variable.updateValue(55, str({LAMP}))",
    f"import json\nwith open('x') as f:\n    json.dump({{str({LAMP}): 1}}, f)",
    f"import json\nkept = json.load(open('x'))\nkept.append({LAMP})",
    f"import csv\nlamp = indigo.devices[{LAMP}]\ncsv.writer(open('x')).writerow([lamp.name, 1])",
    f"lamp = indigo.devices[{LAMP}]\nopen('x', 'a').write(lamp.name + ' on')",
    f"import re\nlamp = indigo.devices[{LAMP}]\nkey = re.sub(' ', '_', lamp.name)",
    f"lamp = indigo.devices[{LAMP}]\nindigo.server.speak('Turned on ' + lamp.name)",
    f"lamp = indigo.devices[{LAMP}]\nindigo.server.sendEmailTo('someone@example.com', body=lamp.name)",
    "import pytz\nnow = pytz.timezone('Europe/London')",
    "from plugin_utils import as_bool\nquiet = as_bool('x')",
    f"socket = indigo.devices[{LAMP}]\nsocket.refreshFromServer()",
    "# publish this, run a subprocess or os.system() by the wall socket\nnote = 'exec( and eval('",
    "import socket\nhost = socket.gethostname()",
    "import logging\nlg = logging.getLogger('x')\nlg.setLevel(logging.INFO)",
    "import urllib.request, urllib.parse\nq = urllib.parse.quote('x')",
    "if sun.isOn() or sun.is_on():\n    pass",
    f"class Room:\n    def __init__(self, lamp):\n        self.lamp = lamp\nRoom({LAMP})",
    f"from collections import namedtuple\nRoom = namedtuple('Room', 'lamp')\nRoom({LAMP})",
    f"class Oops(Exception):\n    pass\nif gone:\n    raise Oops({LAMP})",
    f"name = lambda d: indigo.devices[d].name\nname({LAMP})",
    f"kept = indigo.Dict({{'id': {LAMP}}})",
    f"indigo.device.removeDelayedActions({LAMP})",
    f"half = divmod({LAMP}, 2)",
    "import random\nrandom.setstate(kept)",
])
def test_what_only_looks_leaves_the_one_direction_as_it_is(more):
    effect = _effect(f"indigo.device.turnOn({LAMP})\n{more}")
    assert (effect.verdict, set(effect.ways)) == ("acts", {"on"})


@pytest.mark.parametrize("source, ways", [
    (f"IDS = '{LAMP} {OTHER}'\nfor i in IDS.split():\n    indigo.device.turnOff(int(i))", {"off"}),
    (f"for p in 'hall:{LAMP},porch:{OTHER}'.split(','):\n"
     f"    indigo.device.turnOff(int(p.split(':')[1]))", {"off"}),
    ("indigo.device.turnOff('Hall Fan;Reading Lamp'.split(';')[1])", {"off"}),
    (f"plugin.executeAction('go', {OTHER}, {{'also': {LAMP}}})", {None}),
    (f"plugin.executeAction('go', props={{'also': '{LAMP}'}})", {None}),
])
def test_it_is_found_inside_a_text_and_a_plugins_settings(source, ways):
    effect = _effect(source)
    assert (effect.verdict, set(effect.ways)) == ("acts", ways)


@pytest.mark.parametrize("source", [
    f"import lighting\nlighting.set({LAMP}, 0)",
    f"from lighting import update\nupdate({LAMP})",
    f"{LOOK}import http.client\nc = http.client.HTTPConnection('192.0.2.4')",
    f"{LOOK}import socket\ns = socket.socket()\ns.sendall(b'off')",
    f"{LOOK}import os\nos.popen('curl http://192.0.2.4/off')",
    f"{LOOK}from os import system\nsystem('curl http://192.0.2.4/off')",
    f"{LOOK}indigo.insteon.sendSceneOff(5)",
    f"{LOOK}indigo.x10.sendOff('A1')",
    f"{LOOK}indigo.zwave.sendRaw(device=which, cmdBytes=[37, 1, 0])",
    f"{LOOK}ag = indigo.actionGroup\nag.execute(777888999)",
    f"{LOOK}hue.executeAction('recallScene', props={{'sceneId': 'abc'}})",
    f"{LOOK}hue.executeAction('recallScene', 0, {{'sceneId': 'abc'}})",
    f"{LOOK}hue.executeAction(which, props={{'sceneId': 'abc'}})",
    f"{LOOK}getattr(indigo.device, command)(which)",
    f"{LOOK}getattr(indigo.actionGroup, 'execute')(777888999)",
])
def test_what_reaches_out_of_the_script_is_not_only_looking(source):
    assert _effect(source).verdict == "unknown"


@pytest.mark.parametrize("source", [
    f"{LOOK}pushover.executeAction('send', props={{'msgBody': 'the lamp is ' + state}})",
    f"{LOOK}level = getattr(indigo.devices[{LAMP}], 'brightness', 0)",
    f"{LOOK}from house_log import log\nlog('lit')",
    f"log('Reading Lamp and {LAMP} are one and the same')",
    f"# the wall socket by the sofa, and what requests. publish\n{LOOK}log('lit')",
])
def test_a_notice_a_value_and_a_log_line_are_only_looking(source):
    assert _effect(source).verdict == "reads"
