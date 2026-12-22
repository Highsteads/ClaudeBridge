"""
Role-tagged reverse-reference index over a ParsedDb.

Answers "which triggers / schedules / action groups reference entity X, and
in what role?" using the action steps and conditions that the IOM never
exposes. Roles:

  watches                 trigger fires on this device/variable changing; a
                          plugin event trigger whose settings hold the id
                          counts too (heuristic: it reacts to the device,
                          it does not act on it)
  condition_reads         a condition compares this device/variable, or a
                          SCRIPTED condition's source mentions it (the latter
                          heuristic — text match)
  acts_on                 an action step commands this device
  sets                    an action step writes this variable
  executes                an action step runs this action group
  script_reference        the entity's id or quoted name appears in an
                          EMBEDDED script's source (heuristic — text match)
  plugin_config_reference the entity's id appears in a plugin action step's
                          config props (heuristic)
  text_reference          the entity's id is quoted in a message, a value or
                          a setting: a %%d:ID:state%% or %%v:ID%% substitution,
                          or a number in text (heuristic). It is read there,
                          not acted on, but breaks if the entity is deleted

Compound conditions (Type 100) are recursed. Action-group execution chains
are followed transitively (cycle-safe, bounded) so "trigger T acts on device
D via AG A → AG B" comes back with the chain attached.
"""

import re
from dataclasses import dataclass, field, replace
from typing import Any, Dict, List, Set, Tuple

from . import schema
from ...common.id_text import MIN_ID, hits_in

# Bound on AG→AG chain walking; deeper nesting than this is pathological
# (Indigo's own NestedActionLimit default is 20, real databases use 1-2).
MAX_CHAIN_DEPTH = 5

# Entity ids are large random integers. Ignore id-shaped values below this
# floor so ports, delays and percentages never match the heuristics.
MIN_HEURISTIC_ID = MIN_ID

TEXT_ROLE = "text_reference"

# Fields of a step or condition that are not searched for quoted ids: script
# source has its own search (_index_script_source), and a linked script's
# bookmark is encoded bytes.
_NEVER_SEARCHED = ("ScriptSource", "ScriptLink2", "ObjVers", "Class", "Type")

# Fields that hold one id by definition, and the kind each names.
_ID_FIELDS = (("DeviceID", "device"), ("DevID", "device"), ("VarID", "variable"),
              ("ActionGroupID", "action_group"))

# Target kind for a step that goes to every device: ("house_wide", action code).
HOUSE_WIDE = "house_wide"

# How many different things one container does to one target are listed.
_DETAILS_KEPT = 4

# id-shaped numbers inside embedded script source (6-10 digit standalone ints).
_SCRIPT_ID_RE = re.compile(r"(?<![\dA-Za-z_.])(\d{6,10})(?![\dA-Za-z_.])")

# Quoted string literals inside embedded script source. Names are matched only
# inside quotes so a device mentioned in a comment does not count, and every
# literal is pulled out in ONE pass — compiling a pattern per entity name would
# be O(names x source) on every parse.
_QUOTED_RE = re.compile(r'"((?:[^"\\\n]|\\.)*)"|\'((?:[^\'\\\n]|\\.)*)\'')
_ESCAPED_RE = re.compile(r"""\\(["'\\])""")

TargetKey = Tuple[str, int]  # ("device"|"variable"|"action_group", id)


@dataclass
class Reference:
    """One container (trigger/schedule/action group) referencing one target."""

    container_kind: str  # "trigger" | "schedule" | "action_group"
    container_id: int
    role: str
    detail: str = ""
    confidence: str = "exact"  # "exact" | "heuristic"
    details: Tuple[str, ...] = ()  # each thing told in `detail`, when several

    def as_dict(self) -> Dict[str, Any]:
        d: Dict[str, Any] = {
            "entity_type": self.container_kind,
            "id":          self.container_id,
            "role":        self.role,
        }
        if self.detail:
            d["detail"] = self.detail
        if self.confidence != "exact":
            d["confidence"] = self.confidence
        return d


@dataclass
class ReverseIndex:
    """Direct references plus the AG→AG execution graph for chain expansion."""

    direct: Dict[TargetKey, List[Reference]] = field(default_factory=dict)
    # action_group_id -> [(container_kind, container_id), ...] with an
    # execute-action-group step targeting it
    exec_parents: Dict[int, List[Tuple[str, int]]] = field(default_factory=dict)
    # (container_kind, container_id, class) of each step of a class with no table
    undecoded: List[Tuple[str, int, Any]] = field(default_factory=list)
    # Containers that could not be indexed at all
    failed: int = 0

    def add(self, target: TargetKey, ref: Reference) -> None:
        refs = self.direct.setdefault(target, [])
        # Collapse duplicates (same container + role) — a trigger with three
        # "turn on X" steps is one acts_on reference, not three. One that turns
        # X on and later off is one reference that says both.
        for position, existing in enumerate(refs):
            if (existing.container_kind == ref.container_kind
                    and existing.container_id == ref.container_id
                    and existing.role == ref.role):
                # A structured condition and a scripted one share the
                # `condition_reads` role, so whichever happened to be indexed
                # first would otherwise decide the confidence. Decoded always
                # beats text-matched, whatever the order.
                if existing.confidence != "exact" and ref.confidence == "exact":
                    refs[position] = ref
                elif existing.confidence == ref.confidence == "exact":
                    refs[position] = _with_detail(existing, ref.detail)
                return
        refs.append(ref)

    def references_to(self, entity_kind: str, entity_id: int) -> List[Dict[str, Any]]:
        """
        All references to (entity_kind, entity_id) — direct ones, plus
        containers that reach it transitively through AG execution chains.
        """
        direct_refs = self.direct.get((entity_kind, entity_id), [])
        results = [ref.as_dict() for ref in direct_refs]

        for ref in direct_refs:
            if ref.container_kind != "action_group":
                continue
            for parent_kind, parent_id, chain in self._exec_ancestors(ref.container_id):
                entry = ref.as_dict()
                entry["entity_type"] = parent_kind
                entry["id"] = parent_id
                entry["via_action_groups"] = chain
                results.append(entry)
        return results

    def _exec_ancestors(self, ag_id: int) -> List[Tuple[str, int, List[int]]]:
        """
        Containers that (transitively) execute action group `ag_id`.
        Returns (kind, id, chain) with chain = intermediate AG ids ending at
        `ag_id`. Cycle-safe, bounded at MAX_CHAIN_DEPTH.
        """
        found: List[Tuple[str, int, List[int]]] = []
        seen: Set[Tuple[str, int]] = set()
        frontier: List[Tuple[int, List[int]]] = [(ag_id, [ag_id])]
        for _ in range(MAX_CHAIN_DEPTH):
            next_frontier: List[Tuple[int, List[int]]] = []
            for current_ag, chain in frontier:
                for parent_kind, parent_id in self.exec_parents.get(current_ag, []):
                    key = (parent_kind, parent_id)
                    if key in seen:
                        continue
                    seen.add(key)
                    found.append((parent_kind, parent_id, chain))
                    if parent_kind == "action_group":
                        next_frontier.append((parent_id, [parent_id] + chain))
            if not next_frontier:
                break
            frontier = next_frontier
        return found


def _with_detail(ref: Reference, detail: str) -> Reference:
    """`ref` with a second thing it does added to its detail."""
    told = ref.details or ((ref.detail,) if ref.detail else ())
    if not detail or detail in told or len(told) > _DETAILS_KEPT:
        return ref
    told += (detail,)
    text = ", ".join(told[:_DETAILS_KEPT]) + (" and more" if len(told) > _DETAILS_KEPT else "")
    return replace(ref, detail=text, details=told)


def build_reverse_index(parsed) -> ReverseIndex:
    """Build the full index in one pass over a ParsedDb. A record that cannot
    be indexed is counted and left out; it does not cost the rest."""
    index = ReverseIndex()
    known_ids = _known_entity_ids(parsed)
    known_names = _known_entity_names(parsed)

    for kind, records in (("trigger", parsed.triggers), ("schedule", parsed.schedules),
                          ("action_group", parsed.action_groups)):
        for record_id, record in records.items():
            try:
                if kind == "action_group":
                    record = {"Condition": record.get("Condition"), "ActionGroup": record}
                elif kind == "trigger":
                    _index_trigger_event(index, record_id, record, known_ids)
                _index_container(index, kind, record_id, record, known_ids, known_names)
            except Exception:
                index.failed += 1
    return index


def _known_entity_ids(parsed) -> Dict[int, List[str]]:
    """id -> entity KINDS, for the id-shaped-value heuristics.

    A list rather than a single kind. Indigo IDs are unique only WITHIN a
    class (Jay, forums 28-Aug-2026: "the same ID could be used for a device
    and a trigger and an action group and a variable"), so one integer can
    legitimately name two entities. The old flat map kept whichever class was
    loaded last and silently mis-attributed the reference — which matters
    because this heuristic is what a safe-to-delete check leans on. Collisions
    are vanishingly rare with random IDs, so the cost of reporting both is a
    duplicate line, and the cost of guessing is a wrong deletion.
    """
    known: Dict[int, List[str]] = {}

    def remember(entity_id: Any, kind: str) -> None:
        if not isinstance(entity_id, int):
            return
        kinds = known.setdefault(entity_id, [])
        if kind not in kinds:
            kinds.append(kind)

    for dev_id in parsed.device_names:
        remember(dev_id, "device")
    for var_id in parsed.variable_names:
        remember(var_id, "variable")
    for ag_id in parsed.action_groups:
        remember(ag_id, "action_group")
    return known


def _known_entity_names(parsed) -> Dict[str, List[TargetKey]]:
    """name -> [(kind, id), ...], for quoted-name matching in scripts.

    A list for the same reason as the id map: nothing stops a device and an
    action group sharing a name, and names collide far more readily than
    random integers do.
    """
    known: Dict[str, List[TargetKey]] = {}

    def remember(name: Any, kind: str, entity_id: int) -> None:
        if not isinstance(name, str) or not name.strip():
            return
        targets = known.setdefault(name, [])
        if (kind, entity_id) not in targets:
            targets.append((kind, entity_id))

    for dev_id, name in parsed.device_names.items():
        remember(name, "device", dev_id)
    for var_id, name in parsed.variable_names.items():
        remember(name, "variable", var_id)
    for ag_id, record in parsed.action_groups.items():
        if isinstance(record, dict):
            remember(record.get("Name"), "action_group", ag_id)
    return known


def _index_trigger_event(
    index: ReverseIndex, trigger_id: int, trigger: dict,
    known_ids: Dict[int, List[str]]
) -> None:
    """What a trigger WATCHES (its event source)."""
    trigger_class = trigger.get("Class")
    if trigger_class == 501 and isinstance(trigger.get("DeviceID"), int):
        detail = schema.label(schema.DEVICE_STATE_CHANGE_CODES,
                              trigger.get("DeviceStateChange"))
        selector = trigger.get("DeviceStateSelector")
        if selector:
            detail = f"state '{selector}' {detail}"
        index.add(("device", trigger["DeviceID"]),
                  Reference("trigger", trigger_id, "watches", detail=detail))
        _index_values(index, "trigger", trigger_id, trigger.get("DeviceStateValue"),
                      known_ids, TEXT_ROLE, "the value it compares with")
    elif trigger_class == 502 and isinstance(trigger.get("VarID"), int):
        detail = schema.label(schema.VAR_CHANGE_CODES, trigger.get("VarChange"))
        index.add(("variable", trigger["VarID"]),
                  Reference("trigger", trigger_id, "watches", detail=detail))
        _index_values(index, "trigger", trigger_id, trigger.get("VarValue"),
                      known_ids, TEXT_ROLE, "the value it compares with")
    elif trigger_class == 598:
        # The event's own settings: a plugin event that names the device
        # fires when the device changes, so it watches it; it does not act on it.
        _index_values(index, "trigger", trigger_id, trigger.get("MetaProps"),
                      known_ids, "watches", "its settings")
    if trigger_class not in schema.TRIGGER_CLASSES:
        _index_undecoded(index, "trigger", trigger_id, trigger, known_ids, "watches",
                         f"a kind of trigger Claude Bridge does not decode "
                         f"(class {trigger_class})")
        _index_values(index, "trigger", trigger_id, trigger.get("MetaProps"),
                      known_ids, "watches", "its settings")


def _index_container(
    index: ReverseIndex,
    container_kind: str,
    container_id: int,
    container: dict,
    known_ids: Dict[int, List[str]],
    known_names: Dict[str, List[TargetKey]],
) -> None:
    """Conditions + inline action steps of a trigger or schedule record."""
    _index_conditions(index, container_kind, container_id,
                      container.get("Condition"), known_ids, known_names)
    inline_group = container.get("ActionGroup") or {}
    steps = inline_group.get("ActionSteps") if isinstance(inline_group, dict) else None
    _index_action_steps(index, container_kind, container_id, steps or [],
                        known_ids, known_names)


def _index_conditions(
    index: ReverseIndex,
    container_kind: str,
    container_id: int,
    condition: Any,
    known_ids: Dict[int, List[str]],
    known_names: Dict[str, List[TargetKey]],
) -> None:
    """Index one Condition dict, recursing into Type 100 compounds."""
    if not isinstance(condition, dict):
        return
    cond_type = condition.get("Type")

    # A SCRIPTED condition holds its Python right here in the Condition dict.
    # Nothing used to read it, so an entity referenced ONLY by a scripted
    # condition looked unreferenced — the exact shape that makes an orphan
    # sweep delete a live dependency. Keyed on the PRESENCE of ScriptSource,
    # not on the Type code, which no first-party source documents. Falls
    # through to the structured dispatch afterwards rather than returning, so
    # a dict carrying both loses nothing.
    script_source = condition.get("ScriptSource")
    if isinstance(script_source, str) and script_source:
        _index_script_source(index, container_kind, container_id, script_source,
                             known_ids, known_names,
                             role="condition_reads", origin="condition script")

    _index_loose_values(index, container_kind, container_id, condition,
                        ("VarID", "VarID2", "DevID", "ConditionList"), known_ids,
                        "a condition")

    if cond_type == 3:
        for key in ("VarID", "VarID2"):
            var_id = condition.get(key)
            if isinstance(var_id, int) and var_id > 0:
                index.add(("variable", var_id),
                          Reference(container_kind, container_id, "condition_reads"))
    elif cond_type == 7:
        dev_id = condition.get("DevID")
        if isinstance(dev_id, int) and dev_id > 0:
            state = condition.get("DevState") or ""
            index.add(("device", dev_id),
                      Reference(container_kind, container_id, "condition_reads",
                                detail=f"state '{state}'" if state else ""))
    elif cond_type == 100:
        nested = (condition.get("ConditionList") or {}).get("Conditions") or []
        for item in nested:
            _index_conditions(index, container_kind, container_id, item,
                              known_ids, known_names)


def _index_action_steps(
    index: ReverseIndex,
    container_kind: str,
    container_id: int,
    steps: List[Any],
    known_ids: Dict[int, List[str]],
    known_names: Dict[str, List[TargetKey]],
) -> None:
    for step in steps:
        if not isinstance(step, dict):
            continue
        step_class = step.get("Class")
        _index_loose_values(index, container_kind, container_id, step,
                            ("DeviceID", "VarID", "ActionGroupID")
                            + (("MetaProps",) if step_class == schema.ACTION_CLASS_PLUGIN
                               else ())
                            + (("DevID",) if step_class not in schema.ACTION_CLASSES
                               else ()), known_ids, "a step")
        if step_class == schema.ACTION_CLASS_DEVICE \
                and step.get("DeviceAction") in schema.HOUSE_WIDE_ACTIONS:
            code = step["DeviceAction"]
            index.add((HOUSE_WIDE, code),
                      Reference(container_kind, container_id, "acts_on",
                                detail=f"house-wide step: {schema.DEVICE_ACTION_CODES[code]}"))

        if step_class == schema.ACTION_CLASS_DEVICE and isinstance(step.get("DeviceID"), int):
            detail = schema.label(schema.DEVICE_ACTION_CODES, step.get("DeviceAction"))
            index.add(("device", step["DeviceID"]),
                      Reference(container_kind, container_id, "acts_on", detail=detail))

        elif step_class == schema.ACTION_CLASS_THERMOSTAT and isinstance(
                step.get("DeviceID"), int):
            detail = schema.label(schema.THERMOSTAT_ACTION_CODES, step.get("HVACAction"))
            index.add(("device", step["DeviceID"]),
                      Reference(container_kind, container_id, "acts_on", detail=detail))

        elif step_class == schema.ACTION_CLASS_UNIVERSAL and isinstance(
                step.get("DeviceID"), int):
            detail = schema.label(schema.UNIVERSAL_ACTION_CODES, step.get("DeviceAction"))
            index.add(("device", step["DeviceID"]),
                      Reference(container_kind, container_id, "acts_on", detail=detail))

        elif step_class == schema.ACTION_CLASS_VARIABLE and isinstance(step.get("VarID"), int):
            index.add(("variable", step["VarID"]),
                      Reference(container_kind, container_id, "sets"))

        elif step_class == schema.ACTION_CLASS_EXEC_GROUP and isinstance(
                step.get("ActionGroupID"), int):
            ag_id = step["ActionGroupID"]
            index.add(("action_group", ag_id),
                      Reference(container_kind, container_id, "executes"))
            parents = index.exec_parents.setdefault(ag_id, [])
            if (container_kind, container_id) not in parents:
                parents.append((container_kind, container_id))

        elif step_class == schema.ACTION_CLASS_SCRIPT:
            source = step.get("ScriptSource")
            if isinstance(source, str) and source:
                _index_script_source(index, container_kind, container_id,
                                     source, known_ids, known_names)

        elif step_class == schema.ACTION_CLASS_PLUGIN:
            # A plugin step can command a device directly (step-level
            # DeviceID) in addition to whatever its config props reference.
            if isinstance(step.get("DeviceID"), int) and step["DeviceID"] > 0:
                detail = (step.get("TypeLabelPlugin") or step.get("PluginID")
                          or "plugin action")
                index.add(("device", step["DeviceID"]),
                          Reference(container_kind, container_id, "acts_on",
                                    detail=str(detail)))
            _index_values(index, container_kind, container_id, step.get("MetaProps"),
                          known_ids, "plugin_config_reference", "a plugin step's settings")

        elif step_class not in schema.ACTION_CLASSES:
            index.undecoded.append((container_kind, container_id, step_class))
            named = schema.UNDECODED_ACTION_CLASSES.get(step_class)
            _index_undecoded(index, container_kind, container_id, step, known_ids, "acts_on",
                             (f"{named}, " if named else "")
                             + f"a kind of step Claude Bridge does not decode "
                             f"(class {step_class})")


def _index_script_source(
    index: ReverseIndex,
    container_kind: str,
    container_id: int,
    source: str,
    known_ids: Dict[int, List[str]],
    known_names: Dict[str, List[TargetKey]],
    role: str = "script_reference",
    origin: str = "embedded script",
) -> None:
    """Embedded-script heuristic: id-shaped ints and quoted entity names.

    A text match, not a Python parse. An id assembled by concatenation or an
    f-string is missed, and a log line quoting a device name matches. For a
    "is anything still using this?" check that is the safe direction to be
    wrong in, and every reference raised here says `confidence: heuristic`
    with the matched token in `detail` so a caller can tell it from decoded
    structure.
    """
    seen: Set[TargetKey] = set()

    def remember(target: TargetKey, detail: str) -> None:
        if target in seen:
            return
        seen.add(target)
        index.add(target,
                  Reference(container_kind, container_id, role,
                            detail=detail, confidence="heuristic"))

    for match in _SCRIPT_ID_RE.finditer(source):
        candidate = int(match.group(1))
        if candidate < MIN_HEURISTIC_ID:
            continue
        for kind in known_ids.get(candidate, ()):
            remember((kind, candidate), f"id {candidate} found in {origin}")

    for match in _QUOTED_RE.finditer(source):
        literal = match.group(1) if match.group(1) is not None else match.group(2)
        if not literal:
            continue
        if "\\" in literal:
            literal = _ESCAPED_RE.sub(r"\1", literal)
        for target in known_names.get(literal, ()):
            remember(target, f"name '{literal}' found in {origin}")


def _index_undecoded(
    index: ReverseIndex,
    container_kind: str,
    container_id: int,
    record: dict,
    known_ids: Dict[int, List[str]],
    role: str,
    detail: str,
) -> None:
    """A kind of step or trigger this module has no table for still names its
    object in the same field, so it is a use of it; what it does there is not
    known, so it is marked heuristic."""
    for key, kind in _ID_FIELDS:
        ref_id = record.get(key)
        if isinstance(ref_id, int) and kind in known_ids.get(ref_id, ()):
            index.add((kind, ref_id), Reference(container_kind, container_id, role,
                                                detail=detail, confidence="heuristic"))


def _index_values(
    index: ReverseIndex,
    container_kind: str,
    container_id: int,
    value: Any,
    known_ids: Dict[int, List[str]],
    role: str,
    place: str,
) -> None:
    """Text-match heuristic: every known id held in a setting, message or
    value, alone, in a list kept as text, in JSON text or as a key. An id
    inside a substitution (%%d:ID:state%%, %%v:ID%%) is only read there, so it
    is a `text_reference` whatever `role` the rest of the value has."""
    for hit in hits_in(value):
        where = f"setting '{hit.where}'" if hit.where else place
        for kind in known_ids.get(hit.id, ()):
            if hit.substitution and kind != hit.kind:
                continue
            matched = hit.text if hit.substitution else f"id {hit.text}"
            index.add((kind, hit.id),
                      Reference(container_kind, container_id,
                                TEXT_ROLE if hit.substitution else role,
                                detail=f"{matched} found in {where}",
                                confidence="heuristic"))


def _index_loose_values(
    index: ReverseIndex,
    container_kind: str,
    container_id: int,
    record: dict,
    decoded: Tuple[str, ...],
    known_ids: Dict[int, List[str]],
    place: str,
) -> None:
    """Ids quoted anywhere in a step or condition outside the fields already
    `decoded`: a message's text, a variable's new value, a compared value."""
    for key, value in record.items():
        if key not in decoded and key not in _NEVER_SEARCHED:
            _index_values(index, container_kind, container_id, value, known_ids,
                          TEXT_ROLE, f"{place} ({key})")
