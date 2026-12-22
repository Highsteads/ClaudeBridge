"""
Subscription model — what to watch, where to deliver, and delivery health.

A Subscription pairs a match condition (entity + StateFilter conditions) with a
delivery target (an approved webhook URL + signing key + optional bearer token)
and tracks per-subscription delivery statistics. Deliveries are ALWAYS HMAC-signed
with the per-subscription signing key; the bearer token is an optional extra.

Original ClaudeBridge implementation (concept inspired by mlamoure's
indigo-mcp-server, which ships no licence — nothing copied). Pure stdlib.

SECURITY: `to_dict(include_secrets=False)` is the display/list form — it redacts
the bearer token to "***" and OMITS the signing key entirely, so neither can
leak through a tool result or the admin web page. Only the on-disk store calls
`to_dict(include_secrets=True)`, and that file is 0600 + gitignored.
"""

import secrets
import threading
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from ..common.names import whole_id
from ..security.egress_guard import display_url
from .event_model import new_event_id

# Body-size guards: refuse to deliver an oversized payload rather than truncate it.
DEFAULT_MAX_BODY_BYTES = 64 * 1024
MAX_MAX_BODY_BYTES = 1024 * 1024
# Consecutive failed EVENTS before a subscription auto-quarantines itself. The
# dispatcher records one failure per event, after its last retry.
QUARANTINE_AFTER = 5
# Longest dwell a subscription may ask for (7 days). threading.Timer dies on a
# value past TIMEOUT_MAX, and a dwell of weeks is a mistake anyway.
MAX_DWELL_SECONDS = 7 * 24 * 3600
# A webhook stored before that limit keeps the dwell it was made with (audit
# E5): only a value no timer can hold is refused when the store is read.
STORED_MAX_DWELL_SECONDS = int(threading.TIMEOUT_MAX)


def optional_whole_number(value: Any, name: str, minimum: int = 1,
                          maximum: Optional[int] = None) -> Optional[int]:
    """None for absent, else a whole number in range; ValueError otherwise.
    A stored record goes through this too, so a hand-edited "600" or 1e12
    cannot reach a timer as a string or an overflow."""
    if value is None or value == "":
        return None
    if isinstance(value, bool):
        raise ValueError(f"{name} must be a whole number, got {value!r}")
    if isinstance(value, float):
        if not value.is_integer():
            raise ValueError(f"{name} must be a whole number, got {value!r}")
        value = int(value)
    try:
        number = int(str(value).strip())
    except (TypeError, ValueError):
        raise ValueError(f"{name} must be a whole number, got {value!r}") from None
    if number < minimum:
        raise ValueError(f"{name} must be at least {minimum}, got {number}")
    if maximum is not None and number > maximum:
        raise ValueError(f"{name} may be at most {maximum}, got {number}")
    return number


def _now_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _fresh_stats() -> Dict[str, Any]:
    return {
        "fires": 0,
        "successful_fires": 0,   # only successes count toward max_fires
        "last_fired_at": None,
        "last_success_at": None,
        "last_failure_at": None,
        "last_http_status": None,
        "consecutive_failures": 0,
        "errors": 0,
        "last_error": None,
        "unsendable_in_a_row": 0,   # too large, or cannot be put into a request
        "switched_off": None,    # why, when the dispatcher or a delete did it: see below
    }


# stats["switched_off"]. A run of passing faults lifts itself when a trial
# message gets through. The other two stay until a person acts.
OFF_PASSING, OFF_REFUSED, OFF_DELETED = "passing", "refused", "deleted"

_MENU = "Plugins > Claude Bridge > Re-enable Quarantined Event Webhooks"


@dataclass
class Subscription:
    """A single watch->deliver rule."""

    webhook_url: str
    entity_type: str                                   # "device" | "variable"
    conditions: Dict[str, Any] = field(default_factory=dict)
    entity_id: Optional[int] = None                    # None = all entities of the type
    auth_token: str = ""                               # optional extra bearer; redacted on display
    verify_ssl: bool = True
    duration_seconds: Optional[int] = None             # dwell: condition must hold this long
    max_fires: Optional[int] = None                    # auto-delete after this many deliveries
    max_body_bytes: int = DEFAULT_MAX_BODY_BYTES
    description: str = ""
    enabled: bool = True                               # auto-quarantine flips this off
    subscription_id: str = field(default_factory=new_event_id)
    # Per-subscription HMAC key — generated once, revealed once at create, then
    # omitted from every display. Never regenerated (would break the receiver).
    signing_key: str = field(default_factory=lambda: secrets.token_urlsafe(32))
    created_at: str = field(default_factory=_now_iso)
    stats: Dict[str, Any] = field(default_factory=_fresh_stats)
    # What the dispatcher is holding for this webhook. Kept in memory only.
    retry_at: Optional[float] = None                   # wall clock time of the next try
    held: int = 0                                      # messages waiting for it
    # The dispatcher notes an outcome on its own thread while a delete can come
    # from another, and nothing noted after a delete may undo it.
    _lock: Any = field(default_factory=threading.Lock, init=False, repr=False, compare=False)

    # ------------------------------------------------------------------
    # Serialisation
    # ------------------------------------------------------------------

    def to_dict(self, include_secrets: bool = False) -> Dict[str, Any]:
        """Serialise. With include_secrets=False (default) the bearer token is
        redacted and the signing key omitted — safe for tool output and the web UI."""
        # For many receivers (Slack, Discord, IFTTT) the path or query of the
        # URL IS the credential, so the display form shows the scheme and host
        # only. The full URL is kept on disk and shown once, at create.
        d = {
            "subscription_id": self.subscription_id,
            "webhook_url": self.webhook_url if include_secrets else display_url(self.webhook_url),
            "entity_type": self.entity_type,
            "entity_id": self.entity_id,
            "conditions": self.conditions,
            "verify_ssl": self.verify_ssl,
            "duration_seconds": self.duration_seconds,
            "max_fires": self.max_fires,
            "max_body_bytes": self.max_body_bytes,
            "description": self.description,
            "enabled": self.enabled,
            "created_at": self.created_at,
            "stats": dict(self.stats),
        }
        if include_secrets:
            d["auth_token"] = self.auth_token
            d["signing_key"] = self.signing_key
        else:
            d["auth_token"] = "***" if self.auth_token else ""
            d["state"] = self.state_line()
            problem = self.conditions_problem()
            if problem:
                d["conditions_problem"] = problem
            if self.duration_seconds is not None and self.duration_seconds > MAX_DWELL_SECONDS:
                d["dwell_note"] = (f"This webhook was made before the {MAX_DWELL_SECONDS}-second "
                                   f"(7-day) limit on duration_seconds and keeps its "
                                   f"{self.duration_seconds} seconds. A new webhook may ask "
                                   f"for 7 days at most.")
        return d

    def state_line(self) -> str:
        """How the webhook is doing and how to put it right, in plain words."""
        failed = self.stats.get("consecutive_failures", 0)
        error = self.stats.get("last_error") or "no reason was recorded"
        why = self.stats.get("switched_off")
        again = ""
        if self.retry_at is not None:
            again = datetime.fromtimestamp(self.retry_at).strftime("%H:%M")
        held = "" if not self.held else (
            " 1 message is held for it." if self.held == 1 else
            f" {self.held} messages are held for it.")
        if self.enabled:
            if again:
                return f"waiting to try again at {again}: {error}.{held}"
            unsent = self.stats.get("unsendable_in_a_row", 0)
            if unsent > 1:
                return (f"on, but not sending: none of the last {unsent} messages could be "
                        f"sent. The reason: {error}.")
            if failed:
                return f"working, but the last message did not get through: {error}."
            last_failure = self.stats.get("last_failure_at") or ""
            if last_failure > (self.stats.get("last_success_at") or ""):
                return f"working, but the last message was not sent: {error}."
            return "working"
        if self.waiting:
            start = (f"waiting to try again at {again}" if again else
                     "waiting for the next message, which will be sent as a trial")
            return (f"{start}: switched off for now after {failed} failed messages in a row "
                    f"({error}).{held} It comes back by itself when a message gets through. "
                    f"To try now, choose {_MENU}.")
        if why == OFF_DELETED:
            return f"switched off: {error}. Delete this webhook; it cannot be put right."
        if self.quarantined:
            return (f"switched off after {failed} failed messages in a row ({error}). It stays "
                    f"off until you put the receiver right and choose {_MENU}.")
        reason = self.stats.get("last_error") or "its stored settings could not be read"
        return f"switched off: {reason}. Delete this webhook and create it again."

    def conditions_problem(self) -> Optional[str]:
        """Why these conditions can never be met (a regex saved before a
        stricter check, a word as a limit), or None. Such a webhook never
        fires; the list says so instead of leaving it silently dead."""
        from .condition_check import never_met
        if isinstance(self.conditions, dict) and self.conditions.get("any_change"):
            return None                       # fires on any change, whatever stands beside it
        try:
            why = never_met(self.entity_type, self.conditions, stored=True)
        except Exception:
            return "its conditions could not be checked, so it matches nothing"
        return why and (f"{why.rstrip('.')}. This webhook matches nothing and will not fire until "
                        f"it is deleted and created again with a condition that can be met.")

    @classmethod
    def from_dict(cls, d: Dict[str, Any]) -> "Subscription":
        """Rehydrate from a persisted record (include_secrets=True form). Missing
        keys fall back to defaults so older/partial records still load."""
        # Coerce entity_id defensively. Distinguish an explicitly absent id
        # (None / "" -> wildcard, intended) from a PRESENT-but-corrupt id. A
        # corrupt scoped id must NOT silently widen to a wildcard firehose that
        # delivers every entity of the type — fail closed by disabling the sub.
        raw_eid = d.get("entity_id")
        eid_corrupt = False
        if raw_eid in (None, ""):
            entity_id = None
        else:
            entity_id = whole_id(raw_eid)
            eid_corrupt = entity_id is None
        conditions = d.get("conditions")
        if conditions is None:
            conditions = {}
        elif not isinstance(conditions, dict):
            # Skipped, with a copy of the file kept. Let in, it broke the
            # judging of every other webhook on the same kind of thing.
            raise ValueError(f"its conditions are not an object but a "
                             f"{type(conditions).__name__}")
        sub = cls(
            webhook_url=d.get("webhook_url", ""),
            entity_type=d.get("entity_type", ""),
            conditions=conditions,
            entity_id=entity_id,
            # A hand-edited number would break every message of this webhook.
            auth_token=str(d.get("auth_token") or ""),
            verify_ssl=bool(d.get("verify_ssl", True)),
            duration_seconds=optional_whole_number(d.get("duration_seconds"), "duration_seconds",
                                                  maximum=STORED_MAX_DWELL_SECONDS),
            max_fires=optional_whole_number(d.get("max_fires"), "max_fires"),
            max_body_bytes=int(d.get("max_body_bytes", DEFAULT_MAX_BODY_BYTES)),
            description=d.get("description", ""),
            # A corrupt scoped id fails closed regardless of the stored flag.
            enabled=bool(d.get("enabled", True)) and not eid_corrupt,
        )
        if d.get("subscription_id"):
            sub.subscription_id = d["subscription_id"]
        if d.get("signing_key"):
            sub.signing_key = str(d["signing_key"])
        if d.get("created_at"):
            sub.created_at = d["created_at"]
        if isinstance(d.get("stats"), dict):
            sub.stats.update(d["stats"])
        return sub

    # ------------------------------------------------------------------
    # Delivery-health bookkeeping
    # ------------------------------------------------------------------

    def record_success(self, http_status: int, counted: bool = False) -> None:
        """A message got through. counted: it had already been recorded as a
        failed one, so it is not a second message. A switch-off by passing
        faults ends here."""
        now = _now_iso()
        if not counted:
            self.stats["fires"] += 1
        with self._lock:
            if self.waiting:                  # not one deleted or refused meanwhile
                self.enabled = True
                self.stats["switched_off"] = None
        self.stats["successful_fires"] += 1   # only successes count toward max_fires
        self.stats["last_fired_at"] = now
        self.stats["last_success_at"] = now
        self.stats["last_http_status"] = http_status
        self.stats["consecutive_failures"] = 0
        self.stats["unsendable_in_a_row"] = 0

    def record_failure(self, error: str, http_status: Optional[int] = None,
                       passing: bool = False, counted: bool = False) -> None:
        """One failed message. passing: the fault may clear by itself (no
        network, a busy receiver), as opposed to a refusal. counted: it is
        already in the number of messages."""
        now = _now_iso()
        if not counted:
            self.stats["fires"] += 1
        self.stats["last_fired_at"] = now
        self.stats["errors"] += 1
        self.stats["consecutive_failures"] += 1
        self._note_fault(error)
        if http_status is not None:
            self.stats["last_http_status"] = http_status
        # Auto-quarantine a persistently-failing target so a hostile or dead
        # receiver can't churn the delivery worker indefinitely.
        with self._lock:
            if (self.stats["consecutive_failures"] >= QUARANTINE_AFTER
                    and self.stats.get("switched_off") != OFF_DELETED):
                self.enabled = False
                self.stats["switched_off"] = OFF_PASSING if passing else OFF_REFUSED

    def record_retry_failed(self, error: str, http_status: Optional[int] = None) -> None:
        """A message already recorded as failed has failed again."""
        self._note_fault(error)
        if http_status is not None:
            self.stats["last_http_status"] = http_status

    def _note_fault(self, error: str, unsendable: bool = False) -> None:
        """What went wrong last. state_line gives it as the reason for a run of
        messages that could not be sent, so any other fault ends that run."""
        self.stats["last_failure_at"] = _now_iso()
        self.stats["last_error"] = error
        run = self.stats["unsendable_in_a_row"]
        self.stats["unsendable_in_a_row"] = run + 1 if unsendable else 0

    @property
    def waiting(self) -> bool:
        """Switched off by passing faults, so it is tried again by itself."""
        return not self.enabled and self.stats.get("switched_off") == OFF_PASSING

    @property
    def listening(self) -> bool:
        """Whether changes in the house still concern it. One that is waiting
        does listen: its messages are held rather than lost."""
        return self.enabled or self.waiting

    @property
    def deleted(self) -> bool:
        """It, or what it watched, was deleted: nothing brings it back."""
        return not self.enabled and self.stats.get("switched_off") == OFF_DELETED

    @property
    def quarantined(self) -> bool:
        """Switched off by the failure count, as opposed to off for another
        reason (a corrupt stored entity id fails closed the same way, and
        must stay off)."""
        return (not self.enabled and self.stats.get("switched_off") != OFF_DELETED
                and self.stats.get("consecutive_failures", 0) >= QUARANTINE_AFTER)

    def switch_off_for_good(self, reason: Optional[str] = None) -> None:
        """Deleted, or what it watched was. Nothing brings it back."""
        with self._lock:
            self.enabled = False
            self.stats["switched_off"] = OFF_DELETED
            if reason:
                self.stats["last_error"] = reason

    def reenable(self) -> None:
        """Lift a quarantine: back on, with a clean failure run."""
        self.enabled = True
        self.stats["consecutive_failures"] = 0
        self.stats["switched_off"] = None

    def record_dropped(self, reason: str) -> None:
        """Record a message that was not sent for a reason that is NOT this
        subscription's target: the GLOBAL webhook rate cap. Updates diagnostics only
        and deliberately does NOT touch consecutive_failures, so one busy
        subscription saturating the shared cap can never auto-quarantine an
        otherwise-healthy subscription (that would be a self-inflicted outage)."""
        self._note_fault(reason)

    def record_unsendable(self, reason: str) -> None:
        """A message that trying again cannot help: too large, or it cannot be
        put into a request. Not the target's fault, so the webhook stays on, as
        the next may be fit to send, and counts them so the list can say when
        none has been."""
        self._note_fault(reason, unsendable=True)
