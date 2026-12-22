#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_json_encoder.py
# Description: indigo.Dict and indigo.List survive JSON encoding.
# Author:      CliveS & Claude Opus 5.5
# Date:        24-09-2026
# Version:     1.0
#
# Moved unchanged from the release-named files in the 3.0 spring clean:
#   test_v2201_medium_fixes.py (09-Aug-2026 review)


from conftest import FakeIndigoDict, FakeIndigoList

# Shared doubles (conftest.py): iterable / keyed, but NOT list or dict subclasses.
_FakeIndigoList = FakeIndigoList
_FakeIndigoDict = FakeIndigoDict


# ── indigo.Dict / indigo.List must survive JSON encoding ─────────────────────
def test_encoder_does_not_silently_flatten_indigo_containers():
    """These are Boost.Python types, so the __dict__ fallback yielded {}."""
    import json

    from mcp_server.common.json_encoder import safe_json_dumps

    payload = _FakeIndigoDict({"devices": _FakeIndigoList([1, 2, 3])})
    out = json.loads(safe_json_dumps(payload))
    assert out == {"devices": [1, 2, 3]}, (
        "a nested indigo container serialised to {} — the documented silent-loss trap"
    )


# ── A reply is sent without padding (22-12-2026) ─────────────────────────────

def test_a_reply_carries_no_padding_and_keeps_its_letters():
    """An assistant reads replies. Indenting them was 18% of all that was sent."""
    from mcp_server.common.json_encoder import safe_json_dumps

    assert safe_json_dumps({"a": [1, {"b": "\u00a35"}], "c": None}) == '{"a":[1,{"b":"\u00a35"}],"c":null}'
    assert safe_json_dumps({"a": [1]}, indent=2) == '{\n  "a": [\n    1\n  ]\n}'


def test_what_goes_to_indigos_web_server_is_still_plain_ascii(tmp_path):
    """The reply text keeps its letters, so the envelope has to escape them."""
    import json

    from mcp_server.common.json_encoder import safe_json_dumps
    from test_protocol_2026 import _handler, _modern

    tool = {"description": "t", "inputSchema": {"type": "object", "properties": {}},
            "function": lambda **kw: safe_json_dumps({"cost": "\u00a35", "odd": "\ud83d"})}
    resp, body = _modern(_handler(tmp_path, {"t": tool}), "tools/call",
                         {"name": "t", "arguments": {}}, name_header="t")
    assert resp["content"].isascii()
    assert json.loads(body["result"]["content"][0]["text"])["cost"] == "\u00a35"
