#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    registry.py
# Description: The one place every built-in MCP tool is declared. Name,
#              description, schema, scope, cache behaviour, error handling and
#              the delete gate all come from a single @tool decorator, and every
#              other part of the plugin derives its view from here.
# Author:      CliveS & Claude Opus 5.5
# Date:        23-09-2026
# Version:     1.0

"""
Tool registry.

Until 3.0 a tool's metadata lived in seven places: the hand-written schema in
mcp_handler.py, a `_tool_*` wrapper, the scope sets in scope_manager.py, the
cache allow-list and invalidation map in tool_cache.py, the delete gate's set,
the handler's sensitive/redact/search-refresh sets and the README generator.
Each was kept in step by hand, and several drifted. Now a tool is one decorated
function and everything else is derived:

    @tool("list_widgets", description="...", scope="read",
          properties={...}, cacheable=True, reads={"device"})
    def list_widgets(ctx, limit=50):
        return ctx.some_handler.list_widgets(limit)

`ctx` is the MCPHandler, so a tool reaches the existing handler objects
(ctx.device_control_handler and so on) or `indigo` directly. A tool returns a
dict (or an already-serialised string); the handler turns it into the reply.

Cache buckets
-------------
`reads` names the buckets a cacheable tool's answer depends on; `invalidates`
names the buckets a mutating tool changes ({"*"} clears everything). A write
drops every cached answer whose `reads` meets its `invalidates`. The "device"
and "variable" buckets are also the real-world change domains the plugin's
deviceUpdated / variableUpdated callbacks bump. "external" is data from outside
Indigo's object model (energy files, the disk, the Mac) that no tool changes:
it is freshened by the TTL alone.

Plugin-provided tools (external_tools/) are NOT in this registry. They are
registered at runtime and keep their own dynamic-scope mechanism.
"""

from dataclasses import dataclass
from typing import Any, Callable, Dict, FrozenSet, Iterable, Optional, Tuple

from .common.arg_coercion import coerce_to_schema

SCOPES = ("read", "write", "admin")

# Every cache bucket a tool may read or invalidate. A typo in a decorator is
# caught at import rather than becoming a bucket nothing ever drops.
BUCKETS = frozenset({
    "device", "variable", "action_group", "schedule", "trigger",
    "plugin", "script", "external",
})

# Buckets freshened by the TTL alone — nothing in Claude Bridge changes them.
TTL_ONLY_BUCKETS = frozenset({"external"})

# Tools that carry out another call rather than only reading: `confirm` runs
# the action it confirms. Its own scope is read (the confirmed call was checked
# for its own scope), so it must never be advertised as read-only, or a client
# or the proxy may treat it as safe to send twice (audit F3).
CARRIES_OUT_OTHER_CALLS = frozenset({"confirm"})

# The buckets the plugin's Indigo change callbacks track (see ToolCache): a
# device, variable or action group changed by anything, not only a tool.
CHANGE_DOMAINS = frozenset({"device", "variable", "action_group"})

# Tools that are gone, and what does their work now: a client that remembers the
# old name is told.
REPLACED = {
    "investigate_event": "It is part of explain_device_changes now: give that the device, and "
                         "around_time or occurrence for one change in depth.",
}


@dataclass(frozen=True)
class ToolSpec:
    name: str
    description: str
    properties: Dict[str, Any]
    required: Tuple[str, ...]
    scope: str
    func: Callable[..., Any]
    cacheable: bool = False
    reads: FrozenSet[str] = frozenset()
    invalidates: FrozenSet[str] = frozenset()
    sensitive: bool = False
    redact: bool = False
    destructive: bool = False
    refresh_search: bool = False
    redact_output: bool = False
    # Per-action rules for a tool that takes several actions: the actions that
    # need a higher scope than the tool's own, as (action, scope) pairs, and
    # the actions behind the delete gate.
    action_scopes: Tuple[Tuple[str, str], ...] = ()
    destructive_actions: FrozenSet[str] = frozenset()
    # Or, for a tool with no `action`, a test of its arguments: True for a call
    # that belongs behind the delete gate. It is given them as the tool will
    # get them (see is_destructive_call).
    destructive_when: Optional[Callable[[Dict[str, Any]], bool]] = None
    # What a call can move in the house: "device" for a tool that switches,
    # locks or sets a device, "automation" for one that runs an action group,
    # trigger or schedule. A tool that declares it goes through the confirm
    # step (security/confirm_gate.py), so a new one cannot skip it unnoticed.
    actuates: Optional[str] = None
    # Arguments the tool used to take, as (name, why it is refused) pairs. A
    # client that read the old schema may still send one (see drop_retired).
    retired: Tuple[Tuple[str, str], ...] = ()

    @property
    def gated(self) -> bool:
        """True if some call of this tool goes through the delete gate, so the
        tool carries the `confirm` argument."""
        return (self.destructive or bool(self.destructive_actions)
                or self.destructive_when is not None)

    def scope_for(self, args: Optional[Dict[str, Any]] = None) -> str:
        """The scope this call needs: an action's own, or else the tool's."""
        action = (args or {}).get(ACTION_ARG)
        for name, scope in self.action_scopes:
            if action == name:
                return scope
        return self.scope

    def is_destructive_call(self, args: Optional[Dict[str, Any]] = None) -> bool:
        """True if this call goes through the delete gate."""
        if self.destructive_when is not None and self.destructive_when(self._as_used(args or {})):
            return True
        action = (args or {}).get(ACTION_ARG)
        return self.destructive or (isinstance(action, str) and action in self.destructive_actions)

    def drop_retired(self, args: Dict[str, Any]) -> Tuple[Dict[str, Any], Optional[str]]:
        """(the arguments without those the tool no longer takes, None), or
        (the arguments, why) when one of them asks for something. Null, blank,
        false and zero ask for nothing."""
        for name, why in self.retired:
            if name in args and not _asks_for_nothing(args[name]):
                return args, why
        gone = {name for name, _ in self.retired}
        return {k: v for k, v in args.items() if k not in gone}, None

    def _as_used(self, args: Dict[str, Any]) -> Dict[str, Any]:
        """The arguments as the tool will get them: a client may send a list or
        a true as text, and the same text can be spelt many ways. `confirm` is
        left out: the gate reads it itself, as it was sent."""
        try:
            return coerce_to_schema({k: v for k, v in args.items() if k != "confirm"},
                                    self.properties)
        except Exception:       # noqa: BLE001 - the dispatcher then refuses the call for this
            return args

    @property
    def input_schema(self) -> Dict[str, Any]:
        schema: Dict[str, Any] = {"type": "object", "properties": dict(self.properties)}
        if self.required:
            schema["required"] = list(self.required)
        return schema


def _asks_for_nothing(value: Any) -> bool:
    try:
        return not value or not str(value).strip() or float(value) == 0
    except (TypeError, ValueError):
        return False


REGISTRY: Dict[str, ToolSpec] = {}

_ALLOWED_META = {"cacheable", "reads", "invalidates", "sensitive", "redact",
                 "destructive", "refresh_search", "redact_output", "action_scopes",
                 "destructive_actions", "destructive_when", "actuates", "retired"}

# The values `actuates` may take (see ToolSpec.actuates).
ACTUATES = ("device", "automation")

# Added to the description of every tool the confirm step may hold, so that a
# reply which only asks to confirm is not read as the action done.
HELD_NOTE = ("May be held: a reply with confirmationRequired: true means nothing has "
             "happened yet.")


def with_held_note(description: str) -> str:
    """A tool's description with HELD_NOTE after it, as a sentence of its own."""
    return f"{description.rstrip('.')}. {HELD_NOTE}"


# The argument a multi-action tool chooses its action with. action_scopes and
# destructive_actions are keyed on its value.
ACTION_ARG = "action"


def _action_names(name: str, props: Dict[str, Any], values: Iterable[str], what: str):
    """Check that every action named in a per-action rule is one the tool's
    `action` enum offers, so a typo cannot leave an action unguarded."""
    offered = set((props.get(ACTION_ARG) or {}).get("enum") or ())
    unknown = sorted(set(values) - offered)
    if unknown:
        raise ValueError(f"tool {name!r}: {what} names action(s) {unknown} that its "
                         f"'{ACTION_ARG}' argument does not offer")


def _bucket_set(value: Optional[Iterable[str]], what: str, name: str) -> FrozenSet[str]:
    buckets = frozenset(value or ())
    unknown = buckets - BUCKETS - {"*"}
    if unknown:
        raise ValueError(f"tool {name!r}: unknown {what} bucket(s) {sorted(unknown)}")
    return buckets


def tool(name: str, *, description: str, scope: str,
         properties: Optional[Dict[str, Any]] = None,
         required: Iterable[str] = (), **meta):
    """Register the decorated function as the MCP tool `name`.

    A destructive tool gains its `confirm` argument and the gate's wording here,
    so the gate and the advertised contract cannot drift apart. `confirm` is
    declared but NOT required: a missing confirm must reach the gate and get its
    explanatory refusal, not a bare "missing required argument".
    """
    unknown_meta = set(meta) - _ALLOWED_META
    if unknown_meta:
        raise TypeError(f"tool {name!r}: unknown metadata {sorted(unknown_meta)}")
    if scope not in SCOPES:
        raise ValueError(f"tool {name!r}: scope must be one of {SCOPES}, got {scope!r}")

    props = {k: dict(v) for k, v in (properties or {}).items()}
    desc = " ".join(description.split())

    action_scopes = tuple(sorted((meta.get("action_scopes") or {}).items()))
    _action_names(name, props, (a for a, _ in action_scopes), "action_scopes")
    for action, action_scope in action_scopes:
        if action_scope not in SCOPES or SCOPES.index(action_scope) <= SCOPES.index(scope):
            raise ValueError(f"tool {name!r}: action {action!r} must need a scope above "
                             f"{scope!r}, got {action_scope!r}")
        desc = desc.rstrip() + f" The {action} action needs the {action_scope} scope."

    destructive_actions = frozenset(meta.get("destructive_actions") or ())
    _action_names(name, props, destructive_actions, "destructive_actions")
    if meta.get("destructive") and destructive_actions:
        raise ValueError(f"tool {name!r}: destructive=True already gates every action")

    actuates = meta.get("actuates")
    if actuates is not None and actuates not in ACTUATES:
        raise ValueError(f"tool {name!r}: actuates must be one of {ACTUATES}, got {actuates!r}")
    if actuates is not None and scope == "read":
        raise ValueError(f"tool {name!r}: a read tool cannot actuate anything")
    if actuates is not None:
        desc = with_held_note(desc)

    retired = tuple(sorted((meta.get("retired") or {}).items()))
    still_taken = sorted({arg for arg, _ in retired} & set(props))
    if still_taken:
        raise ValueError(f"tool {name!r}: {still_taken} cannot be both taken and retired")

    if meta.get("destructive"):
        from .security import delete_gate
        props["confirm"] = {"type": "boolean",
                            "description": delete_gate.CONFIRM_ARG_DESCRIPTION}
        desc = desc.rstrip() + delete_gate.CONFIRM_DESCRIPTION_SUFFIX
    elif destructive_actions or meta.get("destructive_when"):
        from .security import delete_gate
        listed = (", ".join(sorted(destructive_actions)) if destructive_actions
                  else meta["destructive_when"][0])
        props["confirm"] = {"type": "boolean",
                            "description": (f"Only for {listed}: "
                                            + delete_gate.CONFIRM_ARG_DESCRIPTION)}
        desc = (desc.rstrip() + f" {listed} cannot be undone, so it requires confirm=true "
                "AND the plugin's delete preference to be enabled.")

    def _register(func):
        if name in REGISTRY:
            raise ValueError(f"tool {name!r} is registered twice")
        REGISTRY[name] = ToolSpec(
            name=name,
            description=desc,
            properties=props,
            required=tuple(required),
            scope=scope,
            func=func,
            cacheable=bool(meta.get("cacheable", False)),
            reads=_bucket_set(meta.get("reads"), "reads", name),
            invalidates=_bucket_set(meta.get("invalidates"), "invalidates", name),
            sensitive=bool(meta.get("sensitive", False)),
            redact=bool(meta.get("redact", False)),
            destructive=bool(meta.get("destructive", False)),
            refresh_search=bool(meta.get("refresh_search", False)),
            redact_output=bool(meta.get("redact_output", False)),
            action_scopes=action_scopes,
            destructive_actions=destructive_actions,
            destructive_when=(meta.get("destructive_when") or (None, None))[1],
            actuates=actuates,
            retired=retired,
        )
        return func
    return _register


_loaded = False


def load() -> Dict[str, ToolSpec]:
    """Import every toolset module (which fills REGISTRY) once, and return it."""
    global _loaded
    if not _loaded:
        from . import toolsets  # noqa: F401 — importing registers the tools
        _loaded = True
    return REGISTRY


def spec_for(name: str) -> Optional[ToolSpec]:
    return load().get(name)


# ── Derived views ────────────────────────────────────────────────────────────
# Everything below is computed from REGISTRY, never kept by hand.

def names_in_scope(scope: str) -> FrozenSet[str]:
    return frozenset(n for n, s in load().items() if s.scope == scope)


def _flagged(attr: str) -> FrozenSet[str]:
    return frozenset(n for n, s in load().items() if getattr(s, attr))


def cacheable_names() -> FrozenSet[str]:
    return _flagged("cacheable")


def destructive_names() -> FrozenSet[str]:
    return _flagged("destructive")


def redact_names() -> FrozenSet[str]:
    return _flagged("redact")


def search_refresh_names() -> FrozenSet[str]:
    return _flagged("refresh_search")


def redact_output_names() -> FrozenSet[str]:
    return _flagged("redact_output")


def actuating_names() -> FrozenSet[str]:
    """Every tool that declares `actuates`: the ones the confirm step checks."""
    return frozenset(n for n, s in load().items() if s.actuates)


def clear_all_names() -> FrozenSet[str]:
    return frozenset(n for n, s in load().items() if "*" in s.invalidates)


def reads_of(name: str) -> FrozenSet[str]:
    spec = spec_for(name)
    return spec.reads if spec else frozenset()


def invalidation_map() -> Dict[str, FrozenSet[str]]:
    """mutating tool -> the cacheable tools whose answers it drops."""
    reg = load()
    out: Dict[str, FrozenSet[str]] = {}
    for name, spec in reg.items():
        if not spec.invalidates or "*" in spec.invalidates:
            continue
        victims = frozenset(n for n, s in reg.items()
                            if s.cacheable and s.reads & spec.invalidates)
        if victims:
            out[name] = victims
    return out


def unknown_tool(name: str) -> str:
    """What a call to a tool that is not there is told."""
    return " ".join([f"Unknown tool: {name}"] + ([f"({REPLACED[name]})"] if name in REPLACED else []))
