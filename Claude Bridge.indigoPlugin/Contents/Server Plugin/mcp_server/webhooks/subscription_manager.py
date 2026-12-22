"""
Subscription manager — stores subscriptions and evaluates Indigo state changes
against them with transition detection.

Transition detection is the core idea: a subscription fires only when the NEW
state matches its condition AND the OLD state did NOT (a transition INTO match).
That turns "battery below 20%" into a single alert when it crosses the line,
not a flood on every reading while it stays low. Reverting the condition cancels
any pending dwell timer.

Entity dicts are whatever `dict(indigo.Device)` / `dict(indigo.Variable)` yield
(id, name, deviceTypeId, onState, brightness, states{...}, value) — the plugin
passes those straight in, so this module stays pure-dict and unit-testable. Match
conditions reuse CB's existing StateFilter (bare state names, {op: val} comparators);
the special condition {"any_change": true} fires on any change to the entity.

Original ClaudeBridge implementation.
"""

import logging
import threading
from typing import Any, Callable, Dict, Iterable, List, Optional, Tuple

from ..common.state_filter import StateFilter, not_comparable
from ..security.egress_guard import display_url
from .condition_check import missing_everywhere, missing_on
from .blanking import REDACTED, blank, blank_conditions, fingerprint, is_hidden, marker
from .event_model import Event
from .subscription_model import Subscription
from .subscription_store import SubscriptionStore
from .dwell_timer import DwellTimerQueue


def _differs(old: Any, new: Any) -> bool:
    """old != new, except that two NaN readings are the same reading. NaN never
    equals itself, so such a state counted as changed on every device update."""
    if old != old and new != new:
        return False
    return old != new


class NotSaved(OSError):
    """A new webhook could not be written to disk, so it was not kept."""


# Beside its readings and states, what an any_change webhook reports of a
# device. A fixed list: what one webhook sends must not depend on another's.
_ANY_CHANGE_FIELDS = ("errorState", "enabled", "name", "sensorValue", "batteryLevel")


class SubscriptionManager:
    """Thread-safe store + transition-detecting evaluator for subscriptions."""

    def __init__(
        self,
        logger: Optional[logging.Logger] = None,
        store: Optional[SubscriptionStore] = None,
        dispatch_callback: Optional[Callable[[Subscription, Event], None]] = None,
        entity_reader: Optional[Callable[[str, Any], Optional[Dict[str, Any]]]] = None,
        entity_gone: Optional[Callable[[str, Any], bool]] = None,
        every_device: Optional[Callable[[], Iterable[Optional[Dict[str, Any]]]]] = None,
    ):
        self._logger = logger or logging.getLogger(__name__)
        # (entity_type, id) -> the entity as a dict now, or None if it is gone.
        # Read when a dwell timer runs out, so the event sent is checked
        # against the entity as it is then, not as it was when the timer was
        # armed. None (unit tests) sends the armed event unchecked.
        self._entity_reader = entity_reader
        # (entity_type, id) -> True only when it is known that Indigo no longer
        # has it. "Could not tell" is False: a wrong answer here would switch a
        # leak alarm off.
        self._entity_gone = entity_gone
        # Every device as a dict, None for one that could not be read. With it
        # and entity_reader, a stored webhook that nothing in the house can
        # meet is told from one that has had nothing to say.
        self._every_device = every_device
        # Deleted here while the file could not be written: still in the file,
        # so each would be back after a restart until a save works.
        self._unsaved_deletes: set = set()
        self._dispatch: Optional[Callable[[Subscription, Event], None]] = None
        self._subs: Dict[str, Subscription] = {}
        self._lock = threading.Lock()
        # Held across snapshot AND write, so two saves cannot cross: with the
        # snapshot under _lock but the write outside it, an older snapshot
        # could land after a newer one and put back a subscription that had
        # just been deleted.
        self._save_lock = threading.Lock()
        self._store = store
        # What any subscription watches, per entity type: (ids, wildcard).
        # Read on EVERY Indigo change callback, so the plugin can skip building
        # dict(device) for the devices nobody watches. Rebuilt on every change
        # to the set; a quarantine only ever makes it a superset, which costs a
        # wasted conversion and never a missed event.
        self._watch: Dict[str, Tuple[frozenset, bool]] = {}
        # Subscriptions already logged as holding a condition that could not be
        # judged: one line each, not one per change.
        self._not_judged_said: set = set()
        self._dwell: Optional[DwellTimerQueue] = None
        if dispatch_callback:
            self.set_dispatch_callback(dispatch_callback)

    def set_dispatch_callback(self, callback: Callable[[Subscription, Event], None]) -> None:
        """Wire the callback a dwell timer fires when its duration elapses."""
        self._dispatch = callback
        self._dwell = DwellTimerQueue(on_elapsed=self._dwell_elapsed, logger=self._logger)

    def set_entity_reader(self, reader: Callable[[str, Any], Optional[Dict[str, Any]]]) -> None:
        self._entity_reader = reader

    def _dwell_elapsed(self, sub: Subscription, pending: "_PendingDwell") -> None:
        """A dwell timer ran out. Send only if the subscription is still on,
        the entity still exists and the condition still holds, with the state
        as it is now."""
        if not sub.listening or self.get(sub.subscription_id) is not sub:
            return
        event = pending.armed_event
        if self._entity_reader is not None:
            try:
                current = self._entity_reader(sub.entity_type, pending.entity_id)
            except Exception as exc:
                self._logger.warning(f"Webhook {sub.subscription_id}: the {sub.entity_type} "
                                     f"could not be read when its dwell ran out "
                                     f"({type(exc).__name__}), so nothing was sent")
                return
            if current is None:
                return                              # deleted while the timer ran
            try:
                still = StateFilter.matches_state(current, sub.conditions)
            except Exception:
                still = False
            if not still:
                return                              # reverted unseen (quarantine, unwatched field)
            event = pending.build_event(pending.orig, current, sub)
            event.state["dwell_seconds"] = sub.duration_seconds
        if self._dispatch is not None:
            self._dispatch(sub, event)
    # ------------------------------------------------------------------
    # CRUD + persistence
    # ------------------------------------------------------------------

    def _rebuild_watch_locked(self) -> None:
        watch: Dict[str, Tuple[set, bool]] = {}
        for s in self._subs.values():
            if not s.listening:
                continue
            ids, wildcard = watch.get(s.entity_type, (set(), False))
            if s.entity_id is None:
                wildcard = True
            else:
                ids.add(s.entity_id)
            watch[s.entity_type] = (ids, wildcard)
        self._watch = {k: (frozenset(ids), wc) for k, (ids, wc) in watch.items()}

    def watches(self, entity_type: str, entity_id: Any) -> bool:
        """True if a subscription that is on, or waiting to be tried again,
        could fire for this entity."""
        ids, wildcard = self._watch.get(entity_type, (frozenset(), False))
        return wildcard or entity_id in ids

    def add(self, sub: Subscription) -> Subscription:
        with self._lock:
            self._subs[sub.subscription_id] = sub
            self._rebuild_watch_locked()
        if not self._save():
            with self._lock:
                self._subs.pop(sub.subscription_id, None)
                self._rebuild_watch_locked()
            sub.switch_off_for_good()
            raise NotSaved("the webhook could not be saved, so it was not kept")
        self._logger.info(
            f"Webhook subscription added: {sub.subscription_id} "
            f"({sub.entity_type}{':' + str(sub.entity_id) if sub.entity_id is not None else ''}) "
            f"-> {display_url(sub.webhook_url)}"
        )
        return sub

    def delete(self, subscription_id: str) -> bool:
        return self.remove(subscription_id)[0]

    def remove(self, subscription_id: str) -> Tuple[bool, bool]:
        """Delete one. Returns (whether there was one, whether that is saved).
        One that could not be saved is off and gone from the list, but the file
        still has it; asking again tries the save again, as does every later
        save."""
        with self._lock:
            sub = self._subs.pop(subscription_id, None)
            again = sub is None and subscription_id in self._unsaved_deletes
            if sub is not None:
                self._rebuild_watch_locked()
                self._unsaved_deletes.add(subscription_id)
        if sub is None:
            return (True, self._save()) if again else (False, True)
        # Disable the popped object as well as dropping it from the store.
        # Deliveries already sitting in the dispatcher's queue hold a reference
        # to THIS object, and _deliver's only guard is `if not sub.enabled`, so
        # without this a revoked subscription keeps being signed and POSTed to
        # its target after the operator has deleted it. The max_fires/on_expired
        # path pops the same way and is covered by the same line.
        sub.switch_off_for_good()
        # Cancel ALL of this subscription's dwell timers (covers wildcard subs
        # whose timers are keyed by the per-event entity id, not sub.entity_id).
        if self._dwell:
            self._dwell.cancel_subscription(subscription_id)
        saved = self._save()
        self._logger.info(f"Webhook subscription deleted: {subscription_id}")
        return True, saved

    def enable(self, subscription_id: str) -> bool:
        """Re-enable one subscription and clear its failure run. False if there
        is no such subscription."""
        with self._lock:
            sub = self._subs.get(subscription_id)
            if sub is None:
                return False
            sub.reenable()
            self._rebuild_watch_locked()
        self._save()
        self._logger.info(f"Webhook subscription re-enabled: {subscription_id}")
        return True

    def reenable_quarantined(self) -> List[str]:
        """Lift every quarantine (and nothing else that is switched off).
        One whose device or variable is gone stays off. Returns the ids
        re-enabled."""
        self.switch_off_orphans()
        with self._lock:
            lifted = [s for s in self._subs.values() if s.quarantined]
            for s in lifted:
                s.reenable()
            if lifted:
                self._rebuild_watch_locked()
        if lifted:
            self._save()
            self._logger.info(f"Re-enabled {len(lifted)} quarantined webhook subscription(s)")
        return [s.subscription_id for s in lifted]

    def note_quarantined(self, sub: Subscription) -> None:
        """The dispatcher switched a subscription off after repeated failures.
        If it will be tried again by itself, keep watching and keep its dwell
        timers, so nothing that happens meanwhile is missed. Otherwise drop the
        timers (their events may be stale by the time it is switched back on)
        and stop watching for it."""
        if self._dwell and not sub.waiting:
            self._dwell.cancel_subscription(sub.subscription_id)
        with self._lock:
            self._rebuild_watch_locked()
        self._save()

    def switch_off_orphans(self) -> List[str]:
        """Switch off each webhook whose device or variable was deleted while
        nobody was listening, as when the plugin was stopped. Returns the ids
        switched off."""
        if self._entity_gone is None:
            return []
        gone = set()
        for sub in self.list_all():
            what = (sub.entity_type, sub.entity_id)
            if sub.entity_id is None or sub.deleted or what in gone:
                continue
            try:
                if self._entity_gone(*what) is True:
                    gone.add(what)
            except Exception as exc:
                self._logger.debug(f"could not tell whether {what} still exists "
                                   f"({type(exc).__name__}); its webhook is left as it is")
        return [sid for what in sorted(gone) for sid in self.entity_deleted(*what)]

    def entity_deleted(self, entity_type: str, entity_id: Any) -> List[str]:
        """A device or variable was deleted. Its pending dwell timers are
        cancelled, and every subscription scoped to it is switched off with
        last_error 'entity deleted' (left in place, so the owner sees it in
        webhook_list). Returns the ids switched off."""
        try:
            entity_id = int(entity_id)
        except (TypeError, ValueError):
            return []
        with self._lock:
            subs = [s for s in self._subs.values() if s.entity_type == entity_type]
            orphaned = [s for s in subs if s.entity_id == entity_id and not s.deleted]
            for s in orphaned:
                s.switch_off_for_good(
                    f"entity deleted: {entity_type} {entity_id} no longer exists")
            if orphaned:
                self._rebuild_watch_locked()
        if self._dwell:
            for s in subs:
                self._dwell.cancel(s.subscription_id, entity_id)
        for s in orphaned:
            name = s.description or s.subscription_id
            self._logger.warning(f"Webhook '{name}' ({s.subscription_id}) is switched off: the "
                                 f"{entity_type} it watched ({entity_id}) was deleted")
        if orphaned:
            self._save()
        return [s.subscription_id for s in orphaned]

    def get(self, subscription_id: str) -> Optional[Subscription]:
        with self._lock:
            return self._subs.get(subscription_id)

    def problem_with(self, sub: Subscription) -> Optional[str]:
        """Why a webhook that is on cannot fire, or None: its conditions by
        themselves, then against the devices as they are now. A device that
        cannot be read is no reason."""
        why = sub.conditions_problem()
        if why or sub.entity_type != "device" or not sub.listening:
            return why
        conditions = {} if sub.conditions.get("any_change") else sub.conditions
        try:
            if sub.entity_id is not None:
                entity = self._entity_reader and self._entity_reader("device", sub.entity_id)
                why = missing_on(entity, conditions, stored=True) if entity else None
            elif self._every_device is not None:
                why = missing_everywhere(self._every_device(), conditions, stored=True)
        except Exception as exc:
            self._logger.debug(f"webhook {sub.subscription_id}: its device could not be read "
                               f"({type(exc).__name__}), so its conditions were not checked")
        return why

    def describe(self, sub: Subscription) -> Dict[str, Any]:
        """One webhook for a list: no secrets, and what stops it firing."""
        row = sub.to_dict(include_secrets=False)
        why = self.problem_with(sub)
        if why:
            row["conditions_problem"] = why
            if row.get("state") == "working":
                row["state"] = "cannot fire: see conditions_problem"
        return row

    def list_all(self) -> List[Subscription]:
        with self._lock:
            return list(self._subs.values())

    def count(self) -> int:
        with self._lock:
            return len(self._subs)

    def load_from_store(self) -> int:
        if self._store is None:
            return 0
        loaded = self._store.load()
        with self._lock:
            for sub in loaded:
                self._subs[sub.subscription_id] = sub
            self._rebuild_watch_locked()
        if loaded:
            self._logger.debug(f"Loaded {len(loaded)} webhook subscription(s) from disk")
        for sub in loaded:
            problem = self.problem_with(sub)
            if problem:
                name = sub.description or sub.subscription_id
                self._logger.warning(f"Webhook '{name}' ({sub.subscription_id}): {problem}")
        return len(loaded)

    def save(self) -> None:
        self._save()

    def _save(self) -> bool:
        """Write them all to disk. False, and an error in the log, when that failed."""
        if self._store is None:
            self._unsaved_deletes.clear()
            return True
        with self._save_lock:
            with self._lock:
                snapshot = list(self._subs.values())
                deleted = set(self._unsaved_deletes)
            try:
                self._store.save(snapshot)
            except Exception as e:
                self._logger.error(f"Failed to persist webhook subscriptions: {e}")
                return False
            with self._lock:
                self._unsaved_deletes -= deleted
            return True

    def shutdown(self) -> None:
        if self._dwell:
            self._dwell.cancel_all()

    # ------------------------------------------------------------------
    # Evaluation
    # ------------------------------------------------------------------

    def evaluate_device_change(
        self, orig_dev: Dict[str, Any], new_dev: Dict[str, Any]
    ) -> List[Tuple[Subscription, Event]]:
        """Return (sub, event) pairs whose condition just transitioned into match."""
        device_id = new_dev.get("id")
        with self._lock:
            subs = [s for s in self._subs.values()
                    if s.listening and s.entity_type == "device"]
        # A condition may name any top-level field (errorState, enabled ...),
        # so a change to a field some subscription names counts as a change.
        # This only saves work: each subscription is then judged by itself.
        if not self._changed_keys(orig_dev, new_dev, self._condition_fields(subs)):
            return []
        return self._evaluate(subs, orig_dev, new_dev, device_id, self._build_device_event)

    @staticmethod
    def _condition_fields(subs) -> List[str]:
        """Top-level field names the subscriptions' conditions name."""
        fields = set()
        for s in subs:
            if isinstance(s.conditions, dict):
                if s.conditions.get("any_change"):
                    fields.update(_ANY_CHANGE_FIELDS)
                fields.update(str(k) for k in s.conditions
                              if k not in ("any_change", "states"))
        return sorted(fields)

    def evaluate_variable_change(
        self, orig_var: Dict[str, Any], new_var: Dict[str, Any]
    ) -> List[Tuple[Subscription, Event]]:
        """Same transition detection for variables; value change is the trigger."""
        if orig_var.get("value") == new_var.get("value"):
            return []
        var_id = new_var.get("id")
        with self._lock:
            subs = [s for s in self._subs.values()
                    if s.listening and s.entity_type == "variable"]
        return self._evaluate(subs, orig_var, new_var, var_id, self._build_variable_event)

    def _say_not_judged(self, sub: Subscription, entity: Dict[str, Any]) -> None:
        """Log, once for each subscription, that a gt or lt of its met a value
        that is neither a number nor a time. The subscription stays on and the
        condition is not met, as before."""
        if sub.subscription_id in self._not_judged_said:
            return
        for key, condition in sub.conditions.items():
            operator = not_comparable(entity, key, condition)
            if operator:
                self._not_judged_said.add(sub.subscription_id)
                self._logger.warning(
                    f"Webhook {sub.subscription_id}: '{key}' could not be compared with "
                    f"{operator}, because the two are not both numbers or both times. That "
                    f"counts as not met; the webhook stays on")
                return

    def _evaluate(self, subs, orig, new, entity_id, build_event):
        matches: List[Tuple[Subscription, Event]] = []
        for sub in subs:
            if sub.entity_id is not None and sub.entity_id != entity_id:
                continue

            # One webhook's conditions must never stop the others being
            # judged for this change, whatever they hold.
            try:
                if sub.conditions.get("any_change"):
                    # What fires it is what its message lists, and nothing else.
                    event = build_event(orig, new, sub)
                    if event.state.get("changed"):
                        self._emit(sub, event, entity_id, matches, orig, build_event)
                    continue
                new_match = StateFilter.matches_state(new, sub.conditions)
                old_match = StateFilter.matches_state(orig, sub.conditions)
            except Exception as exc:
                self._logger.warning(f"Webhook {sub.subscription_id}: its conditions could "
                                     f"not be judged ({type(exc).__name__}), so it was "
                                     f"skipped for this change")
                continue
            if not new_match:
                self._say_not_judged(sub, new)
            if new_match and not old_match:
                self._emit(sub, build_event(orig, new, sub), entity_id, matches, orig, build_event)
            elif old_match and not new_match:
                if sub.duration_seconds and self._dwell:
                    self._dwell.cancel(sub.subscription_id, entity_id)
        return matches

    def _emit(self, sub, event, entity_id, matches, orig=None, build_event=None):
        """Either fire now, or arm a dwell timer if the subscription is duration-gated."""
        if sub.duration_seconds and self._dwell:
            self._dwell.start(sub, _PendingDwell(event, orig or {}, entity_id, build_event),
                              sub.duration_seconds, entity_id)
        else:
            matches.append((sub, event))

    # ------------------------------------------------------------------
    # Change detection + event building
    # ------------------------------------------------------------------

    @staticmethod
    def _changed_keys(orig: Dict[str, Any], new: Dict[str, Any],
                      extra: Optional[List[str]] = None) -> List[str]:
        changed = []
        for key in ("onState", "onOffState", "brightness", "brightnessLevel", "value",
                    *(extra or [])):
            if key in new and key not in changed and _differs(orig.get(key), new.get(key)):
                changed.append(key)
        o_states = orig.get("states", {}) or {}
        n_states = new.get("states", {}) or {}
        # In the device's own order, so the first one named is always the same.
        for key in [*n_states, *(k for k in o_states if k not in n_states)]:
            if _differs(o_states.get(key), n_states.get(key)):
                changed.append(f"states.{key}")
        return changed

    def _build_device_event(self, orig, new, sub) -> Event:
        device_id = new.get("id")
        name = new.get("name", "Unknown")
        changed = self._changed_keys(orig, new, self._condition_fields([sub]))
        old_state, new_state = {}, {}
        for key in changed:
            if key.startswith("states."):
                sk = key[7:]
                old_state[key] = (orig.get("states", {}) or {}).get(sk)
                new_state[key] = (new.get("states", {}) or {}).get(sk)
            else:
                old_state[key] = orig.get(key)
                new_state[key] = new.get(key)
        primary = changed[0] if changed else "state"
        mark = marker(new_state.get(primary, ""), primary, "device", device_id, primary)
        # Blanked before any text is made from them, so the summary cannot say
        # what the state block hides.
        old_state, new_state = blank(old_state), blank(new_state)
        summary = ", ".join(f"{k}={new_state.get(k)}" for k in changed[:3])
        return Event(
            event_type="device.state_changed",
            dedupe_key=f"indigo:device:{device_id}:{primary}:{mark}",
            entity={"kind": "device", "id": device_id, "name": name,
                    "device_type": new.get("deviceTypeId", "device")},
            state={"changed": changed, "old": old_state, "new": new_state},
            trigger={"subscription_id": sub.subscription_id,
                     "conditions": blank_conditions(sub.conditions)},
            human={"title": f"{name} changed", "summary": f"{name}: {summary}"},
        )

    def _build_variable_event(self, orig, new, sub) -> Event:
        var_id = new.get("id")
        name = new.get("name", "Unknown")
        old_value = orig.get("value")
        new_value = new.get("value")
        # A variable's own name says whether its value is a secret.
        if is_hidden(name, new_value) or is_hidden(name, old_value):
            mark = fingerprint("variable", var_id, new_value)
            old_value, new_value = (REDACTED if v not in (None, "") else v
                                    for v in (old_value, new_value))
        else:
            mark = marker(new_value, name, "variable", var_id)
            old_value, new_value = blank(old_value), blank(new_value)
        return Event(
            event_type="variable.value_changed",
            dedupe_key=f"indigo:variable:{var_id}:value:{mark}",
            entity={"kind": "variable", "id": var_id, "name": name},
            state={"changed": ["value"], "old": {"value": old_value}, "new": {"value": new_value}},
            trigger={"subscription_id": sub.subscription_id,
                     "conditions": blank_conditions(sub.conditions, value_name=name)},
            human={"title": f"{name} changed", "summary": f"{name}: {old_value} -> {new_value}"},
        )


class _PendingDwell:
    """What a dwell timer needs to check the entity again when it runs out."""

    __slots__ = ("armed_event", "orig", "entity_id", "build_event")

    def __init__(self, armed_event, orig, entity_id, build_event):
        self.armed_event = armed_event
        self.orig = orig
        self.entity_id = entity_id
        self.build_event = build_event
