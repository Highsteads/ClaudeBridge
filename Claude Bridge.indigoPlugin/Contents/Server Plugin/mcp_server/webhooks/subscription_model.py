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
    }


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
            problem = self.conditions_problem()
            if problem:
                d["conditions_problem"] = problem
            if self.duration_seconds is not None and self.duration_seconds > MAX_DWELL_SECONDS:
                d["dwell_note"] = (f"This webhook was made before the {MAX_DWELL_SECONDS}-second "
                                   f"(7-day) limit on duration_seconds and keeps its "
                                   f"{self.duration_seconds} seconds. A new webhook may ask "
                                   f"for 7 days at most.")
        return d

    def conditions_problem(self) -> Optional[str]:
        """Why these conditions are refused now (a regex saved before a
        stricter check), or None. Such a webhook matches nothing, so it never
        fires; the list says so instead of leaving it silently dead."""
        from ..common.state_filter import check_conditions
        try:
            check_conditions(self.conditions)
        except ValueError as exc:
            return (f"{exc}. This webhook matches nothing and will not fire until "
                    f"it is deleted and created again with a pattern that is allowed.")
        except Exception:
            return "its conditions could not be checked, so it matches nothing"
        return None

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
            try:
                entity_id = int(raw_eid)
            except (TypeError, ValueError):
                entity_id = None
                eid_corrupt = True
        sub = cls(
            webhook_url=d.get("webhook_url", ""),
            entity_type=d.get("entity_type", ""),
            conditions=d.get("conditions") or {},
            entity_id=entity_id,
            auth_token=d.get("auth_token", ""),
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
            sub.signing_key = d["signing_key"]
        if d.get("created_at"):
            sub.created_at = d["created_at"]
        if isinstance(d.get("stats"), dict):
            sub.stats.update(d["stats"])
        return sub

    # ------------------------------------------------------------------
    # Delivery-health bookkeeping
    # ------------------------------------------------------------------

    def record_success(self, http_status: int) -> None:
        now = _now_iso()
        self.stats["fires"] += 1
        self.stats["successful_fires"] += 1   # only successes count toward max_fires
        self.stats["last_fired_at"] = now
        self.stats["last_success_at"] = now
        self.stats["last_http_status"] = http_status
        self.stats["consecutive_failures"] = 0

    def record_failure(self, error: str, http_status: Optional[int] = None) -> None:
        now = _now_iso()
        self.stats["fires"] += 1
        self.stats["last_fired_at"] = now
        self.stats["last_failure_at"] = now
        self.stats["errors"] += 1
        self.stats["consecutive_failures"] += 1
        self.stats["last_error"] = error
        if http_status is not None:
            self.stats["last_http_status"] = http_status
        # Auto-quarantine a persistently-failing target so a hostile or dead
        # receiver can't churn the delivery worker indefinitely.
        if self.stats["consecutive_failures"] >= QUARANTINE_AFTER:
            self.enabled = False

    @property
    def quarantined(self) -> bool:
        """Switched off by the failure count, as opposed to off for another
        reason (a corrupt stored entity id fails closed the same way, and
        must stay off)."""
        return (not self.enabled
                and self.stats.get("consecutive_failures", 0) >= QUARANTINE_AFTER)

    def reenable(self) -> None:
        """Lift a quarantine: back on, with a clean failure run."""
        self.enabled = True
        self.stats["consecutive_failures"] = 0

    def record_dropped(self, reason: str) -> None:
        """Record a pre-send DROP that is NOT attributable to this subscription's
        own target — e.g. the GLOBAL webhook rate cap. Updates diagnostics only
        and deliberately does NOT touch consecutive_failures, so one busy
        subscription saturating the shared cap can never auto-quarantine an
        otherwise-healthy subscription (that would be a self-inflicted outage)."""
        self.stats["last_failure_at"] = _now_iso()
        self.stats["last_error"] = reason
