#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_scope_sweep.py
# Description: Every tool in the registry, called through the real dispatcher
#              with a read key, a write key and an admin key, in both MCP
#              eras: each call is refused or admitted exactly as the tool's
#              declared scope (and its per-action rules) says. The tool bodies
#              are replaced by a recorder so nothing touches Indigo; the
#              schemas, the scope gate and the dispatch path are the real ones.
# Author:      CliveS & Claude Opus 5.5
# Date:        07-12-2026
# Version:     1.0

import json

import pytest

from mcp_server import registry
from test_protocol_2026 import _meta
from test_protocol_handle_request import _make_handler, _post

KEYS = {
    "read":  ("rK4mQ8vZ2pL6tN1wB9cX3hJ7", {"read"}),
    "write": ("wE5sD9gF2hJ6kL1zX8cV3bN7", {"read", "write"}),
    "admin": ("aP3oI7uY1tR5eW9qL2kJ6hG4", {"read", "write", "admin"}),
}
SCOPES_FILE = {"tokens": {key: {"name": kind, "scopes": sorted(granted)}
                          for kind, (key, granted) in KEYS.items()}}
V = "2026-07-28"


def _dummy(schema):
    if "enum" in schema:
        return schema["enum"][0]
    kind = schema.get("type")
    if isinstance(kind, list):
        kind = kind[0]
    return {"string": "100000101", "integer": 100000101, "number": 1, "boolean": True,
            "array": [], "object": {}}.get(kind, "100000101")


def _cases():
    """(tool, args, needed scope): the minimal call, then one per action that
    has its own scope rule."""
    out = []
    for name, spec in sorted(registry.load().items()):
        props = spec.input_schema.get("properties", {})
        args = {k: _dummy(props.get(k, {})) for k in spec.input_schema.get("required", [])}
        out.append((name, args, spec.scope_for(args)))
        for action, scope in spec.action_scopes:
            a = dict(args, action=action)
            out.append((name, a, scope))
            assert spec.scope_for(a) == scope
    return out


CASES = _cases()


def test_the_sweep_covers_every_tool():
    assert {c[0] for c in CASES} == set(registry.load())
    assert any(scope == "admin" and args.get("action") for _, args, scope in CASES), \
        "a per-action rule must be in the sweep"


@pytest.fixture
def handler(tmp_path):
    (tmp_path / "scopes.json").write_text(json.dumps(SCOPES_FILE), encoding="utf-8")
    h = _make_handler(tmp_path)
    from mcp_server.security import ScopeManager
    h.scope_manager = ScopeManager(scopes_file=str(tmp_path / "scopes.json"), logger=h.logger)
    h.rate_limiter.per_minute = h.rate_limiter.per_day = 10 ** 6
    h.entity_index_manager = None
    h.external_tools = None
    ran = []

    def recorder(name):
        return lambda **kw: ran.append(name) or '{"success": true}'

    h._tools = {name: {"description": spec.description, "inputSchema": spec.input_schema,
                       "function": recorder(name)}
                for name, spec in registry.load().items()}
    h.ran = ran
    return h


def _reply_text(body):
    if "error" in body:
        return f"{body['error'].get('code')} {body['error'].get('message')}"
    content = body.get("result", {}).get("content") or [{}]
    return str(content[0].get("text", ""))


def _call(h, era_name, key, name, args):
    params = {"name": name, "arguments": args}
    headers = {"authorization": f"Bearer {key}"}
    if era_name == "modern":
        params["_meta"] = _meta(V)
        headers.update({"mcp-protocol-version": V, "mcp-method": "tools/call", "mcp-name": name})
    resp = _post(h, {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": params},
                 headers)
    return json.loads(resp["content"])


@pytest.mark.parametrize("era_name", ["legacy", "modern"])
@pytest.mark.parametrize("kind", sorted(KEYS))
def test_every_tool_is_refused_or_admitted_by_its_declared_scope(handler, era_name, kind):
    key, granted = KEYS[kind]
    wrong = []
    for name, args, needed in CASES:
        before = len(handler.ran)
        text = _reply_text(_call(handler, era_name, key, name, dict(args)))
        refused = "requires scope" in text
        if refused != (needed not in granted):
            wrong.append(f"{name} {args.get('action', '')} needs {needed}: {text[:120]}")
        if refused and len(handler.ran) != before:
            wrong.append(f"{name} ran although its scope was refused")
    assert not wrong, "\n".join(wrong)
