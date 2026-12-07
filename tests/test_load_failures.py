#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_load_failures.py
# Description: A credentials file that exists but cannot be loaded is recorded
#              by error type only, never by its text, and the banner helper
#              comes from the bundle alone. Also guards the shipped template
#              and the cache label against stale or live-looking values.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import ast
import os
import re

from conftest import SERVER_PLUGIN, load_plugin_module


def test_a_broken_file_is_recorded_by_type_and_its_text_is_not(tmp_path):
    mod = load_plugin_module()
    bad = tmp_path / "IndigoSecrets.py"
    bad.write_text('TOKEN = "made-up-secret-value"\ndef (:\n', encoding="utf-8")
    before = dict(mod._LOAD_FAILURES)
    try:
        assert mod._load_module_by_path("cb_broken_secrets", str(bad)) is None
        assert mod._LOAD_FAILURES[str(bad)] == "SyntaxError"
        assert "made-up-secret-value" not in repr(mod._LOAD_FAILURES)
    finally:
        mod._LOAD_FAILURES.clear()
        mod._LOAD_FAILURES.update(before)


def test_a_missing_file_is_not_a_failure(tmp_path):
    mod = load_plugin_module()
    path = str(tmp_path / "absent.py")
    assert mod._load_module_by_path("cb_absent", path) is None
    assert path not in mod._LOAD_FAILURES


def test_the_banner_helper_is_loaded_from_the_bundle_only():
    """plugin_utils.py is joined to the bundle folder (cwd) and nothing else."""
    with open(os.path.join(SERVER_PLUGIN, "plugin.py"), encoding="utf-8") as f:
        tree = ast.parse(f.read())
    calls = [n for n in ast.walk(tree) if isinstance(n, ast.Call)
             and any(isinstance(a, ast.Constant) and a.value == "plugin_utils.py" for a in n.args)]
    assert calls, "plugin_utils.py is no longer loaded by name"
    for call in calls:
        first = call.args[0]
        assert isinstance(first, ast.Call) and getattr(first.func, "attr", "") == "getcwd"


def test_the_secrets_template_holds_no_live_looking_value():
    """A placeholder copied over unchanged would win over the plugin's dialog."""
    path = os.path.join(SERVER_PLUGIN, "IndigoSecrets_example.py")
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read())
    filled = [t.id for n in tree.body if isinstance(n, ast.Assign)
              for t in n.targets if isinstance(t, ast.Name)
              if isinstance(n.value, ast.Constant) and isinstance(n.value.value, str) and n.value.value]
    assert filled == []


def test_the_cache_label_names_real_tools():
    with open(os.path.join(SERVER_PLUGIN, "PluginConfig.xml"), encoding="utf-8") as f:
        text = f.read()
    assert "turn_on" not in text
    label = re.search(r"<Label>Tools that change things \(([^)]*)\)", text)
    assert label, "cache label wording changed"
    # docs/tools.md is generated from the registry and checked in CI.
    repo = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(repo, "docs", "tools.md"), encoding="utf-8") as f:
        documented = set(re.findall(r"`([a-z_]+)`", f.read()))
    names = re.findall(r"[a-z]+_[a-z_]+", label.group(1))
    assert names
    for name in names:
        assert name in documented, name
