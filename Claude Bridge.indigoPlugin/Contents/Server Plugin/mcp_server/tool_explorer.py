#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    tool_explorer.py
# Description: The web page that lists every tool, what it may do and what it takes.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
The tool explorer page (Plugins > Claude Bridge > Print Tool Explorer URL).

One page of plain HTML with nothing fetched from anywhere: it has to open on a
phone, in the dark, through Indigo's own web server. Everything a tool supplies
is escaped, because a tool another plugin offers brings its own names and words.
"""

import html
import re
from typing import Any, Dict, Iterable, List

from . import registry
from .security.scope_manager import required_scope_for

# What a tool may do, by the permission it needs: (label, one line about it).
_KINDS = {
    "read":  ("Reads", "Looks things up and changes nothing."),
    "write": ("Changes things", "Switches devices, sets variables, runs automations."),
    "admin": ("Admin", "Needs a key with the admin permission."),
}

# The toolset a built-in tool lives in, as a heading a person would use, in the
# order the page shows them.
_GROUPS = {
    "devices": "Devices", "variables": "Variables",
    "automations": "Triggers, schedules and action groups",
    "server": "The server and its log", "plugins": "Plugins",
    "scripts": "Scripts and Python", "notify": "Messages",
    "organise": "Folders and tidying up", "zwave": "Z-Wave", "webhooks": "Webhooks",
}
_OTHER, _FROM_PLUGINS = "Everything else", "From your other plugins"

_MARKED = re.compile(r"`([^`]+)`")
_FIRST_SENTENCE = re.compile(r"^(.{20,220}?[.!?])(?:\s|$)", re.S)


def _esc(value: Any) -> str:
    return html.escape(str(value if value is not None else ""), quote=True)


def _words(value: Any) -> str:
    """Escaped text, with `marked` words shown as code."""
    return _MARKED.sub(r"<code>\1</code>", _esc(value))


def _notes(name: str, info: Dict[str, Any]) -> List[str]:
    """What the kind alone does not say about a tool."""
    spec, out = registry.spec_for(name), []
    if name in registry.CARRIES_OUT_OTHER_CALLS:
        out.append("Carries out an action that was held")
    if spec is not None and any(scope == "admin" for _, scope in spec.action_scopes):
        out.append("Some of its actions need the admin permission")
    if (spec.gated if spec is not None else info.get("destructive")):
        out.append("Can delete, and only if you have allowed deleting")
    return out


def _group(name: str, info: Dict[str, Any]) -> str:
    spec = registry.spec_for(name)
    if spec is None:
        return _FROM_PLUGINS if info.get("external_provider") else _OTHER
    return _GROUPS.get(str(getattr(spec.func, "__module__", "")).rsplit(".", 1)[-1], _OTHER)


def _type_text(info: Dict[str, Any]) -> str:
    kind = info.get("type")
    if isinstance(kind, (list, tuple)):
        return " or ".join(str(k) for k in kind)
    return str(kind or " or ".join(str(t.get("type", "?")) for t in info.get("anyOf") or []
                                   if isinstance(t, dict)) or "?")


def _arguments(schema: Dict[str, Any]) -> str:
    props = schema.get("properties") or {}
    required = set(schema.get("required") or [])
    rows = []
    for name in sorted(props, key=lambda n: n not in required):      # the needed ones first
        info = props[name] if isinstance(props[name], dict) else {}
        need = " <strong>needed</strong>" if name in required else ""
        allowed = info.get("enum")
        choices = (f"<div class='choices'>One of: {', '.join(f'<code>{_esc(v)}</code>' for v in allowed)}"
                   f"</div>" if isinstance(allowed, (list, tuple)) and allowed else "")
        rows.append(f"<li><code>{_esc(name)}</code> <span class='type'>{_esc(_type_text(info))}</span>"
                    f"{need}<div>{_words(info.get('description'))}</div>{choices}</li>")
    return f"<ul>{''.join(rows)}</ul>" if rows else "<p class='type'>Takes nothing.</p>"


def _tool(name: str, info: Dict[str, Any]) -> str:
    kind = required_scope_for(name)
    text = str(info.get("description") or "").strip()
    first = _FIRST_SENTENCE.match(text)
    lead, rest = (first.group(1), text[first.end():].strip()) if first else (text, "")
    notes = "".join(f"<p class='note'>{_esc(n)}.</p>" for n in _notes(name, info))
    return (f"<details class='tool' data-kind='{kind}'><summary><span class='name'>"
            f"<code>{_esc(name)}</code> <span class='mark {kind}'>{_KINDS[kind][0]}</span></span>"
            f"<span class='lead'>{_words(lead)}</span></summary>"
            f"{f'<p>{_words(rest)}</p>' if rest else ''}{notes}"
            f"{_arguments(info.get('inputSchema') or {})}</details>")


_STYLE = """
:root{color-scheme:light dark;--ink:#1f2328;--soft:#59636e;--page:#fff;--card:#f6f8fa;--line:#d1d9e0;
--read:#0b5c2e;--readbg:#dff5e6;--write:#7a4100;--writebg:#fdebcf;--admin:#8f1d1d;--adminbg:#fbe0e0;--focus:#0a58ca}
@media (prefers-color-scheme:dark){:root{--ink:#e6edf3;--soft:#a3adb8;--page:#0d1117;--card:#161b22;--line:#30363d;
--read:#8fe3ae;--readbg:#12351f;--write:#f3c27a;--writebg:#3a2a0d;--admin:#ffb3ad;--adminbg:#451a1a;--focus:#7ab7ff}}
*{box-sizing:border-box}
body{font:16px/1.5 -apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif;color:var(--ink);background:var(--page);
max-width:56rem;margin:0 auto;padding:1rem;overflow-wrap:anywhere}
h1{font-size:1.5rem;margin:.5rem 0}h2{font-size:1.1rem;margin:1.75rem 0 .5rem}
p{margin:.5rem 0}code{font:.92em ui-monospace,"SF Mono",Menlo,monospace}
.soft,.type{color:var(--soft)}.type{font-size:.875rem}
.find{padding:.75rem 0;border-bottom:1px solid var(--line)}
@media (min-width:40rem) and (min-height:40rem){.find{position:sticky;top:0;background:var(--page);z-index:1}}
label.big{display:block;font-weight:600;margin-bottom:.25rem}
input[type=search]{width:100%;font:inherit;padding:.6rem .75rem;border:1px solid var(--soft);border-radius:.5rem;
background:var(--page);color:var(--ink)}
fieldset{border:0;margin:.5rem 0 0;padding:0;display:flex;flex-wrap:wrap;gap:.25rem 1rem}
fieldset label{padding:.35rem 0;cursor:pointer}
.tool{border:1px solid var(--line);background:var(--card);border-radius:.5rem;margin:.5rem 0;padding:0 .9rem 0 1.6rem}
.tool[open]{padding-bottom:.75rem}
summary{cursor:pointer;padding:.7rem 0;list-style-position:outside}
.name{display:inline-flex;flex-wrap:wrap;gap:.25rem .6rem;align-items:center}.name code{font-weight:600;font-size:1rem}
.lead{display:block;color:var(--soft)}
.mark{font-size:.8125rem;font-weight:600;padding:.05rem .5rem;border-radius:1rem}
.mark.read{color:var(--read);background:var(--readbg)}.mark.write{color:var(--write);background:var(--writebg)}
.mark.admin{color:var(--admin);background:var(--adminbg)}
.note{font-weight:600}
ul{list-style:none;margin:.5rem 0 0;padding:0}li{border-top:1px solid var(--line);padding:.6rem 0}
.choices{color:var(--soft);font-size:.9rem}
:focus-visible{outline:3px solid var(--focus);outline-offset:2px}
[hidden]{display:none!important}
"""

# Typing filters by every word, in the name, the words about the tool and what
# it takes. With no script the whole list is simply there.
_SCRIPT = """
const box=document.getElementById('find'),said=document.getElementById('said'),
tools=[...document.querySelectorAll('.tool')].map(t=>[t,t.textContent.toLowerCase()]);
function show(){const words=box.value.toLowerCase().split(/\\s+/).filter(Boolean),
kind=document.querySelector('input[name=kind]:checked').value;let n=0;
for(const [t,text] of tools){const on=(kind==='all'||t.dataset.kind===kind)&&words.every(w=>text.includes(w));
t.hidden=!on;if(on)n++}
for(const s of document.querySelectorAll('section'))s.hidden=!s.querySelector('.tool:not([hidden])');
said.textContent=n===tools.length?tools.length+' tools':n?n+' of '+tools.length+' tools':'Nothing matches. Try fewer or shorter words.'}
box.addEventListener('input',show);
document.querySelectorAll('input[name=kind]').forEach(r=>r.addEventListener('change',show));
document.getElementById('controls').hidden=false;show();
"""


def page(tools: Dict[str, Dict[str, Any]], resources: int, versions: Iterable[str],
         endpoint_url: str = "") -> str:
    """The whole page, as text."""
    groups: Dict[str, List[str]] = {}
    for name in sorted(tools):
        groups.setdefault(_group(name, tools[name]), []).append(name)
    order = [g for g in (*_GROUPS.values(), _FROM_PLUGINS, _OTHER) if g in groups]
    counts = {k: sum(1 for n in tools if required_scope_for(n) == k) for k in _KINDS}
    choices = "<label><input type='radio' name='kind' value='all' checked> All</label>" + "".join(
        f"<label><input type='radio' name='kind' value='{k}'> {label} ({counts[k]})</label>"
        for k, (label, _) in _KINDS.items())
    sections = "".join(f"<section><h2>{_esc(g)}</h2>{''.join(_tool(n, tools[n]) for n in groups[g])}</section>"
                       for g in order)
    marks = "".join(f"<p><span class='mark {k}'>{label}</span> {text}</p>"
                    for k, (label, text) in _KINDS.items())
    where = f"<p class='soft'>Address: <code>{_esc(endpoint_url)}</code></p>" if endpoint_url else ""
    return (
        "<!doctype html>\n<html lang='en-GB'><head><meta charset='utf-8'>"
        "<meta name='viewport' content='width=device-width, initial-scale=1'>"
        f"<title>Claude Bridge tools</title><style>{_STYLE}</style></head><body><header>"
        f"<h1>Claude Bridge tools</h1>{marks}</header>"
        "<div class='find' id='controls' hidden><label class='big' for='find'>Find a tool</label>"
        "<input type='search' id='find' autocomplete='off' placeholder='history, light, trigger'>"
        f"<fieldset aria-label='What it may do'>{choices}</fieldset>"
        "<p class='soft' id='said' role='status'></p></div>"
        f"<main>{sections}</main><footer>{where}<p class='soft'>{len(tools)} tools, {resources} resources, "
        f"protocol {_esc(' and '.join(versions))}.</p></footer>"
        f"<script id='filter'>{_SCRIPT}</script></body></html>\n")
