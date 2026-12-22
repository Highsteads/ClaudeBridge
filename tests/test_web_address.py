#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_web_address.py
# Description: With a Reflector set up, Indigo's getWebServerURL() answers with
#              the Reflector's address. These follow that answer to everywhere
#              the plugin used to take it as this Mac's: the proxy, ~/.mcp.json,
#              the menu, the start-up address and server_info.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
import logging
import sys
from types import SimpleNamespace

import pytest

import test_client_setup as _cs
from conftest import load_plugin_module
from mcp_server import client_setup
from mcp_server.common import web_address
from mcp_server.security import origin_guard
from test_client_setup import _token_in, _write_secrets
from test_plugin_lifecycle import _bare

env = _cs.env          # the fixture, shared

MCP_PATH  = "/message/com.clives.indigoplugin.claudebridge/mcp/"
REFLECTOR = "https://myhouse.indigodomo.net"
SETTINGS  = "Indigo Server Settings.indiPref"
HASH      = "5f4dcc3b5aa765d61d8327deb882cf99"


def _settings_file(install, port="8176", https="false", override=""):
    prefs = install / "Preferences"
    prefs.mkdir(parents=True, exist_ok=True)
    extra = f'<OverrideHttpPortNum type="integer">{override}</OverrideHttpPortNum>' if override else ""
    (prefs / SETTINGS).write_text(
        '<?xml version="1.0" encoding="UTF-8"?>\n<ServerSettings type="dict">'
        f'<AdminWebHash type="string">{HASH}</AdminWebHash>'
        f'<DefaultHttpPortNum type="string">{port}</DefaultHttpPortNum>{extra}'
        f'<EnableHttpsScheme type="string">true</EnableHttpsScheme>'
        f'<EnableHttpsScheme2 type="bool">{https}</EnableHttpsScheme2>'
        '</ServerSettings>', encoding="utf-8")


def _indigo(monkeypatch, install, url=REFLECTOR, reflector=REFLECTOR + "/"):
    logged = []
    monkeypatch.setattr(sys.modules["indigo"], "server", SimpleNamespace(
        getWebServerURL=lambda: url, getReflectorURL=lambda: reflector, version="2025.2.0",
        getInstallFolderPath=lambda: str(install), log=lambda text, **k: logged.append(text)))
    return logged


def _plugin(monkeypatch, prefs=None):
    p = _bare(load_plugin_module())
    p.logger = logging.getLogger("test-web-address")
    p.pluginPrefs = prefs or {}
    return p


def _configure(env, monkeypatch, transport="script"):
    """Claude Code set-up as a plugin start does it, into the temporary home."""
    p = _plugin(monkeypatch, {"claude_code_transport": transport})
    monkeypatch.chdir(env.bundle)
    monkeypatch.setenv("HOME", str(env.home))
    p._configure_claude_code()
    return json.loads((env.home / ".mcp.json").read_text())["mcpServers"]["indigo-mcp"]


def _proxy_line(env, name):
    for line in env.proxy.read_text(encoding="utf-8").splitlines():
        if line.startswith(name) and "=" in line:
            return line.split("=", 1)[1].split("#")[0].strip().strip("\"'")
    raise AssertionError(name)


# ── Claude Code set-up ───────────────────────────────────────────────────────

@pytest.mark.parametrize("url,reflector", [
    (REFLECTOR, REFLECTOR + "/"),
    (REFLECTOR, None),                                          # known by its domain
    ("https://home.example.com", "https://HOME.example.com/"),  # or by Indigo's own word
])
def test_the_proxy_is_never_pointed_at_the_reflector(env, monkeypatch, url, reflector):
    _write_secrets(env, ["a-local-key"])
    _settings_file(env.install, port="9001")
    _indigo(monkeypatch, env.install, url, reflector)
    entry = _configure(env, monkeypatch)
    assert entry == {"command": "python3", "args": [str(env.proxy)]}
    assert (_proxy_line(env, "INDIGO_SCHEME"), _proxy_line(env, "INDIGO_HOST"),
            _proxy_line(env, "INDIGO_PORT")) == ("http", "localhost", "9001")


def test_a_direct_entry_is_local_and_an_old_reflector_one_is_put_right(env, monkeypatch):
    _write_secrets(env, ["a-local-key"])
    _settings_file(env.install)
    _indigo(monkeypatch, env.install)
    wrong = client_setup.mcp_entry(env.proxy, "http", "http://localhost:8176")
    wrong["url"] = REFLECTOR + MCP_PATH
    (env.home / ".mcp.json").write_text(json.dumps({"mcpServers": {"indigo-mcp": wrong}}))
    assert _configure(env, monkeypatch, "http")["url"] == f"http://localhost:8176{MCP_PATH}"


@pytest.mark.parametrize("transport", ["script", "http"])
def test_an_old_entry_for_a_reflector_with_a_name_of_its_own_is_put_right(env, monkeypatch,
                                                                         transport):
    """Only Indigo can say that this name is the Reflector's."""
    _write_secrets(env, ["a-local-key"])
    _settings_file(env.install)
    own_name = "https://home.example.com"
    _indigo(monkeypatch, env.install, own_name, own_name + "/")
    wrong = {**client_setup.mcp_entry(env.proxy, "http", "http://localhost:8176"),
             "url": own_name + MCP_PATH}
    (env.home / ".mcp.json").write_text(json.dumps({"mcpServers": {"indigo-mcp": wrong}}))
    entry = _configure(env, monkeypatch, transport)
    assert own_name not in json.dumps(entry)
    assert entry.get("url", "http://localhost:8176" + MCP_PATH) == f"http://localhost:8176{MCP_PATH}"


def test_the_set_up_itself_refuses_a_reflector_address():
    """Whatever address it is handed."""
    assert client_setup.web_server_target(REFLECTOR) == client_setup.DEFAULT_TARGET


def test_an_entry_for_the_web_server_itself_is_the_plugins_own():
    """Indigo may give an address this Mac does not know as its own name."""
    entry = {"type": "http", "url": "http://indigo.example.com:8176" + MCP_PATH,
             "headersHelper": "python3 '/x/indigo_mcp_proxy.py' --headers"}
    assert not client_setup.points_elsewhere(entry, "http://indigo.example.com:8176")
    assert client_setup.points_elsewhere(entry, "http://localhost:8176")


@pytest.mark.parametrize("own", [
    {"command": "npx", "args": ["-y", "mcp-remote", "https://203.0.113.9:8176/x/"]},
    {"command": "npx", "args": ["-y", "mcp-remote", REFLECTOR + MCP_PATH, "--header", "k"]},
    {"type": "http", "url": "http://203.0.113.9:8176" + MCP_PATH},
    {"type": "http", "url": "http://localhost:8176" + MCP_PATH, "headers": {"X-Mine": "1"}},
    {"type": "http", "url": "http://203.0.113.9:8176" + MCP_PATH,
     "headersHelper": "python3 '/x/indigo_mcp_proxy.py' --headers"},
])
@pytest.mark.parametrize("transport", ["script", "http"])
def test_an_entry_its_owner_pointed_elsewhere_is_left_alone(env, monkeypatch, own, transport):
    _write_secrets(env, ["a-local-key"])
    _indigo(monkeypatch, env.install, "http://localhost:8176", None)
    (env.home / ".mcp.json").write_text(json.dumps({"mcpServers": {"indigo-mcp": own}}))
    assert _configure(env, monkeypatch, transport) == own


@pytest.mark.parametrize("junk", [None, {}, [], "x", {"command": "python3", "args": ["/old/indigo_mcp_proxy.py"]}])
def test_an_entry_of_the_plugins_own_is_still_kept_up_to_date(env, monkeypatch, junk):
    _write_secrets(env, ["a-local-key"])
    _indigo(monkeypatch, env.install, "http://localhost:8176", None)
    (env.home / ".mcp.json").write_text(json.dumps({"mcpServers": {"indigo-mcp": junk}}))
    assert _configure(env, monkeypatch) == {"command": "python3", "args": [str(env.proxy)]}


# ── the settings file ────────────────────────────────────────────────────────

def _local(monkeypatch, install, **kw):
    from mcp_server.common import web_address
    _indigo(monkeypatch, install, **kw)
    monkeypatch.setattr(web_address.socket, "gethostname", lambda: "Indigo-Mac")
    return web_address.local_web_server()


def test_the_port_and_scheme_come_from_indigos_settings(monkeypatch, tmp_path):
    _settings_file(tmp_path, port="8176", override="9443", https="true")
    assert _local(monkeypatch, tmp_path) == ("https://Indigo-Mac.local:9443", "settings")
    _settings_file(tmp_path, port="8200")            # the older https setting does not count
    assert _local(monkeypatch, tmp_path) == ("http://localhost:8200", "settings")
    _settings_file(tmp_path, port="8200", override="0")
    assert _local(monkeypatch, tmp_path) == ("http://localhost:8200", "settings")


@pytest.mark.parametrize("text", [None, "", "<broken", "<ServerSettings/>",
                                  "<ServerSettings><DefaultHttpPortNum>x</DefaultHttpPortNum></ServerSettings>",
                                  "<ServerSettings><DefaultHttpPortNum>99999</DefaultHttpPortNum></ServerSettings>"])
def test_unreadable_settings_mean_the_usual_address(monkeypatch, tmp_path, text):
    (tmp_path / "Preferences").mkdir()
    if text is not None:
        (tmp_path / "Preferences" / SETTINGS).write_text(text)
    assert _local(monkeypatch, tmp_path) == ("http://localhost:8176", "assumed")


def test_nothing_else_is_taken_from_the_settings_file(monkeypatch, tmp_path, caplog):
    from mcp_server.common import web_address
    _settings_file(tmp_path)
    with caplog.at_level(logging.DEBUG):
        found = web_address._read_settings(tmp_path)
    assert set(found) == {"DefaultHttpPortNum", "EnableHttpsScheme2"}
    assert HASH not in caplog.text


def test_indigos_own_answer_is_used_when_it_is_not_the_reflector(monkeypatch, tmp_path):
    _settings_file(tmp_path, port="9999")
    assert _local(monkeypatch, tmp_path, url="http://indigo-mac.local:8176") == \
        ("http://indigo-mac.local:8176", "indigo")
    # A name that only looks like the Reflector's domain is not one.
    assert _local(monkeypatch, tmp_path, url="http://notindigodomo.net:8176")[1] == "indigo"


# ── the menu, the start-up address and server_info ───────────────────────────

def test_the_menu_prints_only_addresses_that_work(monkeypatch, tmp_path):
    install = tmp_path / "Indigo 2025.2"
    _settings_file(install)
    logged = _indigo(monkeypatch, install)
    p = _plugin(monkeypatch)
    monkeypatch.setattr(p, "_own_addresses", lambda: ["192.0.2.10", "100.64.0.9"], raising=False)
    urls = p._get_mcp_client_urls()
    assert urls[0]["url"] == f"http://localhost:8176{MCP_PATH}"
    assert urls[-1]["url"] == f"{REFLECTOR}{MCP_PATH}"
    assert [u["url"] for u in urls if u["url"].startswith("https")] == [urls[-1]["url"]]
    assert all(":443/" not in u["url"] for u in urls)
    p.show_mcp_client_info_menu()
    lines = [line.strip() for line in "\n".join(logged).splitlines()]
    for u in urls:                                    # each with its own line on when to use it
        assert lines[lines.index(u["url"]) + 1] == u["when"]
    text = "\n".join(lines)
    assert "this Mac" in urls[0]["when"] and "private network" in text and "away from home" in text
    # The simplest entry comes first: the plugin's own script, nothing to install.
    first, _ = json.JSONDecoder().raw_decode(text[text.index("{"):])
    entry = first["mcpServers"]["indigo-mcp"]
    assert entry["command"] == "python3" and entry["args"][0].endswith("Scripts/indigo_mcp_proxy.py")


def test_the_menu_offers_only_addresses_another_machine_could_use(monkeypatch, tmp_path):
    install = tmp_path / "Indigo 2025.2"
    _settings_file(install)
    _indigo(monkeypatch, install)
    monkeypatch.setattr(web_address.socket, "getaddrinfo", lambda *a, **k: [
        (2, 1, 6, "", (ip, 0)) for ip in ("127.0.0.1", "169.254.7.7", "192.0.2.10", "192.0.2.10")])
    p = _plugin(monkeypatch)
    text = json.dumps(p._get_mcp_client_urls())
    assert text.count("//192.0.2.10:8176") == 1
    assert "169.254." not in text and "127.0.0.1" not in text


def test_over_https_the_menu_gives_the_name_on_the_certificate(monkeypatch, tmp_path):
    install = tmp_path / "Indigo 2025.2"
    _settings_file(install, port="9443", https="true")
    logged = _indigo(monkeypatch, install)
    monkeypatch.setattr(web_address.socket, "gethostname", lambda: "indigo-mac")
    p = _plugin(monkeypatch)
    monkeypatch.setattr(p, "_own_addresses", lambda: [], raising=False)
    urls = p._get_mcp_client_urls()
    assert urls[0]["url"] == f"https://indigo-mac.local:9443{MCP_PATH}"
    assert "this Mac" in urls[0]["when"] and "another machine" in urls[0]["when"]
    assert not any("localhost" in u["url"] for u in urls)
    p.show_mcp_client_info_menu()
    assert "ON ANOTHER MACHINE AT HOME" in "\n".join(logged)


def test_without_a_reflector_the_menu_offers_none(monkeypatch, tmp_path):
    install = tmp_path / "Indigo 2025.2"
    logged = _indigo(monkeypatch, install, "http://indigo-mac.local:8176", None)
    p = _plugin(monkeypatch)
    monkeypatch.setattr(p, "_own_addresses", lambda: [], raising=False)
    p.show_mcp_client_info_menu()
    text = "\n".join(logged)
    assert "YOUR_REFLECTOR" not in text and "your-reflector" not in text
    assert "indigodomo.net" not in text and "Set up an Indigo Reflector" in text
    assert "assumed" not in text and "could not say" not in text


def test_an_assumed_address_is_called_one(monkeypatch, tmp_path):
    logged = _indigo(monkeypatch, tmp_path / "Indigo 2025.2")
    p = _plugin(monkeypatch)
    p.show_mcp_client_info_menu()
    assert "Indigo could not say which port" in "\n".join(logged)


def test_server_info_gives_the_local_address(monkeypatch, tmp_path):
    from mcp_server.tools.extended_tools.extended_tools_handler import ExtendedToolsHandler
    install = tmp_path / "Indigo 2025.2"
    _settings_file(install, port="8300")
    _indigo(monkeypatch, install)
    handler = object.__new__(ExtendedToolsHandler)
    monkeypatch.setattr(handler, "log_incoming_request", lambda *a, **k: None, raising=False)
    assert handler.get_web_server_url() == {"success": True, "url": "http://localhost:8300"}
    (install / "Preferences" / SETTINGS).unlink()
    reply = handler.get_web_server_url()
    assert reply["url"] == "http://localhost:8176" and "could not say" in reply["note"]


def test_the_origin_check_still_takes_the_reflector(monkeypatch, tmp_path):
    _indigo(monkeypatch, tmp_path)
    assert origin_guard.origin_allowed(REFLECTOR, origin_guard.discover_own_hosts())


# ── what secrets.json can hold ───────────────────────────────────────────────

def test_the_keys_off_marker_is_never_used_as_a_key(env):
    _write_secrets(env, ["do-not-use-api-keys", "", 7, "a-local-key"])
    _cs._run(env)
    assert _token_in(env.proxy) == "a-local-key"


def test_only_the_marker_says_so_and_no_other_key_is_put_in(env):
    _write_secrets(env, ["do-not-use-api-keys"])
    changed = _cs._run(env, fallback="from-indigosecrets")
    assert "proxy script" not in changed
    text = env.proxy.read_text(encoding="utf-8")
    assert "from-indigosecrets" not in text and "do-not-use-api-keys" not in text
    assert "accept no access key" in env.rec.text("ERROR")
    assert "No bearer token" not in env.rec.text("ERROR")


def test_the_marker_leaves_the_key_already_there_but_claims_nothing(env):
    _write_secrets(env, ["a-local-key"])
    _cs._run(env)
    _write_secrets(env, ["do-not-use-api-keys"])
    source = (env.bundle / "indigo_mcp_proxy.py")
    source.write_text(source.read_text(encoding="utf-8") + "\n# a newer script\n", encoding="utf-8")
    assert "proxy script" not in _cs._run(env, fallback="from-indigosecrets")
    assert _token_in(env.proxy) == "a-local-key"
    assert "accept no access key" in env.rec.text("ERROR")


def test_a_marker_an_earlier_version_deployed_is_replaced(env):
    _write_secrets(env, ["a-local-key"])
    _cs._run(env)
    env.proxy.write_text(env.proxy.read_text(encoding="utf-8").replace(
        "a-local-key", "do-not-use-api-keys"), encoding="utf-8")
    (env.install / "Preferences" / "secrets.json").write_text("[")
    _cs._run(env, fallback="from-indigosecrets")
    assert _token_in(env.proxy) == "from-indigosecrets"


def test_an_unreadable_file_keeps_the_key_that_worked(env):
    _write_secrets(env, ["a-local-key"])
    _cs._run(env)
    (env.install / "Preferences" / "secrets.json").write_text('["a-local-key",')
    _cs._run(env, fallback="an-older-key")
    assert _token_in(env.proxy) == "a-local-key"
    assert "secrets.json could not be read" in env.rec.text("ERROR")


def test_the_marker_is_not_blanked_out_of_replies_as_a_secret(tmp_path):
    from mcp_server.security.secret_redactor import SecretRedactor
    path = tmp_path / "secrets.json"
    path.write_text(json.dumps(["do-not-use-api-keys", "a-local-key"]))
    values = SecretRedactor(iws_secrets_path=str(path)).load()
    assert set(values) == {"a-local-key"}
