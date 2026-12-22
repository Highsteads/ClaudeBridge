#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_webhook_allowlist_entries.py
# Description: An allow-list entry nothing can match is named where it is typed,
#              in the log and in the refusal; one spelling of a host is used
#              everywhere; and a name that turns private holds its messages.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import socket

import pytest

from conftest import load_plugin_module
from mcp_server.security import egress_guard
from mcp_server.security.egress_guard import (Allowlist, EgressDenied, EgressMoved, normal_host,
                                              vet_url)
from mcp_server.tools.webhooks.webhook_handler import WebhookHandler
from mcp_server.webhooks import webhook_dispatcher as wd
from mcp_server.webhooks.subscription_manager import SubscriptionManager
from webhook_rig import Rig


@pytest.fixture
def dns(monkeypatch):
    table = {}

    def look_up(host, port, *a, **kw):
        if host not in table:
            raise socket.gaierror("not known")
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port)) for ip in table[host]]
    monkeypatch.setattr(egress_guard.socket, "getaddrinfo", look_up)
    return table


# ── what is not usable is named ──────────────────────────────────────────────

@pytest.mark.parametrize("entry, instead", [
    ("https://hooks.example.com/services/T0/KEY123", "write hooks.example.com"),
    ("hooks.example.com/", "write hooks.example.com"),
    ("hooks.example.com:8443", "write hooks.example.com"),
    ("http://192.168.1.50:9001/hook", "write 192.168.1.50/32"),
    ("192.168.1.50/40", "write 192.168.1.50/32"),
    ("192.168.1.300", "such as"),
    ("192.168.1.*", "such as"),
    ("*.1.2.3.4", "such as"),
    ("me:KEY123@example.com", "write example.com"),
    ("hooks.example.com?token=KEY123", "write hooks.example.com"),
    ("hooks.example.com#KEY123", "write hooks.example.com"),
    ("hooks.example.com:8443?a=1/KEY123", "write hooks.example.com"),
    ("me:KEY123/x@example.com", "is not a host name"),
    ("two words", "such as"),
])
def test_an_entry_that_cannot_match_is_named_with_the_right_form(entry, instead):
    allow = Allowlist.from_entries([entry, "ok.example.com"])
    assert allow.usable() == 1 and len(allow.rejected) == 1
    assert instead in allow.rejected[0] and "KEY123" not in allow.rejected[0]


@pytest.mark.parametrize("entry, shown", [
    ("hooks.example.com?token=KEY", "'hooks.example.com?***'"),
    ("hooks.example.com#KEY", "'hooks.example.com#***'"),
    ("hooks.example.com/KEY?a=b", "'hooks.example.com/***'"),
    ("hooks.example.com/1234567890", "'hooks.example.com/***'"),
    ("hooks.example.com/", "'hooks.example.com/'"),
    ("me:KEY@example.com", "'***@example.com'"),
    ("192.168.1.50/40", "'192.168.1.50/40'"),
])
def test_what_is_cut_from_an_entry_is_shown_as_cut(entry, shown):
    (why,) = Allowlist.from_entries([entry]).rejected
    assert why.startswith(shown + " is not a host name")


@pytest.mark.parametrize("entry", [
    "hooks.example.com", "*.example.com", "Hooks.Example.com.", "203.0.113.5", "192.168.1.0/24",
    "[2001:db8::1]", "fd00::/8", "nas", "my_host.local", "b\u00fccher.example", "xn--bcher-kva.example"])
def test_every_right_form_is_taken(entry):
    allow = Allowlist.from_entries([entry], [entry])
    assert allow.rejected == [] and allow.usable() == 1


def _create(entries, http=(), url="https://hooks.example.com/x"):
    allow = Allowlist.from_entries(entries, http)
    handler = WebhookHandler(SubscriptionManager(), allowlist_provider=lambda: allow,
                             enabled_provider=lambda: True)
    return handler.create_subscription(webhook_url=url, entity_type="device",
                                       conditions={"any_change": True})


def test_the_refusal_names_the_entry_that_was_not_used(dns):
    dns["hooks.example.com"] = ["93.184.216.34"]
    for entries in (["https://hooks.example.com/KEY123"],
                    ["https://hooks.example.com/KEY123", "other.example.com"]):
        reply = _create(entries)
        assert reply["success"] is False
        assert "write hooks.example.com" in reply["error"] and "KEY123" not in reply["error"]


def test_a_refusal_names_the_settings_as_the_dialog_does(dns):
    error = _create(["8.8.8.8"], url="http://127.0.0.1:9001/")["error"]
    assert "add 127.0.0.1 to Plain-HTTP allow-list in Plugins > Claude Bridge > Configure" in error
    error = _create(["8.8.8.8"], ["127.0.0.1"], url="http://127.0.0.1:9001/")["error"]
    assert "add 127.0.0.1/32 to Egress allow-list in Plugins > Claude Bridge > Configure" in error
    assert _create(["127.0.0.1/32"], ["127.0.0.1"], url="http://127.0.0.1:9001/")["success"]
    error = _create(["8.8.8.8"], url="https://[::1]/")["error"]
    assert "add ::1/128 to Egress allow-list" in error


# ── the settings dialog ──────────────────────────────────────────────────────

def _save(**fields):
    module = load_plugin_module()
    plugin = module.Plugin.__new__(module.Plugin)
    ok, _, errors = plugin.validatePrefsConfigUi(fields)
    return ok, dict(errors)


@pytest.mark.parametrize("on", [True, "true"])
def test_a_save_with_a_useless_entry_is_refused(on):
    ok, errors = _save(webhooks_enabled=on, webhook_allowlist="ok.example.com, https://a.example/b",
                       webhook_http_allowlist="192.168.1.50:80")
    assert ok is False
    assert "write a.example" in errors["webhook_allowlist"]
    assert "write 192.168.1.50/32" in errors["webhook_http_allowlist"]
    ok, errors = _save(webhooks_enabled=on, webhook_allowlist="ok.example.com\n192.168.1.50/32",
                       webhook_http_allowlist="")
    assert ok is True and errors == {}


@pytest.mark.parametrize("off", [False, "false", None])
def test_with_webhooks_off_an_old_mistake_does_not_stop_other_settings(off):
    assert _save(webhooks_enabled=off, webhook_allowlist="https://a.example/b")[0] is True


# ── plain http ───────────────────────────────────────────────────────────────

def test_the_plain_http_list_takes_the_same_forms(dns):
    dns["a.example.com"] = ["93.184.216.34"]
    dns["home.example"] = ["192.168.1.50"]
    allow = Allowlist.from_entries(["*.example.com", "home.example", "192.168.1.50/32"],
                                   ["*.example.com", "192.168.1.50/32"])
    assert vet_url("http://a.example.com/", allow)
    assert vet_url("http://192.168.1.50/", allow)
    with pytest.raises(EgressDenied, match="plain http"):      # a range is for addresses only
        vet_url("http://home.example/", allow)
    with pytest.raises(EgressDenied, match="plain http"):
        vet_url("http://192.168.1.51/", allow)


# ── one spelling of a host ───────────────────────────────────────────────────

LETTERS, IN_DNS = "b\u00fccher.example", "xn--bcher-kva.example"


@pytest.mark.parametrize("listed", [LETTERS, IN_DNS, "B\u00dcCHER.example."])
@pytest.mark.parametrize("url", [f"https://{LETTERS}/h", f"https://{IN_DNS}./h"])
def test_a_name_in_other_letters_is_the_same_name_everywhere(dns, monkeypatch, listed, url):
    dns[IN_DNS] = ["93.184.216.34"]
    assert vet_url(url, Allowlist.from_entries([listed]))
    assert wd.host_header(url) == IN_DNS
    asked = {}

    class Context:
        def wrap_socket(self, sock, server_hostname):
            asked["name"] = server_hostname
            raise OSError("far enough")
    monkeypatch.setattr(wd.ssl, "create_default_context", Context)
    d = wd.WebhookDispatcher(allowlist_provider=lambda: None)
    monkeypatch.setattr(d, "_connect", lambda *a: socket.socket())
    with pytest.raises(wd.NotSent, match="far enough"):
        d._post_pinned(url, ["192.0.2.1"], {}, b"{}", True)
    assert asked["name"] == IN_DNS


def test_an_address_in_wide_digits_is_still_an_address():
    assert normal_host("\uff11\uff12\uff17.0.0.1") == "127.0.0.1"
    with pytest.raises(EgressDenied):
        vet_url("https://\uff11\uff12\uff17.0.0.1/", Allowlist.from_entries(["127.0.0.1"]))


# ── a router's outage page ───────────────────────────────────────────────────

ALLOW = Allowlist.from_entries(["leak.example"])


def test_a_new_webhook_on_a_private_name_is_refused(dns):
    dns["leak.example"] = ["192.168.1.1"]
    with pytest.raises(EgressDenied) as caught:
        vet_url("https://leak.example/", ALLOW)
    assert not isinstance(caught.value, EgressMoved)


def test_a_private_address_written_as_one_is_refused_however_old_the_webhook(dns):
    with pytest.raises(EgressDenied) as caught:
        vet_url("https://192.168.1.1/", ALLOW, made_before=True)
    assert not isinstance(caught.value, EgressMoved)


@pytest.mark.parametrize("now", [["192.168.1.1"], ["93.184.216.34", "10.0.0.1"], ["127.0.0.1"]])
def test_a_name_that_turns_private_holds_the_message_until_it_is_back(dns, monkeypatch, now):
    rig = Rig(monkeypatch)
    monkeypatch.setattr(wd, "vet_url", vet_url)
    rig.dispatcher._allowlist_provider = lambda: ALLOW
    sub = rig.webhook("leak.example")          # made in an earlier run: nothing is remembered
    dns["leak.example"] = now
    for i in range(6):
        rig.fire(sub, f"e{i}")
    rig.run(3600)
    assert rig.sent == [] and sub.waiting and sub.held == 6
    assert "a private or reserved address, so nothing was sent" in sub.to_dict()["state"]
    assert "could not be looked up" not in sub.to_dict()["state"]     # it was: that is the news
    dns["leak.example"] = ["93.184.216.34"]
    rig.run(1000)
    assert [name for _, name in rig.taken] == [f"e{i}" for i in range(6)] and sub.enabled
