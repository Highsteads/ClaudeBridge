#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_docs_names.py
# Description: What the pages name is there. Every tool, argument, menu item,
#              setting and #anchor written in the README, docs/ and
#              CONTRIBUTING.md is looked for in the plugin itself; the example
#              addresses are nobody's; and the pages keep to short sentences.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import ipaddress
import re
import xml.etree.ElementTree as ET
from pathlib import Path

import pytest

from conftest import load_plugin_module
from mcp_server import registry
from test_plugin_lifecycle import _bare

ROOT   = Path(__file__).resolve().parents[1]
DOCS   = ROOT / "docs"
SERVER = ROOT / "Claude Bridge.indigoPlugin" / "Contents" / "Server Plugin"
README = ROOT / "README.md"
OLD_NAMES = DOCS / "upgrading-to-3.md"

# The version history says what was so then, and the two shared README sections
# are held word for word by other tests.
PAGES = [README, ROOT / "CONTRIBUTING.md"] + sorted(
    p for p in DOCS.rglob("*.md") if p.name != "changelog.md")
every_page = pytest.mark.parametrize("path", PAGES, ids=lambda p: p.name)


def _page(path):
    """The page as we wrote it: no history, no closing section, no generated table."""
    text = path.read_text(encoding="utf-8")
    if path == README:
        text = re.sub(r"^## What's new$.*?(?=^## )", "", text, flags=re.S | re.M)
        text = re.sub(r"^## Authors & licence$.*\Z", "", text, flags=re.S | re.M)
    return re.sub(r"<!-- BEGIN TOOL TABLE -->.*<!-- END TOOL TABLE -->", "", text, flags=re.S)


def _prose(path):
    """_page without its code blocks and `code`."""
    text = re.sub(r"^ *```.*?^ *```$", "", _page(path), flags=re.S | re.M)
    return re.sub(r"`[^`\n]*`", "`code`", text)


def _old_names_column(text):
    """The left column of the upgrade table: names that are meant to be gone."""
    return "\n".join(re.sub(r"^\|[^|]*\|", "|", line) for line in text.splitlines())


def _code(path):
    text = _page(path)
    if path == OLD_NAMES:
        text = _old_names_column(text)
    return re.findall(r"`([^`\n]+)`", re.sub(r"^ *```.*?^ *```$", "", text, flags=re.S | re.M))


# ── Tools and their arguments ────────────────────────────────────────────────

_CALL_RE = re.compile(r"^([a-z][a-z0-9_]*)\((.*)\)$")
# Python the pages quote, not tools.
_NOT_TOOLS = {"startup", "getattr", "get", "join", "log"}
USER_PAGES = [p for p in PAGES if p.name != "CONTRIBUTING.md"]   # that one is about the code


def _calls(path):
    """[(name, [argument])] for each `name(a, b=1)` written in a page."""
    out = []
    for piece in _code(path):
        m = _CALL_RE.match(piece)
        if m and m.group(1) not in _NOT_TOOLS:
            inside = re.sub(r"\"[^\"]*\"|'[^']*'|\{[^}]*\}|\[[^\]]*\]", "", m.group(2))
            args = [a.split("=")[0].strip() for a in inside.split(",")]
            out.append((m.group(1), [a for a in args if re.fullmatch(r"[a-z_]+", a)]))
    return out


@pytest.mark.parametrize("path", USER_PAGES, ids=lambda p: p.name)
def test_every_call_names_a_tool_and_arguments_it_takes(path):
    tools = registry.load()
    wrong = []
    for name, args in _calls(path):
        if name not in tools:
            wrong.append(f"{name} is not a tool")
        else:
            wrong += [f"{name} takes no {a}" for a in args if a not in tools[name].properties]
    assert not wrong, wrong


# Another plugin's tools, names made up to show what is hidden, and Python's own.
_NOT_OURS = {"dashboards_get_status", "dashboards_set_camera", "door_code", "key_holder",
             "spare_text", "start_new_thread"}


def _known_words(path):
    """Every word the plugin and its examples use, and for CONTRIBUTING.md the
    tests and their file names too."""
    words = set(_NOT_OURS)
    files = [f for f in SERVER.rglob("*") if f.suffix in (".py", ".xml", ".html", ".json")]
    files += [*(ROOT / "examples").glob("*.*"), *(ROOT / "scripts").glob("*.py")]
    words |= {f.stem for f in files}
    if path.name == "CONTRIBUTING.md":
        tests = list((ROOT / "tests").glob("*.py"))
        files += tests
        words |= {f.stem for f in tests}
    if path == OLD_NAMES:      # and its closing list of what went in 3.0
        words |= set(re.findall(r"`([a-z_]+)`", _page(path).split("## Removed")[1]))
    for f in files:
        words |= set(re.findall(r"[A-Za-z_][A-Za-z0-9_]*", f.read_text(encoding="utf-8")))
    return words


@every_page
def test_every_name_with_an_underscore_is_in_the_plugin(path):
    """A tool, an argument, a field of a reply or a setting, spelt as it is."""
    known = _known_words(path)
    found = {w for piece in _code(path) for w in re.findall(r"\b[a-z][a-z0-9]*(?:_[a-z0-9]+)+\b", piece)}
    assert not found - known, sorted(found - known)


def test_the_tools_named_in_the_upgrade_table_as_gone_are_gone():
    left = [line.split("|")[1] for line in OLD_NAMES.read_text(encoding="utf-8").splitlines()
            if line.startswith("| `")]
    names = {n for cell in left for n in re.findall(r"`([a-z][a-z0-9_]+)`", cell)}
    assert len(names) > 20
    assert not names & set(registry.load())


# ── Menu items and settings ──────────────────────────────────────────────────

def _menu_items():
    return [e.text.strip() for e in ET.parse(SERVER / "MenuItems.xml").iter("Name") if e.text]


@every_page
def test_every_menu_item_named_is_in_the_menu(path):
    """Named in full, or without what the menu puts in brackets after it."""
    short = {re.sub(r"\s*(\(.*\)|\.\.\.)$", "", name) for name in _menu_items()}
    named = re.findall(r"Plugins (?:→|>) Claude Bridge (?:→|>) ([^*`|]+)\*\*", _page(path))
    # Indigo gives every plugin these two.
    wrong = [n for n in named if n.strip() not in short | {"Reload", "Configure"}]
    assert not wrong, wrong


def test_the_menu_page_has_every_item_and_no_other():
    text = _page(DOCS / "plugin-menu.md")
    assert set(re.findall(r"^\| \*\*([^*]+)\*\* \|", text, flags=re.M)) == set(_menu_items())


def _setting_labels():
    out = set()
    for field in ET.parse(SERVER / "PluginConfig.xml").iter("Field"):
        label = field.find("Label")
        if field.get("type") not in ("label", "separator") and label is not None and label.text:
            out.add(label.text.strip().rstrip(":"))
    return out


def test_the_settings_page_has_every_setting_and_no_other():
    text = _page(DOCS / "configuration.md")
    bold = set(re.findall(r"^\| \*\*([^*]+)\*\* \|", text, flags=re.M))
    labels = _setting_labels()
    assert len(labels) > 15
    assert not bold - labels, sorted(bold - labels)
    assert not labels - set(re.findall(r"\*\*([^*]+)\*\*", text)), \
        sorted(labels - set(re.findall(r"\*\*([^*]+)\*\*", text)))


def test_the_connection_printout_says_where_each_entry_works():
    """~/.mcp.json serves the home folder and every folder inside it; only one
    outside needs the line for Claude Code's own list. The guide says the same."""
    plugin = _bare(load_plugin_module())
    plugin._web_server_url = lambda: "http://localhost:8176"
    said = " ".join(" ".join(plugin._claude_code_connection_lines()).split())
    assert "your home folder and any folder inside it" in said
    assert "claude mcp add" in said and "which every folder but" not in said
    assert "any folder inside it" in _page(DOCS / "getting-started.md")


# ── Links to a heading ───────────────────────────────────────────────────────

def _anchors(path):
    """The ids the site gives a page's headings: small letters, spaces as
    hyphens, anything else but letters, digits, hyphens and underscores gone."""
    out = set()
    text = re.sub(r"^ *```.*?^ *```$", "", path.read_text(encoding="utf-8"), flags=re.S | re.M)
    for heading in re.findall(r"^#{1,6}\s+(.+?)\s*$", text, flags=re.M):
        plain = re.sub(r"\[([^\]]*)\]\([^)]*\)", r"\1", heading).replace("`", "").replace("*", "")
        slug = re.sub(r"[^\w\- ]", "", plain.lower()).replace(" ", "-")
        while slug in out:
            slug += "-1"
        out.add(slug)
    return out


def _anchor_links(path):
    for target, anchor in re.findall(r"\]\(([^)\s#]*)#([^)\s]+)\)", _page(path)):
        if not target.startswith("http"):
            yield (path.parent / target).resolve() if target else path, anchor


@every_page
def test_every_link_to_a_heading_finds_it(path):
    wrong = [f"{page.name}#{anchor}" for page, anchor in _anchor_links(path)
             if anchor not in _anchors(page)]
    assert not wrong, wrong


def test_the_plugins_own_messages_point_at_headings_that_exist():
    """A web address in a log line or a reply, whole or built from GUIDE_URL."""
    seen = 0
    for f in SERVER.rglob("*.py"):
        text = f.read_text(encoding="utf-8")
        for page, anchor in re.findall(
                r"highsteads\.github\.io/ClaudeBridge/([a-z0-9-]+)\.html(?:#([a-z0-9-]+))?", text):
            seen += 1
            assert (DOCS / f"{page}.md").is_file(), f"{f.name}: {page}"
            assert not anchor or anchor in _anchors(DOCS / f"{page}.md"), f"{f.name}: #{anchor}"
        for anchor in re.findall(r"\{GUIDE_URL\}#([a-z0-9-]+)", text):
            seen += 1
            assert anchor in _anchors(DOCS / "getting-started.md"), f"{f.name}: #{anchor}"
    assert seen


# ── Addresses and sentences ──────────────────────────────────────────────────

_EXAMPLE_NETS = [ipaddress.ip_network(n) for n in (
    "192.168.1.0/24", "192.0.2.0/24", "198.51.100.0/24", "203.0.113.0/24", "127.0.0.0/8")]
# Whole blocks, named to say what is refused or allowed.
_BLOCKS = {"10.0.0.0", "172.16.0.0", "192.168.0.0", "169.254.0.0", "100.64.0.0", "0.0.0.0",
           "169.254.169.254"}


@every_page
def test_example_addresses_are_nobodys(path):
    text = _page(path)
    found = set(re.findall(r"(?<![\d.])(?:\d{1,3}\.){3}\d{1,3}(?![\d.])", text)) - _BLOCKS
    wrong = [a for a in found if all(int(p) < 256 for p in a.split("."))
             and not any(ipaddress.ip_address(a) in net for net in _EXAMPLE_NETS)]
    assert not wrong, wrong


@every_page
def test_no_sentence_is_joined_by_a_semicolon(path):
    lines = [line.strip()[:90] for line in _prose(path).splitlines()
             if ";" in re.sub(r"&\w+;", "", line)]
    assert not lines, lines
