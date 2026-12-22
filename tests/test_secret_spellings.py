#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_secret_spellings.py
# Description: A known secret is blanked however it is written (percent
#              encoded, JSON escaped, as a number), the text constants of a
#              credential setting that is worked out when the file runs count,
#              and a setting that cannot be read is named once, never shown.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
from urllib.parse import quote, quote_plus

import pytest

from mcp_server.security.secret_redactor import SecretRedactor, credential_values_from_source

SECRET = 'p/w+1 "é&'
VALUES = {SECRET: "MY_PASSWORD", "73519024": "DOOR_PIN"}


@pytest.mark.parametrize("spelt", [
    SECRET, quote(SECRET), quote(SECRET, safe=""), quote_plus(SECRET),
    quote(SECRET, safe="").replace("%2F", "%2f").replace("%2B", "%2b").lower(),
    json.dumps(SECRET)[1:-1], json.dumps(SECRET, ensure_ascii=False)[1:-1],
    json.dumps({"inner": json.dumps({"a": SECRET})}).split("a\\\": \\\"")[1].split("\\\"}")[0],
])
def test_every_spelling_is_blanked(spelt):
    out = SecretRedactor.redact_text(f"at https://example.com/?a={spelt}&b=1", VALUES)
    assert out == "at https://example.com/?a=[redacted MY_PASSWORD]&b=1"


def test_a_bare_number_is_blanked_and_others_kept():
    out = SecretRedactor.redact_obj({"a": 73519024, "b": [73519024, 12], "c": True, "d": 1.5},
                                    VALUES)
    assert out == {"a": "[redacted DOOR_PIN]", "b": ["[redacted DOOR_PIN]", 12], "c": True,
                   "d": 1.5}


@pytest.mark.parametrize("line,values", [
    ('API_KEY = "abc" + "defghi"', {"abcdefghi"}),
    ('BASE = "abcdef"\nAPI_KEY = f"{BASE}-99"', {"abcdef-99"}),
    ('API_KEY = "one-secret".strip()', {"one-secret"}),
    ('API_KEY = str("one-secret")', {"one-secret"}),
    ('API_KEY = os.environ.get("NAME_OF_VAR", "one-secret")', {"one-secret"}),
    ('API_KEY = os.getenv("NAME_OF_VAR", default="one-secret")', {"one-secret"}),
    ('API_KEY = os.environ.get("NAME_OF_VAR") or "one-secret"', {"one-secret"}),
    ('API_KEY = "one-secret" if "NAME_OF_VAR" in os.environ else "two-secret"',
     {"one-secret", "two-secret"}),
    ('API_KEY = os.environ["NAME_OF_VAR"]', set()),
    ('API_KEY = open("/etc/some/file", encoding="utf-16").read().strip()', set()),
    ('API_KEY = Path("~/some/file").read_text()', set()),
    ('API_KEY = load("/etc/some/file")', set()),
    ('API_KEY = load("https://example.com/key")', set()),
    ('API_KEY = "Bearer " + load()', set()),
    ('API_KEY = keyring.get_password("some-service", "some-user")', set()),
    ('API_KEY = json.loads(text)["some-name"]', set()),
    ('CAMERAS = {"front": {"user": "someone", "password": str("one-secret")}}', {"one-secret"}),
    ('CAMERAS = dict(user="someone", password="one-secret")', {"one-secret"}),
    ('API_KEY = "pre-" + "%s-post" % load("some-name")', {"%s-post"}),
    ('API_KEY = f"{load()}-secret"', {"-secret"}),
    ('API_KEY = base64.b64decode("c2VjcmV0").decode("latin-1")', {"c2VjcmV0"}),
    ('API_KEY = " one-secret ".strip().replace("some-word", "another")', {"one-secret"}),
    ('KEYS = dict(one="one-secret", two=load("some-name"))', {"one-secret"}),
    ('KEYS = [load("some-name"), "one-secret"]', {"one-secret"}),
    ('API_KEY = {"a": "one-secret"}[load("some-name")]', {"one-secret"}),
    ('API_KEY = "one-secret" if load("some-name") else None', {"one-secret"}),
    ('API_KEY = "one-secret" if modes.get("kind", "some-word") else None', {"one-secret"}),
    ('API_KEY = ("one-secret", load("some-name"))[0]', {"one-secret"}),
    # an argument says where to look, or how, and is an ordinary word
    ('API_KEY = subprocess.check_output(["security", "find-generic-password", "-s", "gateway"],'
     ' text=True).strip()', set()),
    ('PIN_CODE = read_line("Kitchen")', set()),
    ('PIN_CODE = read_line(name="Kitchen", key="Bedroom")', set()),
    ('HOST = read_line(key="Kitchen")', set()),
    ('API_KEY = read_lines("Kitchen")["Bedroom"]', set()),
    ('API_KEY = [read_line(x) for x in ("Kitchen",)][0]', set()),
    ('API_KEY, HOST = "one-secret".strip(), load("somewhere")', {"one-secret"}),
    ('BASE = "one-secret"\nBASE = load()\nAPI_KEY = BASE', set()),
    ('HOST = load("somewhere")', set()),
    ('STREAM_URL = "rtsp://someone:one%40secret@192.0.2.9:554/1"', {"one@secret"}),
    ('STREAMS = ["http://192.0.2.9:8080/@one:two", "rtsp://someone@192.0.2.9/1", "http://[x@y"]',
     set()),
    ('API_KEY = str("tiny")', set()),
])
def test_the_constants_of_a_setting_that_is_worked_out(line, values):
    assert set(credential_values_from_source("import os\n" + line + "\n")) == values


def test_a_setting_that_cannot_be_read_is_named_once_and_never_shown(tmp_path, caplog):
    path = tmp_path / "IndigoSecrets.py"
    path.write_text('PLAIN_KEY = "plain-secret"\nHUB_TOKEN = load() or "half-secret"\n'
                    'HOST = load("somewhere")\nCAMS = {"password": load()}\n', encoding="utf-8")
    log = logging.getLogger("spellings")
    r = SecretRedactor(str(path), logger=log)
    with caplog.at_level(logging.DEBUG, logger="spellings"):
        assert set(r.load()) == {"plain-secret", "half-secret"}
        r.load()
        path.write_text(path.read_text() + "# touched\n")
        r.load()
    assert len(caplog.records) == 1
    said = caplog.records[0].getMessage()
    assert "CAMS, HUB_TOKEN" in said and "secret\"" not in said
    for hidden in ("half-secret", "plain-secret", "PLAIN_KEY", "HOST"):
        assert hidden not in said


def test_the_handler_gives_the_redactor_its_log():
    from types import SimpleNamespace

    from mcp_server.mcp_handler import MCPHandler
    h = object.__new__(MCPHandler)
    h._secret_redactor, h.plugin, h.logger = None, SimpleNamespace(pluginPrefs={}), object()
    assert h._get_secret_redactor()._logger is h.logger


def test_a_worked_out_setting_does_not_blank_ordinary_words(tmp_path):
    from mcp_server.mcp_handler import MCPHandler
    path = tmp_path / "IndigoSecrets.py"
    path.write_text('HUB_PASSWORD = run(["security", "find-generic-password"])\n'
                    'PIN_CODE = read_line("Kitchen")\n', encoding="utf-8")
    h = object.__new__(MCPHandler)
    h.logger = logging.getLogger("spellings")
    h._secret_redactor = SecretRedactor(str(path))
    reply = {"source": "# home security service", "security": "Kitchen Light"}
    assert json.loads(h._redact_for_non_admin("read_script", dict(reply))[0]) == reply


def test_a_known_value_used_as_a_key_is_blanked():
    assert SecretRedactor.redact_obj({SECRET: 1}, VALUES) == {"[redacted MY_PASSWORD]": 1}


def test_the_spellings_are_worked_out_once_for_a_reply(monkeypatch):
    from mcp_server.security import secret_redactor as sr
    calls = []
    real = sr._spellings
    monkeypatch.setattr(sr, "_spellings", lambda secret: calls.append(secret) or real(secret))
    values = {f"secret-number-{i}": f"KEY_{i}" for i in range(20)}
    reply = [{"name": f"Lamp {i}", "note": "secret-number-7"} for i in range(500)]
    out = SecretRedactor.redact_obj(reply, values)
    assert out[499] == {"name": "Lamp 499", "note": "[redacted KEY_7]"}
    assert len(calls) <= len(values)
    calls.clear()
    for _ in range(50):                               # as the change log asks, text by text
        SecretRedactor.redact_text("nothing here", values)
    assert len(calls) <= len(values)
    values["secret-number-99"] = "KEY_99"             # a rotated key is seen at once
    assert SecretRedactor.redact_text("secret-number-99", values) == "[redacted KEY_99]"
