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

import base64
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
    base64.b64encode(SECRET.encode()).decode(), base64.urlsafe_b64encode(SECRET.encode()).decode(),
    base64.b64encode(SECRET.encode()).decode().rstrip("="),
])
def test_every_spelling_is_blanked(spelt):
    out = SecretRedactor.redact_text(f"at https://example.com/?a={spelt}&b=1", VALUES)
    assert out == "at https://example.com/?a=[redacted MY_PASSWORD]&b=1"


def test_base64_of_the_value_alone_is_blanked_with_its_padding():
    # Values whose base64 holds "+", "/" and one or two "=".
    for secret in ("abc>>>?", "abc???>>", "plain-secret-1", "a-longer secret, 22 ch"):
        for form in (base64.b64encode, base64.urlsafe_b64encode):
            written = form(secret.encode()).decode()
            for text in (written, written.rstrip("="), quote(written, safe="")):
                assert SecretRedactor.redact_text(f"key {text}, end", {secret: "A_KEY"}) \
                    == "key [redacted A_KEY], end", (secret, text)


def test_a_known_number_is_blanked_however_the_number_is_held():
    values = {"73519024": "DOOR_PIN", "012345678": "GATE_PIN", "12345": "SHORT"}
    assert SecretRedactor.redact_obj([73519024, 73519024.0, 12345678, 73519025, 7.5], values) == [
        "[redacted DOOR_PIN]", "[redacted DOOR_PIN]", "[redacted GATE_PIN]", 73519025, 7.5]
    assert SecretRedactor.redact_obj({"a": 12345, "b": float("inf"), "c": float("nan")}, {})["a"] \
        == 12345
    assert SecretRedactor.redact_obj([-12345, 10 ** 100], {"-12345": "A", str(10 ** 100): "B"}) \
        == ["[redacted A]", "[redacted B]"]
    odd = [float("inf"), 10 ** 400, -1]
    assert SecretRedactor.redact_obj(odd, values) == odd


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
    # the other common ways of writing one
    ('API_KEY: str = "one-secret"', {"one-secret"}),
    ('API_KEY = ("one-"\n           "secret")', {"one-secret"}),
    ('API_KEY = b"one-secret"', {"one-secret"}),
    ('API_KEY = b"one-secret".decode()', {"one-secret"}),
    ('API_KEY = "".join(["one-", "secret"])', {"one-secret"}),
    ('API_KEY = "-".join(("one", "secret"))', {"one-secret"}),
    ('API_KEY = "-".join(["one-secret", load()])', {"one-secret"}),
    ('API_KEY = "one-"\nAPI_KEY += "secret"', {"one-secret"}),
    ('API_KEY = "one-secret"\nAPI_KEY += load()', {"one-secret"}),
    ('HUB = {}\nHUB["password"] = "one-secret"\nHUB["host"] = "somewhere"', {"one-secret"}),
    ('LOGINS = {}\nLOGINS["front"] = "one-secret"', {"one-secret"}),
    ('hub.password = "one-secret"\nhub.host = "somewhere"', {"one-secret"}),
    ('HUB["password"] = load() or "one-secret"', {"one-secret"}),
    ('os.environ["API_KEY"] = "one-secret"', {"one-secret"}),
    ('os.environ.setdefault("API_KEY", "one-secret")\nos.environ.setdefault("HOST", "somewhere")',
     {"one-secret"}),
    ('API_KEY = os.environ.setdefault("NAME_OF_VAR", "one-secret")', {"one-secret"}),
    ('class Hub:\n    api_key = "one-secret"\n    host = "somewhere"', {"one-secret"}),
    ('X = "one-secret"\nclass Hub:\n    X = "other-thing"\nAPI_KEY = X', {"one-secret"}),
    ('class Hub:\n    X = "one-secret"\n    API_KEY = X', {"one-secret"}),
    ('HUB = {}\nHUB.update({"password": "one-secret", "host": "somewhere"})', {"one-secret"}),
    ('HUB = {}\nHUB.update(password="one-secret", host="somewhere")', {"one-secret"}),
    ('KEY_HASH.update(b"some-words")', set()),
    ('def f():\n    api_key = "one-secret"', set()),
    ('HUB = {"password": os.environ.get("NAME_OF_VAR", "one-secret")}', {"one-secret"}),
    ('KEYS = {"front": ["one-secret", "two-secret"]}', {"one-secret", "two-secret"}),
    ('API_KEY = 73519024', {"73519024"}),
])
def test_the_constants_of_a_setting_that_is_worked_out(line, values):
    assert set(credential_values_from_source("import os\n" + line + "\n")) == values


@pytest.mark.parametrize("source", [
    'API_KEY: str = "one-secret"',
    'try:\n    import nothing\nexcept ImportError:\n    API_KEY = "one-secret"',
    'CAMERAS = [{"host": "somewhere", "password": "one-secret"}]',
])
def test_a_setting_is_found_however_it_is_written(source):
    assert set(credential_values_from_source(source + "\n")) == {"one-secret"}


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
    warned = [c for c in caplog.records if c.levelno >= logging.WARNING]
    assert len(warned) == 1
    said = warned[0].getMessage()
    assert "CAMS, HUB_TOKEN" in said and "secret\"" not in said
    for hidden in ("half-secret", "plain-secret", "PLAIN_KEY", "HOST"):
        assert hidden not in said


def test_the_log_says_how_many_settings_were_read_and_how_many_skipped(tmp_path, caplog):
    path = tmp_path / "IndigoSecrets.py"
    path.write_text('PLAIN_KEY = "plain-secret"\nSAME_KEY = "plain-secret"\n'
                    'CAMS = {"a": {"password": "cam-secret-1"}, "b": {"password": "cam-secret-2"}}\n'
                    'HUB_TOKEN = load() or "half-secret"\nDOOR_PIN = "4821"\nEMPTY_KEY = ""\n'
                    'HOST = "somewhere"\n', encoding="utf-8")
    r = SecretRedactor(str(path), logger=logging.getLogger("spellings"))
    with caplog.at_level(logging.DEBUG, logger="spellings"):
        r.load()
        r.load()
        path.write_text(path.read_text() + "# touched\n")
        r.load()
        said = [c.getMessage() for c in caplog.records if c.levelno == logging.INFO]
        assert len(said) == 1, "once, not at every reading of the file"
        # PLAIN_KEY, SAME_KEY and CAMS; HUB_TOKEN (worked out) and DOOR_PIN (too short).
        assert "3 credential settings read" in said[0] and "2 skipped" in said[0]
        for hidden in ("secret", "4821", "somewhere", "PLAIN_KEY", "DOOR_PIN"):
            assert hidden not in said[0]
        path.write_text('PLAIN_KEY = "plain-secret"\n')
        r.load()
    said = [c.getMessage() for c in caplog.records if c.levelno == logging.INFO]
    assert len(said) == 2 and "1 credential setting read" in said[1] and "0 skipped" in said[1]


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
