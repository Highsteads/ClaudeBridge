#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_plugin_check_rules.py
# Description: What plugin_check's xml, html and lint checks report and, as
#              much, what they leave alone. Each test builds a small plugin on
#              disk and calls plugin_check through the real dispatcher.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import shutil
from types import SimpleNamespace

import pytest
from conftest import dispatch_tool

HEADER = ("# Filename:    plugin.py\n# Description: Widgets\n# Author:      A. N. Other\n"
          "# Version:     1.0\n")
PLUGIN = HEADER + """
import indigo


class Plugin(indigo.PluginBase):
    def ping(self, action):
        self.logger.info("pong")
"""


@pytest.fixture
def check(tmp_path, monkeypatch):
    """check("xml", {"Devices.xml": ...}) -> that check's part of the reply."""
    from mcp_server.tools.plugin_dev_tools import plugin_dev_tools_handler as mod
    bundle = tmp_path / "Widgets.indigoPlugin"
    monkeypatch.setattr(mod, "_resolve_installed_bundle", lambda name: str(bundle))
    handler = mod.PluginDevToolsHandler(data_provider=None)

    def run(which, files, folder="Server Plugin"):
        for name, text in files.items():
            path = bundle / "Contents" / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        out = dispatch_tool(tmp_path, "plugin_check",
                            {"plugin_name": "Widgets", "checks": [which]},
                            plugin_dev_tools_handler=handler)
        return out["checks"][which]
    run.mod = mod
    return run


def rules(reply):
    assert reply["success"] is True, reply
    return [f["rule"] for f in reply["findings"]]


def only(reply, rule):
    found = [f for f in reply["findings"] if f["rule"] == rule]
    assert len(found) == 1, reply["findings"]
    return found[0]


def devices(states="", fields="", extra=""):
    return (f'<Devices><Device type="custom" id="widget"><Name>Widget</Name>'
            f'<ConfigUI>{fields}</ConfigUI><States>{states}</States></Device>{extra}</Devices>')


# ── xml ─────────────────────────────────────────────────────────────────────

def test_an_underscore_or_a_hyphen_in_a_state_id_is_fine(check):
    reply = check("xml", {"Devices.xml": devices('<State id="room_temp"/><State id="a-b2"/>')})
    assert reply["findings"] == [] and reply["files_checked"] == ["Devices.xml"]


@pytest.mark.parametrize("bad", ["room.temp", "room temp", "2ndRoom", "_room", "caf\u00e9"])
def test_a_state_id_indigo_cannot_use_is_an_error(check, bad):
    reply = check("xml", {"Devices.xml": devices(f'<State id="{bad}"/>')})
    found = only(reply, "state_id_invalid")
    assert found["severity"] == "error" and bad in found["message"]


def test_a_state_id_is_unique_within_its_device_type_only(check):
    other = '<Device type="custom" id="other"><States><State id="mode"/></States></Device>'
    assert rules(check("xml", {"Devices.xml": devices('<State id="mode"/>', extra=other)})) == []
    reply = check("xml", {"Devices.xml": devices('<State id="mode"/><State id="mode"/>')})
    found = only(reply, "duplicate_state_id")
    assert "'mode'" in found["message"] and "'widget'" in found["message"]


def test_the_reserved_and_the_empty_state_id_are_still_reported(check):
    reply = check("xml", {"Devices.xml": devices('<State id="batteryLevel"/><State/>')})
    assert sorted(rules(reply)) == ["reserved_state_id", "state_id_empty"]


def test_a_field_id_is_unique_within_its_dialog_only(check):
    twice = '<Field id="address" type="textfield"/>' * 2
    once = ('<Device type="custom" id="other"><ConfigUI><Field id="address" type="textfield"/>'
            '</ConfigUI></Device>')
    ok = devices(fields='<Field id="address" type="textfield"/>', extra=once)
    assert rules(check("xml", {"Devices.xml": ok})) == []
    found = only(check("xml", {"Devices.xml": devices(fields=twice)}), "duplicate_field_id")
    assert found["severity"] == "error"
    assert "'address'" in found["message"] and "device type 'widget'" in found["message"]


@pytest.mark.parametrize("fname,text,where", [
    ("PluginConfig.xml", "<PluginConfig>{}</PluginConfig>", "Configure"),
    ("Actions.xml", '<Actions><Action id="go"><ConfigUI>{}</ConfigUI></Action></Actions>', "go"),
    ("Events.xml", '<Events><Event id="hit"><ConfigUI>{}</ConfigUI></Event></Events>', "hit"),
    ("MenuItems.xml", '<MenuItems><MenuItem id="look"><ConfigUI>{}</ConfigUI></MenuItem>'
                      '</MenuItems>', "look"),
])
def test_every_kind_of_dialog_is_read(check, fname, text, where):
    fields = ('<Field id="a" type="checkbox"/><Field id="a" type="checkbox"/>'
              '<Field id="b" type="label" visibleBindingId="gone" visibleBindingValue="1"/>'
              '<Field id="c" type="label" visibleBindingId="a" visibleBindingValue="1"/>')
    reply = check("xml", {fname: text.format(fields)})
    assert sorted(rules(reply)) == ["binding_to_no_field", "duplicate_field_id"]
    assert all(where in f["message"] and f["file"] == fname for f in reply["findings"])
    assert "'gone'" in only(reply, "binding_to_no_field")["message"]


@pytest.mark.parametrize("fname,item", [
    ("Devices.xml", "<Devices>{0}{0}</Devices>"), ("Actions.xml", "<Actions>{0}{0}</Actions>"),
    ("Events.xml", "<Events>{0}{0}</Events>"), ("MenuItems.xml", "<MenuItems>{0}{0}</MenuItems>")])
def test_a_repeated_item_id_is_an_error(check, fname, item):
    tag = {"Devices.xml": "Device", "Actions.xml": "Action", "Events.xml": "Event",
           "MenuItems.xml": "MenuItem"}[fname]
    reply = check("xml", {fname: item.format(f'<{tag} id="same"/>')})
    found = only(reply, "duplicate_id")
    assert found["severity"] == "error" and "'same'" in found["message"]


def test_a_binding_to_a_template_or_a_serial_port_field_is_not_reported(check):
    fields = ('<Template file="shared.xml"/><Field id="port" type="serialport"/>'
              '<Field id="x" type="label" visibleBindingId="fromTemplate"/>'
              '<Field id="y" type="label" visibleBindingId="port_serialConnType"/>')
    files = {"PluginConfig.xml": f"<PluginConfig>{fields}</PluginConfig>",
             "shared.xml": '<Template><Field id="fromTemplate" type="checkbox"/></Template>'}
    assert rules(check("xml", files)) == []
    # Unread, it might hold the field: say that, not that the field is missing.
    assert rules(check("xml", {"shared.xml": "<Template>"})) == ["template_not_read"]


CALLS = ('<Actions><Action id="one"><CallbackMethod>ping</CallbackMethod></Action>'
         '<Action id="two"><CallbackMethod>pong</CallbackMethod><ConfigUI>'
         '<ValidationMethod>checkIt</ValidationMethod>'
         '<Field id="m" type="menu"><List class="self" method="choices"/></Field>'
         '<Field id="d" type="menu"><List class="indigo.devices" filter="self"/></Field>'
         '</ConfigUI></Action><Action id="three"><CallbackMethod>pong</CallbackMethod></Action>'
         '</Actions>')


def test_a_method_the_plugin_does_not_have_is_a_warning(check):
    reply = check("xml", {"Actions.xml": CALLS, "plugin.py": PLUGIN})
    assert rules(reply) == ["method_not_found"] * 3 and reply["errors"] == 0
    text = " ".join(f["message"] for f in reply["findings"])
    assert "'pong', named by two, three," in text and "'checkIt'" in text and "'choices'" in text
    assert "'ping'" not in text and "not found in the plugin's own files" in text


def test_methods_are_found_on_every_class_the_plugin_is_made_of(check):
    plugin = PLUGIN.replace("import indigo", "import indigo\nimport menus\n"
                            "from lib.checks import Checks as Shared").replace(
        "(indigo.PluginBase)", "(menus.Menus, Shared, indigo.PluginBase)")
    reply = check("xml", {
        "Actions.xml": CALLS, "plugin.py": plugin,
        "menus.py": "class Base:\n    def pong(self, a): pass\n\n\nclass Menus(Base):\n"
                    "    choices = pick = lambda self: []\n",
        "lib/checks.py": "class Checks:\n    def __init__(self):\n        self.checkIt = print\n"})
    assert rules(reply) == []


CORE = {"core.py": "class Plugin:\n    def pong(self, a): pass\n    def checkIt(self, a): pass\n"
                   "    def choices(self): pass\n\n\nclass Mixin(Plugin):\n    pass\n"}


@pytest.mark.parametrize("top,bases", [
    ("import core", "core.Plugin"),
    ("from core import Plugin as Base", "Base"),
    ("from core import Plugin", "Plugin"),
    ("from core import Mixin", "Mixin[int], indigo.PluginBase"),
    ("from core import Mixin\nB = Mixin", "B, indigo.PluginBase"),
    ("try:\n    from core import Mixin\nexcept ImportError:\n    Mixin = None", "Mixin")])
def test_a_base_class_is_followed_however_it_is_named(check, top, bases):
    plugin = PLUGIN.replace("import indigo\n", f"import indigo\n{top}\n").replace(
        "(indigo.PluginBase)", f"({bases})")
    assert rules(check("xml", {"Actions.xml": CALLS, "plugin.py": plugin, **CORE})) == []
    # The same plugin still hears of a method that is on none of its classes.
    core = {"core.py": CORE["core.py"].replace("def pong", "def pang")}
    reply = check("xml", {"Actions.xml": CALLS, "plugin.py": plugin, **core})
    assert "'pong'" in only(reply, "method_not_found")["message"]


def test_a_bundles_own_class_called_pluginbase_is_read(check):
    plugin = PLUGIN.replace("import indigo\n", "import indigo\nfrom core import PluginBase\n")
    core = {"core.py": CORE["core.py"].replace("class Plugin:", "class PluginBase:")
                                      .replace("(Plugin)", "")}
    own = plugin.replace("indigo.PluginBase", "PluginBase")
    assert rules(check("xml", {"Actions.xml": CALLS, "plugin.py": own, **core})) == []
    # indigo.PluginBase is Indigo's, whatever else has that name.
    reply = check("xml", {"Actions.xml": CALLS, "plugin.py": plugin, **core})
    assert rules(reply) == ["method_not_found"] * 3


@pytest.mark.parametrize("top,base", [
    ("from core import make", "make('Mixin')"),
    ("import core", "core.Shared"), ("from core import Shared", "Shared")])
def test_a_base_class_that_cannot_be_followed_is_said_to_be_so(check, top, base):
    plugin = PLUGIN.replace("import indigo\n", f"import indigo\n{top}\n").replace(
        "(indigo.PluginBase)", f"({base}, indigo.PluginBase)")
    core = {"core.py": CORE["core.py"] + "\nShared = make(Mixin)\n"}
    reply = check("xml", {"Actions.xml": CALLS, "plugin.py": plugin, **core})
    found = only(reply, "methods_not_checked")
    assert rules(reply) == ["methods_not_checked"] and found["severity"] == "info"
    assert "pong, checkIt, choices" in found["message"] and "ping" not in found["message"]
    assert found["line"] == plugin.splitlines().index(
        f"class Plugin({base}, indigo.PluginBase):") + 1


def test_a_class_passed_through_a_function_keeps_its_methods(check):
    plugin = PLUGIN.replace("import indigo\n", "import indigo\nimport core\n"
                            "Mixin = core.bind(core.Mixin, globals())\n").replace(
        "(indigo.PluginBase)", "(Mixin, indigo.PluginBase)")
    assert rules(check("xml", {"Actions.xml": CALLS, "plugin.py": plugin, **CORE})) == []
    core = {"core.py": CORE["core.py"].replace("def pong", "def pang")}
    reply = check("xml", {"Actions.xml": CALLS, "plugin.py": plugin, **core})
    assert "name: pong." in only(reply, "methods_not_checked")["message"]


def test_a_method_named_in_a_template_counts_too(check):
    template = ('<Template><Field id="go" type="button"><CallbackMethod>{}</CallbackMethod>'
                '</Field></Template>')
    files = {"Devices.xml": devices(fields='<Template file="parts/t.xml"/>'),
             "parts/t.xml": template.format("gone"), "plugin.py": PLUGIN}
    found = only(check("xml", files), "method_not_found")
    assert "'gone', named by go," in found["message"] and found["file"] == "parts/t.xml"
    files["parts/t.xml"] = template.format("ping")
    assert rules(check("xml", files)) == []
    files["plugin.py"] = PLUGIN.replace("        self.logger", "        global x\n        self.logger")
    assert rules(check("lint", files)) == ["global_in_callback"]


def test_a_template_outside_the_plugin_is_not_read(check, tmp_path):
    (tmp_path / "far.xml").write_text('<Template><Field id="far" type="checkbox"/></Template>',
                                      encoding="utf-8")
    up = "../../../far.xml"
    reply = check("xml", {"PluginConfig.xml": f'<PluginConfig><Template file="{up}"/>'
                                              "</PluginConfig>"})
    assert up in only(reply, "template_not_read")["message"]


def test_only_a_list_drawn_from_the_plugin_itself_names_a_method(check):
    actions = ('<Actions><Action id="a"><ConfigUI><Field id="f" type="menu">'
               '<List class="indigo.devices" method="notOurs"/></Field></ConfigUI></Action>'
               '</Actions>')
    assert rules(check("xml", {"Actions.xml": actions, "plugin.py": PLUGIN})) == []


def test_a_class_that_answers_for_any_name_lacks_none(check):
    plugin = PLUGIN + "\n    def __getattr__(self, name): return self.any\n"
    assert rules(check("xml", {"Actions.xml": CALLS, "plugin.py": plugin})) == []


def test_a_method_in_some_other_class_does_not_count(check):
    plugin = PLUGIN + "\n\nclass Other:\n    def pong(self): pass\n"
    reply = check("xml", {"Actions.xml": CALLS, "plugin.py": plugin})
    assert any("'pong'" in f["message"] for f in reply["findings"])


def test_a_plugin_that_cannot_be_read_is_not_said_to_lack_methods(check):
    reply = check("xml", {"Actions.xml": CALLS, "plugin.py": "def broken(:\n"})
    assert rules(reply) == ["python_parse_error"]
    assert reply["findings"][0]["line"] == 1 and "not checked" in reply["findings"][0]["message"]
    assert rules(check("xml", {"plugin.py": "x = 1\n"})) == ["no_plugin_class"]


def test_a_mixin_that_cannot_be_read_is_named(check):
    plugin = PLUGIN.replace("(indigo.PluginBase)", "(Menus, indigo.PluginBase)")
    reply = check("xml", {"Actions.xml": CALLS, "plugin.py": plugin,
                          "menus.py": "x = 1\nclass Menus(:\n"})
    found = only(reply, "python_parse_error")
    assert found["file"] == "menus.py" and found["line"] == 2


def test_xml_that_cannot_be_read_is_reported_with_its_line(check):
    reply = check("xml", {"Events.xml": "<Events>\n<Event id='a'>\n</Events>"})
    found = only(reply, "xml_parse_error")
    assert found["line"] == 3 and found["severity"] == "error"


@pytest.mark.parametrize("encoding", ["klingon", "shift_jis"])
def test_xml_in_an_encoding_the_parser_lacks_is_reported(check, encoding):
    reply = check("xml", {"Events.xml": f'<?xml version="1.0" encoding="{encoding}"?><Events/>'})
    assert "encoding" in only(reply, "xml_parse_error")["message"]


def test_a_plugin_with_no_xml_is_not_passed_as_clean(check):
    reply = check("xml", {"plugin.py": PLUGIN})
    assert reply["files_checked"] == [] and "nothing" in reply["note"]


# ── html ────────────────────────────────────────────────────────────────────

PAGE = ("<html>\n<body>\n<script>\n\n\nvar a = 1;\nvar b = ;\n</script>\n"
        "<script>var fine = 1;</script></body></html>\n")


def _fake_node(check, monkeypatch, stderr):
    """A node that reports `stderr` for the first script and passes the rest."""
    replies = [stderr]

    def run(cmd, **kw):
        if "--version" in cmd:
            return SimpleNamespace(stdout="v24.0.0\n", stderr="", returncode=0)
        said = replies.pop(0) if replies else ""
        return SimpleNamespace(stdout="", stderr=said.replace("PATH", cmd[-1]),
                               returncode=1 if said else 0)
    monkeypatch.setattr(check.mod, "_resolve_node", lambda: "/usr/local/bin/node")
    monkeypatch.setattr(check.mod.subprocess, "run", run)


# Recorded from node 26.7, the script's path aside.
NODE_SAYS = ("PATH:5\nvar b = ;\n        ^\n\nSyntaxError: Unexpected token ';'\n"
             "    at wrapSafe (node:internal/modules/cjs/loader:1866:18)\n\nNode.js v26.7.0\n")


def test_a_script_error_gives_the_error_its_page_line_and_the_source(check, monkeypatch):
    _fake_node(check, monkeypatch, NODE_SAYS)
    reply = check("html", {"index.html": PAGE}, folder="Resources")
    assert reply["scripts_checked"] == 2 and reply["issues_count"] == 1
    found = reply["findings"][0]
    assert found["error"] == "SyntaxError: Unexpected token ';'"
    assert (found["line"], found["source"], found["html_line"]) == (7, "var b = ;", 3)
    assert "node-check" not in str(found)            # the scratch file's path


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("tag", ["<script>", '<script type="module">'])
def test_the_real_node_agrees_on_the_line(check, tag):
    reply = check("html", {"index.html": PAGE.replace("<script>", tag)}, folder="Resources")
    found = reply["findings"][0]
    assert found["line"] == 7 and found["source"] == "var b = ;"
    assert found["error"].startswith("SyntaxError: ")


def _long_script(before):
    return "var a=1;" * before + "var b=;" + "var c=1;" * 2000


def _node_on_a_long_line(before):
    """As node 26.7 wrote it for _long_script(100) and _long_script(2000): it
    ends the line under the source at 1,020 characters, caret or no caret."""
    under = (" " * (8 * before + 6) + "^")[:1020]
    return (f"PATH:1\n{_long_script(before)}\n{under}\n\nSyntaxError: Unexpected token ';'\n"
            "    at wrapSafe (node:internal/modules/cjs/loader:1866:18)\n\nNode.js v26.7.0\n")


@pytest.mark.parametrize("real", [False, pytest.param(True, marks=pytest.mark.skipif(
    not shutil.which("node"), reason="node is not installed"))])
def test_a_long_line_is_cut_to_the_part_with_the_fault(check, monkeypatch, real):
    def finding(before):
        if not real:
            _fake_node(check, monkeypatch, _node_on_a_long_line(before))
        reply = check("html", {"a.html": f"<script>{_long_script(before)}</script>"},
                      folder="Resources")
        assert reply["findings"][0]["error"] == "SyntaxError: Unexpected token ';'"
        return reply["findings"][0]
    near = finding(100)
    assert "var b=;" in near["source"] and len(near["source"]) <= 210
    assert near["source"].startswith("...") and near["source"].endswith("...")
    assert "note" not in near
    # Past where node marks it, the start of the line would be the wrong part.
    far = finding(2000)
    assert "source" not in far and "1,000 characters" in far["note"]


def test_a_mark_that_is_not_a_plain_caret_line_is_not_trusted(check, monkeypatch):
    _fake_node(check, monkeypatch, "PATH:1\nvar b = ;\nword ^ word\nSyntaxError: Odd\n")
    reply = check("html", {"a.html": "<script>var b = ;</script>"}, folder="Resources")
    assert reply["findings"][0]["source"] == "var b = ;"
    _fake_node(check, monkeypatch, "PATH:1\n\n^\nSyntaxError: Odd\n")
    reply = check("html", {"a.html": "<script>var b = ;</script>"}, folder="Resources")
    assert not {"source", "note"} & set(reply["findings"][0])
    for under in ("", "word ^ word\n"):
        _fake_node(check, monkeypatch, f"PATH:1\n{'x' * 300}\n{under}SyntaxError: Odd\n")
        reply = check("html", {"a.html": "<script>x</script>"}, folder="Resources")
        assert "source" not in reply["findings"][0]
        assert "did not mark" in reply["findings"][0]["note"]


def test_the_line_counts_from_the_script_text_not_its_tag(check, monkeypatch):
    _fake_node(check, monkeypatch, NODE_SAYS)
    page = PAGE.replace("<script>\n", '<script\n  id="a"\n  defer>\n', 1)
    found = check("html", {"index.html": page}, folder="Resources")["findings"][0]
    assert page.splitlines()[found["line"] - 1] == "var b = ;" and found["html_line"] == 3


@pytest.mark.skipif(not shutil.which("node"), reason="node is not installed")
@pytest.mark.parametrize("tag", ["<script type=module>", '<script type="module">'])
def test_a_module_is_checked_as_a_module(check, tag):
    page = tag + "import x from './y.js';\n{}\nexport const a = 1;\n</script>"
    assert check("html", {"a.html": page.format("")}, folder="Resources")["findings"] == []
    reply = check("html", {"a.html": page.format("var b = ;")}, folder="Resources")
    assert reply["findings"][0]["line"] == 2
    # A browser refuses import in a script that is not a module.
    plain = page.replace(tag, "<script>").format("")
    reply = check("html", {"a.html": plain}, folder="Resources")
    assert "import" in reply["findings"][0]["error"]


def test_a_report_in_words_not_known_is_still_passed_on(check, monkeypatch):
    _fake_node(check, monkeypatch, "node: bad option --check\n" + "z" * 5000)
    reply = check("html", {"a.html": "<script>var a;</script>"}, folder="Resources")
    error = reply["findings"][0]["error"]
    assert error.startswith("node: bad option") and len(error) < 1000


# ── lint ────────────────────────────────────────────────────────────────────

def lint(check, body="", top="", **files):
    text = PLUGIN + "".join(f"    {line}\n" if line else "\n" for line in body.splitlines())
    text = text.replace("import indigo\n", "import indigo\n" + top, 1)
    return {**check("lint", {"plugin.py": text, **files}), "text": text}


def line_with(reply, rule):
    """The plugin's own text on the line the one finding of this rule names."""
    return reply["text"].splitlines()[only(reply, rule)["line"] - 1].strip()


def test_a_sound_plugin_has_no_findings(check):
    reply = lint(check, '''
def runConcurrentThread(self):
    try:
        while True:
            try:
                self.tick()
                self.sleep(5)
            except self.StopThread:
                raise
            except Exception as exc:
                self.logger.error(f"print() and open(x) in a string: {exc}")
    except self.StopThread:
        pass

def startup(self):
    """A global x, and /Indigo 2025.2/ in prose."""
    # print("no"); time.sleep(1); global x
    with open(os.path.join(a, "x.py"), encoding="utf-8") as f, open(p, "rb") as g:
        pass
    open(p, "r", -1, "utf-8")
    open(p, mode)
    open(p, **how)
    self.logger.info("Indigo 2025.2 or later is needed")
''', top="import time\n")
    assert reply["findings"] == [] and reply["file"] == "plugin.py"


@pytest.mark.parametrize("call", [
    'open(path)', 'open(path, "w")', 'open(path, mode="a")', 'io.open(os.path.join(a, "b"), "r")'])
def test_a_text_file_opened_without_an_encoding(check, call):
    reply = lint(check, f"def startup(self):\n    f = {call}\n", top="import io\n")
    found = only(reply, "open_no_encoding")
    assert found["severity"] == "warning"
    assert line_with(reply, "open_no_encoding") == f"f = {call}"
    assert 'encoding="utf-8"' in found["message"]


@pytest.mark.parametrize("call", [
    "open(path, 'w', encoding=None)", "open(path, 'r', -1, None)", "Path(path).read_text()",
    "Path(path).write_text(text)", "(Path(path) / 'a').open()", "pathlib.Path(path).open('w')",
    "log.parent.joinpath('b').read_text(encoding=None)", "given.read_text()"])
def test_the_other_ways_to_open_a_text_file_without_an_encoding(check, call):
    body = f"def startup(self, given: Path):\n    log = Path(path)\n    f = {call}\n"
    reply = lint(check, body, top="import pathlib\nfrom pathlib import Path\n")
    assert line_with(reply, "open_no_encoding") == f"f = {call}"
    name = "open()" if "open(" in call else call.split(".")[-1].split("(")[0] + "()"
    assert only(reply, "open_no_encoding")["message"].startswith(name)


@pytest.mark.parametrize("call", [
    "Path(path).read_text('utf-8')", "Path(path).write_text(text, 'utf-8')",
    "Path(path).read_text(encoding='utf-8')", "Path(path).open('rb')", "Path(path).open(mode)",
    "Path(path).open('r', -1, 'utf-8')", "Path(path).read_text(**how)", "Path(path).read_bytes()",
    "self.screen.write_text('hello')", "self.browser.open(url)"])
def test_a_path_opened_soundly_and_things_that_are_not_paths(check, call):
    assert rules(lint(check, f"def startup(self):\n    {call}\n",
                      top="from pathlib import Path\n")) == []


def test_open_that_is_not_the_built_in_is_left_alone(check):
    either = "try:\n    from codecs import open\nexcept ImportError:\n    pass\n"
    assert rules(lint(check, "def startup(self):\n    open(path)\n", top=either)) == []
    assert rules(lint(check, "def startup(self):\n    open(path)\n    zipped.open(path)\n",
                      top="from gzip import open\n")) == []


@pytest.mark.parametrize("name", ["deviceStartComm", "device_start_comm", "actionControlDevice"])
def test_a_global_in_a_method_indigo_calls(check, name):
    reply = lint(check, f"def {name}(self, dev):\n    global state, other\n    state = 1\n")
    found = only(reply, "global_in_callback")
    assert line_with(reply, "global_in_callback") == "global state, other"
    assert name in found["message"]
    assert "state, other" in found["message"] and "self" in found["message"]


def test_a_global_counts_in_a_method_the_xml_names_and_nowhere_else(check):
    body = "def doIt(self, action):\n    global state\n    state = 1\n"
    assert rules(lint(check, body, top="def helper():\n    global x\n    x = 1\n")) == []
    actions = '<Actions><Action id="a"><CallbackMethod>doIt</CallbackMethod></Action></Actions>'
    assert rules(lint(check, body, **{"Actions.xml": actions})) == ["global_in_callback"]


def _thread(handler, before="", name="runConcurrentThread"):
    return (f"def {name}(self):\n    while True:\n        try:\n            self.tick()\n"
            f"            if self.ready:\n                self.sleep(5)\n{before}{handler}")


@pytest.mark.parametrize("name,line", [("runConcurrentThread", "except:"),
                                       ("run_concurrent_thread", "except BaseException:"),
                                       ("runConcurrentThread", "except Exception as exc:"),
                                       ("runConcurrentThread", "except (KeyError, Exception):")])
def test_a_bare_except_that_keeps_the_thread_from_stopping(check, name, line):
    reply = lint(check, _thread(f"        {line}\n            pass\n", name=name))
    found = only(reply, "stop_swallowed")
    assert found["severity"] == "warning" and line_with(reply, "stop_swallowed") == line
    assert "may go on" in found["message"]
    assert "except self.StopThread: raise" in found["message"]


@pytest.mark.parametrize("before,handler", [
    ("        except self.StopThread:\n            raise\n", "        except:\n            pass\n"),
    ("        except self.StopThread:\n            break\n", "        except:\n            pass\n"),
    ("", "        except:\n            self.tidy()\n            raise\n"),
    ("", "        except:\n            return\n"),
    ("", "        except:\n            break\n"),
    ("", "        except (self.StopThread, Exception):\n            self.stopping = True\n"),
    ("", "        except ValueError:\n            pass\n"),
    ("", "        except self.StopThread:\n            self.stopping = True\n")])
def test_a_bare_except_that_lets_the_thread_stop_is_fine(check, before, handler):
    assert rules(lint(check, _thread(handler, before))) == []


def test_a_bare_except_round_the_whole_loop_or_away_from_the_sleep_is_fine(check):
    assert rules(lint(check, "def runConcurrentThread(self):\n    try:\n        while True:\n"
                             "            self.sleep(1)\n    except:\n        pass\n")) == []
    assert rules(lint(check, "def runConcurrentThread(self):\n    while True:\n        try:\n"
                             "            self.tick()\n        except:\n            pass\n"
                             "        self.sleep(1)\n")) == []


def _loop(*lines, loop="while True:"):
    return "\n".join(["def runConcurrentThread(self):", f"    {loop}"]
                     + ["        " + line for line in lines]) + "\n"


SWALLOW = ("try:", "    self.sleep(5)", "except:", "    self.log()")


@pytest.mark.parametrize("body", [
    # self.sleep() raises again at once when the plugin is stopping.
    _loop(*SWALLOW, "    self.sleep(10)"),
    _loop(*SWALLOW, "self.sleep(5)"),
    _loop("self.sleep(5)", *SWALLOW, "    continue"),
    _loop(*SWALLOW, "finally:", "    self.sleep(1)"),
    _loop(*SWALLOW, "    continue", "finally:", "    self.sleep(1)"),
    _loop(*SWALLOW, "    for d in self.devs:", "        continue", "self.sleep(5)"),
    _loop("for d in self.devs:", *("    " + s for s in SWALLOW), "self.sleep(5)"),
    # The loop looks for the stop itself, or the handler ends it.
    _loop(*SWALLOW, loop="while not self.stopThread:"),
    _loop("if self.stop_thread:", "    return", *SWALLOW),
    _loop(*SWALLOW, "    self.running = False", loop="while self.running:"),
    # No self.sleep() is in the try, so no stop is caught there.
    _loop("try:", "    self.tick()", "except:", "    self.log()", "self.wait(5)"),
    # A for loop comes to its own end.
    _loop(*SWALLOW, loop="for n in range(3):")])
def test_a_loop_that_still_ends_is_fine(check, body):
    assert rules(lint(check, body)) == []


@pytest.mark.parametrize("body", [
    _loop(*SWALLOW),
    _loop(*SWALLOW, loop="while self.running:"),
    # None of these other sleeps is reached once the stop has been caught.
    _loop(*SWALLOW, "    continue", "self.sleep(5)"),
    _loop(*SWALLOW, "else:", "    self.sleep(5)"),
    _loop("try:", "    self.sleep(5)", "except KeyError:", "    self.sleep(9)", *SWALLOW[2:]),
    _loop("while self.ready:", *("    " + s for s in SWALLOW), "self.sleep(5)"),
    # Wherever in the loop the try is.
    _loop("for d in self.devs:", *("    " + s for s in SWALLOW)),
    _loop("if self.ready:", *("    " + s for s in SWALLOW)),
    _loop("with self.lock:", *("    " + s for s in SWALLOW)),
    _loop("try:", "    self.tick()", "except KeyError:", *("    " + s for s in SWALLOW)),
    _loop("try:", "    self.tick()", "except KeyError:", "    pass", "else:",
          *("    " + s for s in SWALLOW)),
    _loop("try:", "    self.tick()", "finally:", *("    " + s for s in SWALLOW)),
    _loop("match self.mode:", "    case 1:", *("        " + s for s in SWALLOW))])
def test_a_loop_nothing_ends_is_reported_wherever_the_try_is(check, body):
    assert line_with(lint(check, body), "stop_swallowed") == "except:"


def test_two_that_swallow_do_not_excuse_each_other(check):
    assert rules(lint(check, _loop(*SWALLOW, *SWALLOW))) == ["stop_swallowed"] * 2


def test_a_thread_too_deep_to_follow_is_said_to_be_so(check):
    chain = ["if self.a:", "    pass"] + ["elif self.a:", "    pass"] * 1500
    reply = lint(check, _loop(*chain, "time.sleep(1)"), top="import time\n")
    assert sorted(rules(reply)) == ["thread_not_checked", "time_sleep_in_thread"]
    assert only(reply, "thread_not_checked")["severity"] == "warning"


def test_a_stop_passed_on_by_an_inner_try_can_still_be_swallowed_outside_it(check):
    body = ("def runConcurrentThread(self):\n    while True:\n        try:\n            try:\n"
            "                self.sleep(1)\n            except self.StopThread:\n"
            "                raise\n        except:\n            pass\n")
    assert line_with(lint(check, body), "stop_swallowed") == "except:"


@pytest.mark.parametrize("top,call", [
    ("import time\n", "time.sleep(5)"), ("import time as _t\n", "_t.sleep(5)"),
    ("from time import sleep\n", "sleep(5)"), ("from time import sleep as nap\n", "nap(5)")])
def test_time_sleep_in_the_thread_and_only_there(check, top, call):
    reply = lint(check, f"def runConcurrentThread(self):\n    while True:\n        {call}\n",
                 top=top)
    assert "self.sleep()" in only(reply, "time_sleep_in_thread")["message"]
    assert line_with(reply, "time_sleep_in_thread") == call
    assert rules(lint(check, f"def worker(self):\n    {call}\n", top=top)) == []
    # A worker the thread method defines may run on a thread of its own.
    assert rules(lint(check, f"def runConcurrentThread(self):\n    def worker():\n"
                             f"        {call}\n    self.start(worker)\n", top=top)) == []


def test_print_is_reported_except_where_it_is_right(check):
    reply = lint(check, 'def startup(self):\n    print("up")\n')
    assert "self.logger.info()" in only(reply, "bare_print")["message"]
    assert line_with(reply, "bare_print") == 'print("up")'
    main = PLUGIN + '\n\nif __name__ == "__main__":\n    print("a test run")\n'
    assert rules(check("lint", {"plugin.py": main})) == []
    assert rules(lint(check, "def startup(self):\n    print(1, file=out)\n")) == []


@pytest.mark.parametrize("path", [
    '"/Library/x/Indigo 2025.2/Logs"', 'f"/Library/x/Indigo 2025.2/{name}"',
    '"Indigo 2025.2/Logs"', 'os.path.join(base, "Indigo 2025.2")', 'Path(base) / "Indigo 2025.2"',
    'f"{base}/Indigo 2025.2"', "'ls \"/Library/x/Indigo 2025.2\"'", '"/x/Indigo 2025.2.app"',
    'b"/x/Indigo 2025.2/Logs"', '"/x/Indigo 2023.2 "', '"open /x/Indigo 2023.2 now"'])
def test_a_path_that_names_one_indigo_version(check, path):
    reply = lint(check, f"def startup(self):\n    p = {path}\n")
    assert only(reply, "hardcoded_indigo_version")["severity"] == "error"
    assert line_with(reply, "hardcoded_indigo_version") == f"p = {path}"


@pytest.mark.parametrize("text", [
    '"Indigo 2025.2"', '"Indigo 2025.2/2026.1 is needed"', '"macOS/Indigo 2025.2 is needed"',
    '"macOS/Indigo 2025.2/2026.1"',
    'b"Indigo 2025.2"', '"/x/Indigo 2025.21x"'])
def test_a_version_named_in_words_is_not_a_path(check, text):
    assert rules(lint(check, f"def startup(self):\n    p = {text}\n")) == []


LOOP = ("def startup(self):\n    indigo.devices.subscribeToChanges()\n\n"
        "def deviceUpdated(self, old, new):\n    # new.pluginId == self.pluginId\n{}"
        "    new.updateStateOnServer('seen', True)\n")


def test_a_device_update_that_can_set_itself_off(check):
    reply = lint(check, LOOP.format(""))                      # a comment is no guard
    assert only(reply, "missing_loop_guard")["severity"] == "error"
    assert "def deviceUpdated" in line_with(reply, "missing_loop_guard")
    for guard in ("    if new.pluginId == self.pluginId:\n        return\n",
                  "    if new.id not in self.watched:\n        return\n",
                  "    if self.pluginId == old.plugin_id:\n        return\n",
                  "    if str(new.id) not in self.watched:\n        return\n",
                  "    dev = new\n    if dev.pluginId == self.pluginId:\n        return\n",
                  "    who = new.id\n    if who not in self.watched:\n        return\n",
                  "    zone = self.zones.get(new.id)\n    if not zone:\n        return\n"):
        assert rules(lint(check, LOOP.format(guard))) == [], guard
    # Whose something else is says nothing about the device that changed.
    for other in ("    if self.zone.id == 3:\n        pass\n",
                  "    if self.target.id != 5:\n        return\n",
                  "    if new.onState:\n        return\n"):
        assert rules(lint(check, LOOP.format(other))) == ["missing_loop_guard"], other


@pytest.mark.parametrize("write", [
    "replaceOnServer()", "updateStateOnServer('a', 1)", "updateStatesOnServer([])",
    "updateStateImageOnServer(1)", "replacePluginPropsOnServer({})", "setErrorStateOnServer('')"])
def test_every_way_to_write_to_a_device_needs_the_guard(check, write):
    text = LOOP.format("").replace("updateStateOnServer('seen', True)", write)
    assert rules(lint(check, text)) == ["missing_loop_guard"]


def test_a_device_update_that_cannot_set_itself_off_needs_no_guard(check):
    reads = LOOP.format("").replace("new.updateStateOnServer('seen', True)", "self.seen = new.id")
    assert rules(lint(check, reads)) == []
    unasked = LOOP.format("").replace("indigo.devices.subscribeToChanges()", "pass")
    assert rules(lint(check, unasked)) == []


def test_findings_come_in_line_order_with_the_length_of_the_file(check):
    reply = lint(check, 'def startup(self):\n    p = "/x/Indigo 2025.2/"\n    print(p)\n\n'
                        "def shutdown(self):\n    global x\n    x = 1\n    print(x)\n")
    assert rules(reply) == ["hardcoded_indigo_version", "bare_print", "global_in_callback",
                            "bare_print"]
    assert reply["line_count"] == len(reply["text"].splitlines())


@pytest.mark.parametrize("text,line", [
    (HEADER + "def broken(:\n", 5), (HEADER.encode() + b"x = '\xe9'\n", 5), (b"x = 1\0\n", None)])
def test_a_file_python_cannot_read_is_never_clean(check, text, line):
    reply = check("lint", {"plugin.py": text})
    found = only(reply, "python_parse_error")
    assert reply["errors"] == 1 and found["severity"] == "error"
    assert "none of the rules" in found["message"]
    if line:
        assert found["line"] == line and f"line {line}" in found["message"]


@pytest.mark.parametrize("raised", [ValueError("null bytes"), RecursionError("too deep"),
                                    MemoryError()])
def test_a_file_the_parser_gives_up_on_is_never_clean(check, monkeypatch, raised):
    from mcp_server.tools.plugin_dev_tools import bundle_checks

    def parse(*_a, **_k):
        raise raised
    monkeypatch.setattr(bundle_checks, "ast", SimpleNamespace(**{**vars(bundle_checks.ast),
                                                                 "parse": parse}))
    reply = check("lint", {"plugin.py": PLUGIN})
    assert (str(raised) or "MemoryError") in only(reply, "python_parse_error")["message"]


def test_the_header_is_the_whole_opening_comment(check):
    long_header = HEADER.replace("# Author", "#   more\n" * 30 + "# Author")
    assert rules(check("lint", {"plugin.py": long_header + "import indigo\n"})) == []
    found = only(check("lint", {"plugin.py": "# Version: 1\nx = 'Author:'\n"}), "header_missing")
    assert found["severity"] == "info"
    assert "Filename, Description, Author." in found["message"]


def test_checking_a_plugin_logs_none_of_pythons_advice(check, recwarn):
    lint(check, 'def startup(self):\n    x = "\\d"\n')
    assert [w for w in recwarn if issubclass(w.category, SyntaxWarning)] == []
