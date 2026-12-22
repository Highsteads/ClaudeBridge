"""
MCP tool surface for the outbound webhook subsystem — 3 ADMIN tools.

  webhook_create — register a subscription. Validates the URL through the egress
                   firewall AT CREATE TIME and refuses anything not on the
                   allow-list. Returns the per-subscription HMAC signing key ONCE
                   (it is omitted from every later view, so capture it now).
  webhook_list   — list subscriptions with delivery-health stats. Redacts the
                   bearer token and OMITS the signing key.
  webhook_delete — remove a subscription by id.

All three are classified ADMIN in scope_manager.py — registering an egress target
is a data-leaving-the-house operation, strictly more sensitive than a WRITE.

Original ClaudeBridge implementation.
"""

from typing import Any, Callable, Dict, Iterable, Optional

from ..base_handler import BaseToolHandler
from ...common.names import whole_id
from ...security.egress_guard import CONFIGURE, EgressDenied, display_url, vet_url
from ...webhooks.condition_check import (bare_names, missing_everywhere, missing_on,
                                         never_met)
from ...webhooks.subscription_manager import NotSaved
from ...webhooks.subscription_model import (
    DEFAULT_MAX_BODY_BYTES,
    MAX_DWELL_SECONDS,
    MAX_MAX_BODY_BYTES,
    Subscription,
)

_ALLOWED_ENTITY_TYPES = ("device", "variable")


def _refused(message: str) -> Dict[str, Any]:
    return {"success": False, "argument_refused": True, "error": message}


def auth_token_refusal(token: str) -> Optional[str]:
    """Why this bearer token can never be sent in an HTTP header, or None."""
    if "\r" in token or "\n" in token:
        return "auth_token may not contain a line break"
    try:
        token.encode("latin-1")
    except UnicodeEncodeError:
        return "auth_token may only hold plain characters (no accented letters or symbols)"
    return None


class WebhookHandler(BaseToolHandler):
    """Create/list/delete outbound webhook subscriptions."""

    def __init__(
        self,
        manager: Any,
        allowlist_provider: Callable[[], Any],
        enabled_provider: Optional[Callable[[], bool]] = None,
        logger=None,
        entity_reader: Optional[Callable[[str, int], Optional[Dict[str, Any]]]] = None,
        every_device: Optional[Callable[[], Iterable[Optional[Dict[str, Any]]]]] = None,
    ):
        super().__init__("webhooks", logger)
        self._manager = manager
        self._allowlist = allowlist_provider
        # Feature ships dark — create is refused until the operator enables it.
        # Default the gate CLOSED: a missing enabled_provider must refuse create,
        # never silently re-open the outbound-egress channel.
        self._enabled = enabled_provider or (lambda: False)
        # (entity_type, id) -> the device or variable as a dict, or None when
        # there is none. every_device: all of them, with None for one that could
        # not be read. Left out (unit tests), the checks that need them are not made.
        self._entity_reader = entity_reader
        self._every_device = every_device

    # ------------------------------------------------------------------
    # create
    # ------------------------------------------------------------------

    def create_subscription(
        self,
        webhook_url: str = "",
        entity_type: str = "",
        conditions: Optional[Dict[str, Any]] = None,
        auth_token: str = "",
        verify_ssl: bool = True,
        entity_id: Optional[Any] = None,
        duration_seconds: Optional[Any] = None,
        max_fires: Optional[Any] = None,
        max_body_bytes: Optional[Any] = None,
        description: str = "",
    ) -> Dict[str, Any]:
        try:
            if not self._enabled():
                return {"success": False, "argument_refused": True, "error": "Event Webhooks are disabled. Enable them "
                        "in Plugins -> Claude Bridge -> Configure (and set an egress allow-list)."}
            # A pasted URL often carries a space or newline at either end;
            # trim it (a space inside is still refused when it is vetted).
            if isinstance(webhook_url, str):
                webhook_url = webhook_url.strip()
            if not webhook_url or not isinstance(webhook_url, str):
                return {"success": False, "argument_refused": True, "error": "webhook_url is required"}
            if entity_type not in _ALLOWED_ENTITY_TYPES:
                return {"success": False, "argument_refused": True, "error": "entity_type must be 'device' or 'variable'"}
            if not isinstance(conditions, dict) or not conditions:
                return {"success": False, "argument_refused": True, "error": "conditions must be a non-empty object "
                        "(e.g. {\"onState\": true}, {\"battery\": {\"lt\": 20}}, or {\"any_change\": true})"}
            # any_change fires on every change and short-circuits the transition
            # check, so combining it with a state condition would silently ignore
            # that condition. Refuse the ambiguous combination at create time.
            try:
                conditions = bare_names(conditions)
            except ValueError as exc:
                return _refused(str(exc))
            if conditions.get("any_change") and len(conditions) > 1:
                return {"success": False, "argument_refused": True,
                        "error": "any_change cannot be combined with other conditions"}
            why = never_met(entity_type, conditions)
            if why:
                return _refused(why)

            # numeric coercions, each guarded (CB config-coercion convention)
            eid = self._opt_int(entity_id, "entity_id")
            if isinstance(eid, dict):
                return eid
            dwell = self._opt_int(duration_seconds, "duration_seconds")
            if isinstance(dwell, dict):
                return dwell
            fires = self._opt_int(max_fires, "max_fires")
            if isinstance(fires, dict):
                return fires
            body_cap = self._opt_int(max_body_bytes, "max_body_bytes")
            if isinstance(body_cap, dict):
                return body_cap

            if dwell is not None and dwell > MAX_DWELL_SECONDS:
                return _refused(f"duration_seconds may be at most {MAX_DWELL_SECONDS} (7 days)")
            if dwell is not None and dwell < 1:
                return {"success": False, "argument_refused": True, "error": "duration_seconds must be >= 1"}
            if dwell is not None and conditions.get("any_change"):
                return {"success": False, "argument_refused": True, "error": "duration_seconds cannot be combined with any_change"}
            if fires is not None and fires < 1:
                return {"success": False, "argument_refused": True, "error": "max_fires must be >= 1"}
            if body_cap is None:
                body_cap = DEFAULT_MAX_BODY_BYTES
            body_cap = max(1, min(MAX_MAX_BODY_BYTES, body_cap))

            token = str(auth_token) if auth_token else ""
            why = auth_token_refusal(token)
            if why:
                return _refused(why)

            why = self._entity_refusal(entity_type, eid, conditions)
            if why:
                return _refused(why)

            # ── egress firewall (create-time) ──
            allowlist = self._allowlist()
            # An entry that could not be used may be the very one meant here.
            unused = "".join(f". Not used: {why}" for why in allowlist.rejected[:5])
            if allowlist.is_empty():
                return _refused(f"the webhook allow-list is empty{' of usable entries' if unused else ''}"
                                f", and nothing may be sent to a place that is not on it. The owner "
                                f"can add one to Egress allow-list in {CONFIGURE}{unused}")
            try:
                vetted = vet_url(webhook_url, allowlist, resolve=True)
            except EgressDenied as e:
                return _refused(f"refused: {e}{unused}")

            # Strict tri-state: ONLY an explicit boolean False disables TLS
            # verification. Any other value — the string "false", "", 0, None —
            # must NOT silently turn verification off, so it defaults to verify.
            verify = verify_ssl is not False

            sub = Subscription(
                webhook_url=webhook_url,
                entity_type=entity_type,
                conditions=conditions,
                entity_id=eid,
                auth_token=token,
                verify_ssl=verify,
                duration_seconds=dwell,
                max_fires=fires,
                max_body_bytes=body_cap,
                description=description or "",
            )
            try:
                self._manager.add(sub)
            except NotSaved as exc:
                return _refused(f"{exc}. The Claude Bridge log says why; put that right and "
                                f"create it again")
            self.info_log(f"created {sub.subscription_id} -> {display_url(webhook_url)}")
            if not verify:
                self.warning_log(
                    f"subscription {sub.subscription_id} created with verify_ssl=False — "
                    f"the receiver's TLS cert/hostname will NOT be validated; a network "
                    f"MITM between here and the target could read the payload and any bearer token")

            return {
                "success": True,
                "subscription_id": sub.subscription_id,
                # One-time reveal — the receiver verifies HMAC with this; it is
                # never shown again (webhook_list omits it).
                "signing_key": sub.signing_key,
                "signature_scheme": "HMAC-SHA256 over (X-ClaudeBridge-Timestamp + '.' + raw_body), "
                                    "hex, sent as X-ClaudeBridge-Signature: sha256=<hex>",
                "vetted_ips_at_create": [str(ip) for ip in vetted],
                # Shown in full only here: everywhere else the path and query
                # are masked, since for many receivers they are the credential.
                "webhook_url": webhook_url,
                "note": ("Store signing_key now — it is shown only once. Lists and logs "
                         "show the webhook URL's host only."),
                "subscription": sub.to_dict(include_secrets=False),
            }
        except Exception as e:
            return self.handle_exception(e, "create_subscription")

    # ------------------------------------------------------------------
    # list / delete
    # ------------------------------------------------------------------

    def list_subscriptions(self, subscription_id: Optional[str] = None) -> Dict[str, Any]:
        try:
            if subscription_id:
                sub = self._manager.get(subscription_id)
                if sub is None:
                    return {"success": False, "argument_refused": True, "error": f"no subscription {subscription_id!r}"}
                return {"success": True, "subscription": self._manager.describe(sub)}
            subs = self._manager.list_all()
            return {
                "success": True,
                "count": len(subs),
                "subscriptions": [self._manager.describe(s) for s in subs],
            }
        except Exception as e:
            return self.handle_exception(e, "list_subscriptions")

    def delete_subscription(self, subscription_id: str = "") -> Dict[str, Any]:
        try:
            if not subscription_id:
                return {"success": False, "argument_refused": True, "error": "subscription_id is required"}
            found, saved = self._manager.remove(subscription_id)
            if found:
                self.info_log(f"deleted {subscription_id}")
                reply = {"success": True, "deleted": subscription_id, "persisted": saved}
                if not saved:
                    reply["warning"] = ("The webhook is off now and sends nothing, but the change "
                                        "could not be saved, so it may come back after a "
                                        "restart. The Claude Bridge log says why. Call "
                                        "webhook_delete with this id again to try the save again.")
                return reply
            return {"success": False, "argument_refused": True, "error": f"no subscription {subscription_id!r}"}
        except Exception as e:
            return self.handle_exception(e, "delete_subscription")

    # ------------------------------------------------------------------
    # helpers
    # ------------------------------------------------------------------

    def _entity_refusal(self, entity_type: str, eid: Optional[int],
                        conditions: Dict[str, Any]) -> Optional[str]:
        """Why nothing in this house could ever fire it, or None."""
        what = f"{entity_type} {eid}" if eid is not None else "the devices"
        try:
            if eid is None:
                if entity_type != "device" or self._every_device is None:
                    return None
                return missing_everywhere(self._every_device(), conditions)
            if self._entity_reader is None:
                return None
            entity = self._entity_reader(entity_type, eid)
            if entity is None:
                return f"there is no {entity_type} with id {eid}"
            if entity_type != "device":
                return None
            return missing_on(entity, conditions)
        except Exception as exc:
            return (f"could not check {what} just now ({type(exc).__name__}), so nothing was "
                    f"created. Try again in a moment")

    @staticmethod
    def _opt_int(value: Any, name: str):
        """Coerce an optional int; return None if absent, or an error dict if bad."""
        if value is None or value == "":
            return None
        if name.endswith("_id"):
            oid = whole_id(value)
            if oid is not None:
                return oid
            return {"success": False, "argument_refused": True,
                    "error": f"{name} must be an integer — give the numeric ID, not a name, got {value!r}"}
        # bool is an int subclass: a JSON true became id 1 / one fire / one
        # second. And int(2.7) is 2, silently. Both are refused.
        if isinstance(value, bool):
            return {"success": False, "argument_refused": True, "error": f"{name} must be an integer, got {value!r}"}
        if isinstance(value, float):
            if value.is_integer():
                return int(value)
            return {"success": False, "argument_refused": True, "error": f"{name} must be a whole number, got {value!r}"}
        try:
            return int(str(value).strip())
        except (TypeError, ValueError):
            return {"success": False, "argument_refused": True, "error": f"{name} must be an integer, got {value!r}"}
