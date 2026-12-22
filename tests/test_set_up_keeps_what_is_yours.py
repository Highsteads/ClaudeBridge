#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_set_up_keeps_what_is_yours.py
# Description: Setting Claude Code up: a real key is found and a bad one never used
#              or shown, the owner's own changes to their files are kept, and an
#              entry they took out stays out.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
import os
import re
import shutil
import subprocess

import pytest

from conftest import SERVER_PLUGIN
from mcp_server import client_setup
import test_client_setup as _cs
from test_client_setup import _run, _token_in, _write_secrets

env = _cs.env  # the fixture, shared

DOCS = os.path.join(os.path.dirname(__file__), "..", "docs")
KEYS_OFF = client_setup.KEYS_OFF_MARKER


def _secrets_text(env, text):
    path = env.install / "Preferences" / "secrets.json"
    path.write_text(text, encoding="utf-8")
    return path


def _set_up(env, once=None, **more):
    return client_setup.setup_claude_code_integration(
        env.log, bundle_dir=str(env.bundle), install_folder=str(env.install),
        home=str(env.home), fallback_token="", mcp_json_once=once, **more)


def _entry(env):
    return json.loads((env.home / ".mcp.json").read_text())["mcpServers"].get("indigo-mcp")


# ── The key ──────────────────────────────────────────────────────────────────

@pytest.mark.parametrize("before", [
    [KEYS_OFF], ["REPLACE_WITH_A_LONG_RANDOM_KEY"], ["a-long-random-phrase-of-your-own"],
    ["odd\nkey"], ["odd\x7fkey"], [KEYS_OFF, "", 7, "REPLACE_WITH_X"]])
def test_the_first_real_key_is_used(env, before):
    _write_secrets(env, [*before, "real-key-for-tests", "second-key"])
    _run(env)
    assert _token_in(env.proxy) == "real-key-for-tests"


@pytest.mark.parametrize("bad", ["a-long-random-phrase-of-your-own", "hidden-part\nother-part"])
@pytest.mark.parametrize("where", ["secrets.json", "IndigoSecrets.py"])
def test_a_key_that_cannot_be_used_is_named_by_place_and_never_shown(env, bad, where):
    if where == "secrets.json":
        _write_secrets(env, [bad])
        _run(env)
    else:
        _run(env, fallback=bad)
    said = env.rec.text()
    assert where in env.rec.text("ERROR")
    for part in bad.split("\n"):
        assert part not in said
    assert _token_in(env.proxy) != bad


@pytest.mark.parametrize("text", ['{"key": "x"}', '"just-a-key"', "null", "", "[not json", "7"])
def test_a_file_that_is_not_a_list_of_keys_keeps_the_key_in_use(env, text):
    _write_secrets(env, ["real-key-for-tests"])
    _run(env)
    path = _secrets_text(env, text)
    _run(env, fallback="another-key")
    assert _token_in(env.proxy) == "real-key-for-tests"
    warned = env.rec.text("WARNING")
    assert str(path) in warned and "REPLACE_WITH_A_LONG_RANDOM_KEY" in warned
    assert "just-a-key" not in env.rec.text()


@pytest.mark.parametrize("bad", ["a-long-random-phrase-of-your-own", "odd\nkey"])
def test_a_bad_key_is_one_error_and_no_word_of_making_a_file(env, bad):
    _write_secrets(env, [bad])
    _run(env)
    errors = [m for lv, m in env.rec.records if lv == "ERROR"]
    assert len(errors) == 1 and "Key 1 in" in errors[0], errors


@pytest.mark.parametrize("listed", [[], ["", 7]])
def test_a_file_with_no_key_in_it_is_not_to_be_made_again(env, listed):
    _write_secrets(env, listed)
    _run(env)
    (said,) = [m for lv, m in env.rec.records if lv == "ERROR"]
    assert "is there but gives no key" in said and "Make a plain text file" not in said


def test_a_bad_key_is_numbered_by_its_place_in_the_file(env):
    _write_secrets(env, ["", 7, KEYS_OFF, "REPLACE_WITH_X"])
    _run(env)
    assert "Key 4 in Indigo's secrets.json" in env.rec.text("ERROR")


def test_an_example_key_behind_a_good_one_is_warned_about(env):
    """Indigo accepts every key in the list, not the first alone."""
    _write_secrets(env, ["real-key-for-tests", "a-long-random-phrase-of-your-own", "odd\nkey"])
    _run(env)
    (said,) = [m for lv, m in env.rec.records if lv == "ERROR"]
    assert "Key 2 in" in said and _token_in(env.proxy) == "real-key-for-tests"


def test_an_example_key_already_in_the_script_is_not_kept(env):
    _write_secrets(env, ["real-key-for-tests"])
    _run(env)
    env.proxy.write_text(env.proxy.read_text().replace(
        "real-key-for-tests", "a-long-random-phrase-of-your-own"))
    (env.install / "Preferences" / "secrets.json").unlink()
    _run(env)
    assert _token_in(env.proxy) == client_setup.PLACEHOLDER_TOKEN


@pytest.mark.parametrize("example", ["a-long-random-phrase-of-your-own",
                                     "REPLACE_WITH_A_LONG_RANDOM_KEY"])
def test_a_start_does_not_cut_off_a_claude_that_signs_in_with_the_example(env, example):
    """3.15.0 set Claude up with it, and Indigo takes it, so it goes on until
    the owner changes it. A Mac that has no script yet is not set up with it."""
    _write_secrets(env, [example])
    _run(env)
    assert _token_in(env.proxy) == client_setup.PLACEHOLDER_TOKEN
    env.proxy.write_text(env.proxy.read_text().replace(client_setup.PLACEHOLDER_TOKEN, example))
    env.rec.records.clear()
    _run(env)
    assert _token_in(env.proxy) == example
    (said,) = [m for lv, m in env.rec.records if lv == "ERROR"]
    assert "already goes on doing so" in said and "put a random key in its place" in said
    _write_secrets(env, [example, "real-key-for-tests"])
    _run(env)
    assert _token_in(env.proxy) == "real-key-for-tests"


def test_a_file_broken_while_it_is_edited_does_not_take_the_example_away(env):
    """The key came from that file, and it may well be in it still."""
    example = "a-long-random-phrase-of-your-own"
    _write_secrets(env, [example])
    _run(env)
    env.proxy.write_text(env.proxy.read_text().replace(client_setup.PLACEHOLDER_TOKEN, example))
    _secrets_text(env, f'["{example}", ')
    _run(env)
    assert _token_in(env.proxy) == example


def test_the_words_put_in_where_there_is_no_key_are_never_kept_as_one(env):
    _write_secrets(env, ["REPLACE_WITH_A_LONG_RANDOM_KEY"])
    for _ in range(2):
        carries = client_setup.deploy_proxy(str(env.bundle), str(env.install), "", env.log)
        assert _token_in(env.proxy) == client_setup.PLACEHOLDER_TOKEN and carries is False


def test_with_no_key_the_message_says_where_and_what(env):
    _run(env)
    said = env.rec.text("ERROR")
    assert str(env.install / "Preferences" / "secrets.json") in said
    assert '["REPLACE_WITH_A_LONG_RANDOM_KEY"]' in said and client_setup.GUIDE_URL in said


def test_the_guides_example_is_not_taken_as_a_key(env):
    """What the message shows must not work if pasted as it stands."""
    said_example = json.loads(re.search(r'\["REPLACE[^\]]*\]', client_setup.SECRETS_SHAPE)[0])
    _write_secrets(env, said_example)
    _run(env)
    assert said_example[0] not in _token_in(env.proxy)


# ── ~/.mcp.json is its owner's ───────────────────────────────────────────────

def test_fields_the_owner_added_are_kept(env):
    mine = {"mcpServers": {"other": {"command": "x"}, "indigo-mcp": {
        "command": "/opt/python3", "args": ["-X", "utf8", "/old/place/indigo_mcp_proxy.py"],
        "env": {"A": "b"}, "timeout": 900}},
        "extra": 1}
    path = env.home / ".mcp.json"
    path.write_text(json.dumps(mine))
    _write_secrets(env, ["real-key-for-tests"])
    _run(env)
    now = json.loads(path.read_text())
    assert now["extra"] == 1 and now["mcpServers"]["other"] == {"command": "x"}
    assert _entry(env) == {"command": "/opt/python3", "args": ["-X", "utf8", str(env.proxy)],
                           "env": {"A": "b"}, "timeout": 900}
    before = path.read_text()
    _run(env)
    assert path.read_text() == before


def test_changing_to_http_and_back_keeps_the_owners_fields(env):
    _write_secrets(env, ["real-key-for-tests"])
    _run(env)
    path = env.home / ".mcp.json"
    data = json.loads(path.read_text())
    data["mcpServers"]["indigo-mcp"]["timeout"] = 900
    path.write_text(json.dumps(data))
    _set_up(env, transport=client_setup.TRANSPORT_HTTP)
    over_http = _entry(env)
    assert over_http["type"] == "http" and over_http["timeout"] == 900 and "url" in over_http
    assert "command" not in over_http and "args" not in over_http
    _set_up(env)
    back = _entry(env)
    assert back["timeout"] == 900 and str(env.proxy) in back["args"]
    assert not {"url", "headersHelper", "type"} & set(back)


def test_an_entry_the_owner_took_out_stays_out_until_they_ask(env):
    _write_secrets(env, ["real-key-for-tests"])
    noted = []
    once = client_setup.Once(False, lambda *kept: noted.append(kept))
    assert "~/.mcp.json" in _set_up(env, once) and noted == [(True, False)]
    path = env.home / ".mcp.json"
    path.write_text('{"mcpServers": {}}')
    env.rec.records.clear()
    assert _set_up(env, once) == [] and _entry(env) is None
    # Said once, and not again after a restart.
    assert "taken out" in env.rec.text("INFO") and noted[-1] == (True, True)
    env.rec.records.clear()
    assert _set_up(env, client_setup.Once(True, told=True)) == []
    assert env.rec.text("INFO") == "" and _entry(env) is None
    assert "~/.mcp.json" in _set_up(env, client_setup.Once(True), start_afresh=True)
    assert _entry(env) is not None


def _wipe(path):
    path.unlink()


def _empty(path):
    path.write_text("")


def _as_the_warning_says(path):
    field = "mcpServers" if path.name == ".mcp.json" else "enabledMcpjsonServers"
    path.write_text(json.dumps({field: {} if field == "mcpServers" else []}))


@pytest.mark.parametrize("name", [".mcp.json", ".claude/settings.json"])
@pytest.mark.parametrize("steps", [[_wipe], [_empty, _wipe], [_empty, _as_the_warning_says]],
                         ids=["gone, or a new Mac", "empty then deleted", "empty then put right"])
def test_an_entry_lost_with_its_file_is_put_in_again(env, name, steps):
    """The warning about an odd file says to put it right or delete it."""
    _write_secrets(env, ["real-key-for-tests"])
    once, path = client_setup.Once(), env.home / name
    _set_up(env, once)
    before = path.read_text()
    for step in steps:
        step(path)
        changed = _set_up(env, once)
    assert changed == ["~/" + name] and json.loads(path.read_text()) == json.loads(before)
    assert _set_up(env, once) == []


def test_a_file_that_could_not_be_read_for_a_while_changes_nothing(env, monkeypatch):
    """Nobody saw what was in it, so an entry taken out still was."""
    _write_secrets(env, ["real-key-for-tests"])
    once, path = client_setup.Once(True), env.home / ".mcp.json"
    path.write_text('{"mcpServers": {}}')
    real = client_setup.Path.read_text

    def _refuse(self, *a, **k):
        if self.name == ".mcp.json":
            raise PermissionError(13, "Permission denied")
        return real(self, *a, **k)

    with monkeypatch.context() as m:
        m.setattr(client_setup.Path, "read_text", _refuse)
        _set_up(env, once)
    assert "Permission denied" in env.rec.text("WARNING") and once.was_done
    _set_up(env, once)
    assert _entry(env) is None


def test_ticking_the_box_again_brings_both_entries_back(env):
    _write_secrets(env, ["real-key-for-tests"])
    once, settings = client_setup.Once(), env.home / ".claude" / "settings.json"
    _set_up(env, once)
    (env.home / ".mcp.json").write_text('{"mcpServers": {}}')
    settings.write_text('{"enabledMcpjsonServers": []}')
    assert _set_up(env, once) == []
    assert _set_up(env, once, start_afresh=True) == ["~/.mcp.json", "~/.claude/settings.json"]
    assert _entry(env) and json.loads(settings.read_text())["enabledMcpjsonServers"]


def test_a_file_saved_with_a_byte_order_mark_is_read(env):
    _write_secrets(env, ["real-key-for-tests"])
    path = env.home / ".mcp.json"
    path.write_bytes(b'\xef\xbb\xbf{"mcpServers": {"other": {"command": "x"}}}')
    assert "~/.mcp.json" in _set_up(env)
    assert set(json.loads(path.read_text())["mcpServers"]) == {"other", "indigo-mcp"}


def test_the_owners_own_type_stdio_is_kept(env):
    _write_secrets(env, ["real-key-for-tests"])
    path = env.home / ".mcp.json"
    path.write_text(json.dumps({"mcpServers": {"indigo-mcp": {
        "type": "stdio", "command": "python3", "args": ["/old/indigo_mcp_proxy.py"]}}}))
    _set_up(env)
    assert _entry(env) == {"type": "stdio", "command": "python3", "args": [str(env.proxy)]}


def test_an_entry_found_there_counts_as_put_in(env):
    _write_secrets(env, ["real-key-for-tests"])
    _run(env)
    once = client_setup.Once()
    _set_up(env, once)
    assert once.was_done


@pytest.mark.parametrize("name,field", [(".mcp.json", "mcpServers"),
                                        (".claude/settings.json", "enabledMcpjsonServers")])
@pytest.mark.parametrize("text", ["", "  \n", "null", "[]", "7", '"x"', "{bad", '{"%s": 7}',
                                  '{"%s": null}', b"\xff\xfe{", "[" * 200000])
def test_an_odd_file_is_named_and_never_overwritten(env, name, field, text):
    raw = text if isinstance(text, bytes) else text.replace("%s", field).encode()
    path = env.home / name
    path.parent.mkdir(exist_ok=True)
    path.write_bytes(raw)
    _write_secrets(env, ["real-key-for-tests"])
    _run(env)
    assert path.read_bytes() == raw
    warned = [m for lv, m in env.rec.records if lv == "WARNING" and "~/" + name in m]
    assert len(warned) == 1 and field in warned[0], env.rec.records


def test_the_deployed_copy_carries_the_plugins_version(env):
    _write_secrets(env, ["real-key-for-tests"])
    _set_up(env, plugin_version="3.99.1")
    assert re.search(r'^PROXY_VERSION\s*= "3\.99\.1"$', env.proxy.read_text(), re.M)


def test_http_over_https_on_this_mac_is_warned_about_once(env):
    _write_secrets(env, ["real-key-for-tests"])
    how = {"transport": client_setup.TRANSPORT_HTTP, "web_server_url": "https://localhost:8176"}
    _set_up(env, **how)
    assert "certificate" in env.rec.text("WARNING")
    env.rec.records.clear()
    _set_up(env, **how)
    assert env.rec.text("WARNING") == ""


def test_another_macs_https_address_is_not_warned_about(env):
    """Its certificate can name it: only localhost never matches."""
    _write_secrets(env, ["real-key-for-tests"])
    _set_up(env, transport=client_setup.TRANSPORT_HTTP, web_server_url="https://192.0.2.5:8176")
    assert "url" in _entry(env) and "certificate" not in env.rec.text("WARNING")


# ── The guide ────────────────────────────────────────────────────────────────

def _command():
    with open(os.path.join(DOCS, "getting-started.md"), encoding="utf-8") as f:
        return next(line.strip() for line in f if "openssl" in line)


@pytest.mark.parametrize("shell", ["bash", "zsh"])
def test_the_guides_command_writes_a_random_key_once(tmp_path, shell):
    if not shutil.which(shell) or not shutil.which("openssl"):
        pytest.skip(f"no {shell} or openssl here")
    target = tmp_path / "Pre ferences" / "secrets.json"
    target.parent.mkdir()
    command = re.sub(r'"/Library[^"]*secrets\.json"', f'"{target}"', _command())
    assert str(target) in command
    assert subprocess.run([shell, "-c", command], timeout=20).returncode == 0
    keys = json.loads(target.read_text())
    assert len(keys) == 1 and re.fullmatch(r"[0-9a-f]{64}", keys[0])
    assert os.stat(target).st_mode & 0o777 == 0o600
    assert client_setup.usable_key(keys[0], "x", logging.getLogger("none"))
    again = subprocess.run([shell, "-c", command], timeout=20, capture_output=True)
    assert again.returncode != 0 and json.loads(target.read_text()) == keys


def test_the_guide_says_how_to_replace_an_example_key():
    with open(os.path.join(DOCS, "getting-started.md"), encoding="utf-8") as f:
        assert "make a new key with `openssl rand -hex 32`" in f.read()


def test_the_guide_holds_no_key_to_copy():
    for name in os.listdir(DOCS):
        if name.endswith(".md") and name != "changelog.md":
            with open(os.path.join(DOCS, name), encoding="utf-8") as f:
                assert "a-long-random-phrase" not in f.read(), name


def test_every_place_the_delete_setting_is_described_says_what_it_leaves_out():
    places = [os.path.join(DOCS, n) for n in ("configuration.md", "how-it-works.md", "security.md")]
    for path in [*places, os.path.join(SERVER_PLUGIN, "PluginConfig.xml")]:
        with open(path, encoding="utf-8") as f:
            text = " ".join(f.read().split())
        assert "overs the" in text or "covers those" in text, path
        assert "run Python" in text and "menu item" in text and "with admin can" in text.replace("**", ""), path
