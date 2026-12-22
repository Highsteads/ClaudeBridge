"""
Per-token scope management for Claude Bridge.

Indigo Web Server already authenticates the bearer token against secrets.json
before the request reaches the plugin. This module adds a *second* layer on
top: which tools is each token allowed to invoke?

Configuration file (optional):
    ~/.../Preferences/Plugins/com.clives.indigoplugin.claudebridge/scopes.json

Format (forward-compatible — fields can be omitted):
    {
        "default_scopes": ["read"],
        "tokens": {
            "<bearer-token>": {
                "name":   "claude-code",
                "scopes": ["read", "write", "admin"]
            },
            "<other-token>": {
                "name":   "phone-app",
                "scopes": ["read"]
            }
        }
    }

Behaviour (revised 06-Jun-2026 — fail-closed once configured):
    * If NO scopes.json exists when the plugin starts, the plugin is in the
      stock single-token state: every authenticated token gets full access
      (read+write+admin) and a WARNING says so in plain words. The IWS bearer
      token is still the gate. A file that was there earlier in the run and
      has gone keeps the scopes it gave (ERROR), never back to full access.
    * If scopes.json EXISTS (the operator has opted into scoping) the gate is
      enforced strictly:
        - a token listed in "tokens" gets exactly its scopes (an explicit
          empty list ``[]`` means deny-all, not "fall back to default");
        - a listed token with no "scopes", or whose entry is not an object,
          gets NO scopes (WARNING naming the entry, never the key);
        - an entry still holding the starter file's placeholder admits nothing;
        - a token NOT listed gets "default_scopes" only if that key was
          explicitly provided, otherwise it is denied;
        - a malformed/unreadable file never silently widens access — the
          whole file is checked before anything changes, a prior good config
          is kept exactly, and a broken first load degrades to read-only with
          an ERROR (not to full admin).

Each built-in tool declares its scope (read / write / admin) in the tool
registry (mcp_server/registry.py); it is matched against the token's scopes and
a missing scope raises ScopeDenied. Anything not in the registry and not a
classified plugin-provided tool fails closed to admin.
"""

from __future__ import annotations

import json
import logging
import os
import threading
from typing import Dict, List, NamedTuple, Optional, Set


# The fields a token entry may carry. Anything else is named in a WARNING.
TOKEN_ENTRY_FIELDS = ("name", "scopes")

# Said at WARNING on every load that finds no scopes.json at all.
UNCONFIGURED_MESSAGE = (
    "There is no scopes.json, so every access key in Indigo's secrets.json has full "
    "access to Claude Bridge: read, write and admin. To give keys their own "
    "permissions, choose Plugins > Claude Bridge > Create Starter scopes.json."
)

HOW_TO_STOP = ("To go back to having no scopes.json on purpose, where every key has full access, "
               "choose Plugins > Claude Bridge > Stop Using scopes.json.")


def is_placeholder_key(token) -> bool:
    """True for a key that is a published placeholder rather than a real key:
    the starter file's REPLACE_WITH_... strings, and the <bearer-token> form
    the documentation uses. Such a string is public, so an entry holding one
    must never admit anything."""
    t = str(token or "").strip()
    return t.upper().startswith("REPLACE_WITH") or (t.startswith("<") and t.endswith(">"))


class _ScopeState(NamedTuple):
    """Everything a lookup reads, replaced in one assignment on reload."""
    tokens: Dict[str, Dict]
    default: List[str]
    configured: bool
    default_explicit: bool


# ─── Tool classification ─────────────────────────────────────────────────────
#
# Every built-in tool declares its scope where it is defined (mcp_server/
# toolsets/, via the @tool decorator in mcp_server/registry.py). Nothing is
# listed here by hand any more: until 3.0 these were three literal sets kept in
# step with the handler, and a tool missing from all three failed closed to
# admin with only a startup log line to say so.
#
#   read  — pure queries, no state change
#   write — modify Indigo state
#   admin — destructive, irreversible, code execution, plugin lifecycle,
#           physical security, and data leaving the house
#
# READ_TOOLS / WRITE_TOOLS / ADMIN_TOOLS remain importable names (derived on
# access, see __getattr__ below) for anything that reads them.

_SCOPE_SETS = {"READ_TOOLS": "read", "WRITE_TOOLS": "write", "ADMIN_TOOLS": "admin"}


def __getattr__(name: str):
    if name in _SCOPE_SETS:
        from .. import registry
        return set(registry.names_in_scope(_SCOPE_SETS[name]))
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


# Plugin-provided tools (v2.26.0). They are registered at runtime from other
# plugins' manifests, so they cannot appear in the static sets above. Each is
# classified when it is registered — "admin" when its manifest asks for an admin
# key, else "read" or "write" from the manifest's write flag — and the audit
# counts them as classified. A name in this map that also appears
# in a static set is impossible by construction (the manager skips names that
# collide with built-ins), and the static sets win if it ever happens.
_DYNAMIC_SCOPES: Dict[str, str] = {}
_DYNAMIC_ALLOWED = ("read", "write")


def register_dynamic_scope(tool_name: str, scope: str) -> None:
    """Classify a runtime-registered tool. Anything but read/write fails
    closed to admin — a provider cannot grant itself a lower bar than the
    manifest allows, and a typo must not open a write to a read token."""
    _DYNAMIC_SCOPES[tool_name] = scope if scope in _DYNAMIC_ALLOWED else "admin"


def unregister_dynamic_scopes(tool_names) -> None:
    for name in list(tool_names or ()):
        _DYNAMIC_SCOPES.pop(name, None)


def dynamic_scope_names() -> Set[str]:
    return set(_DYNAMIC_SCOPES)


def required_scope_for(tool_name: str, tool_args: Optional[Dict] = None) -> str:
    """Return the scope name required to invoke *tool_name* (fail-closed).

    With the call's arguments, an action that needs more than the tool's own
    scope counts (device_control's reset_energy needs admin). The registry
    wins over a dynamic (plugin-provided) classification — the external-tool
    manager already refuses a name that collides with a built-in.
    """
    from .. import registry
    spec = registry.spec_for(tool_name)
    if spec is not None:
        return spec.scope_for(tool_args)
    if tool_name in _DYNAMIC_SCOPES:
        return _DYNAMIC_SCOPES[tool_name]
    # Unknown — fail closed, so nothing can reach a read/write token until it
    # is declared somewhere that classifies it.
    return "admin"


def scopes_offering(tool_name: str) -> Set[str]:
    """Every scope that lets a key call *tool_name* at all: the tool's own, and
    those its actions ask for. Used to leave out of a key's tool list what the
    key could never run; an unknown tool counts as admin only. confirm is
    offered to every key, since each may have a call held."""
    from .. import registry
    spec = registry.spec_for(tool_name)
    out = {required_scope_for(tool_name)}
    if spec is not None:
        out.update(scope for _, scope in spec.action_scopes)
    if tool_name in registry.CARRIES_OUT_OTHER_CALLS:
        out.update(registry.SCOPES)
    return out


# ─── Errors ──────────────────────────────────────────────────────────────────

class ScopeDenied(Exception):
    """Raised when a token lacks the scope needed to call a tool."""

    def __init__(self, tool: str, required: str, granted: Set[str],
                 action: Optional[str] = None):
        self.tool     = tool
        self.required = required
        # Fit to show: a mis-nested scopes.json can put a key among the scopes,
        # and this reaches the reply, the event log and the change log.
        self.granted  = _shown(sorted(granted))
        what = f"Tool '{tool}' action '{action}'" if action else f"Tool '{tool}'"
        super().__init__(
            f"{what} requires scope '{required}'; "
            f"token has {self.granted or ['<none>']}"
        )


# ─── Manager ─────────────────────────────────────────────────────────────────


def _shown(scopes) -> List[str]:
    """Scope names fit to log or show: the ones this server knows, then one
    "N unknown" marker for the rest. An unknown name is never shown, because a
    mis-nested scopes.json can put an access key where a scope name goes."""
    from .. import registry
    known = [s for s in scopes if s in registry.SCOPES]
    unknown = len(set(scopes) - set(registry.SCOPES))
    return known + ([f"{unknown} unknown"] if unknown else [])

class ScopeManager:
    """
    Loads and queries the scopes.json file. Reload-friendly — call ``reload()``
    after editing the file to pick up changes without restarting the plugin.
    """

    # Scopes granted when NO scopes.json exists (stock single-token install).
    DEFAULT_SCOPES = ["read", "write", "admin"]
    # Scopes a broken-on-first-load scopes.json degrades to (functional but
    # cannot mutate — forces the operator to fix the JSON, never opens admin).
    SAFE_FALLBACK_SCOPES = ["read"]

    def __init__(
        self,
        scopes_file: str,
        logger: Optional[logging.Logger] = None,
        seen_before: bool = False,
        note_seen=None,
    ) -> None:
        self.scopes_file = scopes_file
        self.seen_before = bool(seen_before)   # this house has had one, perhaps before a restart
        self._note_seen  = note_seen           # told when that changes, to keep it
        self.logger      = logger or logging.getLogger("Plugin")

        self._state                  = _ScopeState({}, list(self.DEFAULT_SCOPES), False, False)
        self._ever_loaded_ok: bool   = False   # True once any valid load has happened
        self._file_seen: bool        = False   # True once a scopes.json existed this run
        self._reload_lock            = threading.Lock()
        self.last_reload: Dict[str, str] = {}
        self.reload()

    # The live state, read through one attribute so a lookup never sees half
    # of an old file and half of a new one.
    @property
    def _tokens(self) -> Dict[str, Dict]:
        return self._state.tokens

    @property
    def _default(self) -> List[str]:
        return self._state.default

    @property
    def _configured(self) -> bool:
        return self._state.configured

    @property
    def _default_explicit(self) -> bool:
        return self._state.default_explicit

    def _coerce_scopes(self, raw, where: str) -> List[str]:
        """Turn a scopes value from the file into a clean list of scope names.

        `list("admin")` gives ['a','d','m','i','n'] — five scopes, none of them
        real — so a user who writes `"scopes": "admin"` instead of
        `["admin"]` gets a token with NO usable permissions and no explanation.
        A bare string is accepted as the single scope it obviously means, and
        anything else is rejected loudly rather than silently mangled.
        """
        if isinstance(raw, str):
            # The text is named only when it is a scope this server knows: a
            # mis-nested file can put an access key here, and the event log
            # is readable by a read key.
            from .. import registry
            shown = f'"{raw}"' if raw in registry.SCOPES else "one name"
            self.logger.warning(
                f"\tscopes.json: {where} is a string, not a list; reading it as "
                f"the single scope {shown}. Use a JSON list to silence this."
            )
            return self._warn_unknown([raw], where)
        if isinstance(raw, (list, tuple, set)):
            return self._warn_unknown([str(s) for s in raw], where)
        raise ValueError(f"{where}: scopes must be a list of scope names, "
                         f"got {type(raw).__name__}")

    def _warn_unknown(self, scopes: List[str], where: str) -> List[str]:
        """Say so when a scope name is not one this server knows. It grants
        nothing either way, but "Admin" or "wirte" looks right in the file
        while the token silently lacks the scope the owner meant to give."""
        from .. import registry
        unknown = {s for s in scopes if s not in registry.SCOPES}
        if unknown:
            # A count, never the text: a key pasted into a scopes list would
            # otherwise be written whole to the event log.
            count = len(unknown)
            self.logger.warning(
                f"\tscopes.json: {where} names {count} scope{'s' if count != 1 else ''} "
                f"this server does not know, which {'grant' if count != 1 else 'grants'} "
                f"nothing. The scopes are "
                f"{list(registry.SCOPES)} (lower case)."
            )
        return scopes

    def reload(self) -> bool:
        """Re-read scopes.json. Returns True on success, False if missing/invalid.

        All or nothing (3.12.3): the whole file is read and checked into local
        variables first, and the live state is replaced in one assignment only
        once every entry has passed. A file that fails part way leaves every
        key exactly as it was, so the log line saying the old scopes are kept
        is true. Never names any part of a key: an entry is named by its
        'name' or its position in the file.
        """
        with self._reload_lock:
            return self._reload_locked()

    def _reload_locked(self) -> bool:
        path = self.scopes_file
        if not path or not os.path.isfile(path):
            if self._file_seen:
                # The file was here earlier in this run and has gone: a stray
                # delete, a restore that missed it, an upgrade to a new Indigo
                # folder. Going back to "every key is admin" because a file
                # vanished would widen access on an accident, so keep what is
                # in force and say so loudly.
                self._set_status(
                    "missing_kept",
                    "scopes.json has gone, so the scopes loaded from it earlier still apply. "
                    f"Put the file back and reload. {HOW_TO_STOP}")
                self.logger.error(f"\t{self.last_reload['message']} (expected at {path})")
                return False
            if self.seen_before:
                # Gone since an earlier run. The same accident, found later:
                # what the file said is not known, so nothing but reading.
                self._state = _ScopeState({}, list(self.SAFE_FALLBACK_SCOPES), True, True)
                self._set_status(
                    "missing_read_only",
                    "This house had a scopes.json and it has gone, so every key has read access "
                    f"only. Put the file back and reload. {HOW_TO_STOP}")
                self.logger.error(f"\t{self.last_reload['message']} (expected at {path})")
                return False
            # No file at all, from the start: the stock unconfigured install.
            # Every key Indigo's web server accepts has every scope. That is
            # the owner's settled design, but say it in plain words.
            self._state = _ScopeState({}, list(self.DEFAULT_SCOPES), False, False)
            self._set_status("unconfigured", UNCONFIGURED_MESSAGE)
            self.logger.warning(f"\t{UNCONFIGURED_MESSAGE}")
            return False
        self._file_seen = True
        if not self.seen_before:
            self.seen_before = True
            if self._note_seen is not None:
                self._note_seen(True)
        # The file is keyed by full bearer tokens, so re-assert 0600 on every load.
        # A copy restored from a backup, or one created before this was enforced,
        # otherwise sits group/world readable for the life of the install. Same
        # pattern as SubscriptionStore.load() for webhooks.json.
        try:
            if (os.stat(path).st_mode & 0o077) != 0:
                os.chmod(path, 0o600)
                self.logger.warning(
                    "\tscopes.json was readable by other users — permissions "
                    "tightened to 0600. It holds your bearer tokens."
                )
        except Exception as exc:
            self.logger.warning(f"\tCould not check/repair scopes.json permissions: {exc}")
        try:
            with open(path, "r", encoding="utf-8") as fh:
                data = json.load(fh)
            new_state = self._parse(data)
        except Exception as e:
            # NEVER widen access on a parse error. Nothing above has touched
            # the live state, so a prior good config is still in force; with
            # none, degrade to read-only (functional, no mutation).
            if self._ever_loaded_ok:
                self._set_status(
                    "invalid_kept",
                    f"scopes.json is invalid ({e}), so the scopes loaded from it earlier "
                    f"still apply. Fix the file and reload.")
                self.logger.error(
                    f"\tscopes.json invalid ({e}) — KEEPING the previously loaded scopes; "
                    f"fix the file and reload."
                )
            else:
                self._state = _ScopeState({}, list(self.SAFE_FALLBACK_SCOPES), True, True)
                self._set_status(
                    "invalid_read_only",
                    f"scopes.json is invalid ({e}), so every key has read access only until "
                    f"the file is fixed and reloaded.")
                self.logger.error(
                    f"\tscopes.json invalid ({e}) — failing CLOSED to read-only for all tokens "
                    f"until the file is valid. No token can mutate state."
                )
            return False
        self._state = new_state
        self._ever_loaded_ok = True
        default_text = (_shown(new_state.default) if new_state.default_explicit
                        else "(deny unknown tokens)")
        self._set_status("loaded", f"scopes.json loaded: {len(new_state.tokens)} key(s), "
                                   f"default {default_text}.")
        self.logger.debug(
            f"\tScopeManager loaded {len(new_state.tokens)} token(s); default={default_text}"
        )
        return True

    def stop_using_file(self) -> bool:
        """The owner's way back to having no scopes.json, once they have taken
        the file away. True when it is now so; False while the file is there."""
        with self._reload_lock:
            if self.scopes_file and os.path.lexists(self.scopes_file):
                return False
            self._file_seen = self._ever_loaded_ok = self.seen_before = False
            if self._note_seen is not None:
                self._note_seen(False)
            self._reload_locked()
            return True

    def _warn_half_scopes(self, scopes: List[str], where: str) -> None:
        """Each scope stands alone, so a key given admin or write and not read
        can delete or switch and not look. Nobody means that."""
        have = set(scopes)
        if "admin" in have and not have & {"read", "write"}:
            self.logger.warning(
                f"\tscopes.json: {where} has {_shown(scopes)} and neither read nor write, so it "
                f"cannot look anything up, switch a device or change a variable. One scope does "
                f"not bring another with it: add \"read\" and \"write\" and reload.")
        elif have & {"write", "admin"} and "read" not in have:
            self.logger.warning(
                f"\tscopes.json: {where} has {_shown(scopes)} and not read, so it cannot look "
                f"anything up. One scope does not bring another with it: add \"read\" and reload.")
        elif "admin" in have and "write" not in have:
            self.logger.warning(
                f"\tscopes.json: {where} has admin and not write, so it cannot switch a device "
                f"or change a variable with the everyday tools. Add \"write\" if it should.")

    def _parse(self, data) -> "_ScopeState":
        """Check a whole scopes.json and return the state it describes.
        Raises ValueError for a file that cannot be used as a whole; an entry
        that is merely unusable is logged and given no scopes."""
        if not isinstance(data, dict):
            raise ValueError("scopes.json must be a JSON object")
        default_raw = data.get("default_scopes")
        default_explicit = default_raw is not None
        default = (self._coerce_scopes(default_raw, "default_scopes")
                   if default_explicit else list(self.DEFAULT_SCOPES))
        if default_explicit:
            self._warn_half_scopes(default, "default_scopes")
        tokens_raw = data.get("tokens")
        if tokens_raw is None:
            tokens_raw = {}
        if not isinstance(tokens_raw, dict):
            raise ValueError("'tokens' must be an object keyed by bearer token")
        new_tokens: Dict[str, Dict] = {}
        for position, (token, info) in enumerate(tokens_raw.items(), start=1):
            name = info.get("name") if isinstance(info, dict) else None
            name = str(name) if name not in (None, "") else ""
            label = f"entry {position} ('{name}')" if name else f"entry {position}"
            if is_placeholder_key(token):
                self.logger.error(
                    f"\tscopes.json: {label} under 'tokens' still holds the placeholder "
                    f"text from the starter file instead of an access key, so it admits "
                    f"nothing. Replace it with the real key and reload.")
                continue
            if not isinstance(info, dict):
                self.logger.warning(
                    f"\tscopes.json: {label} under 'tokens' is not an object like "
                    f'{{"name": "...", "scopes": ["read"]}}, so that key gets no scopes.')
                new_tokens[token] = {"name": "", "scopes": []}
                continue
            stray = sum(1 for k in info if k not in TOKEN_ENTRY_FIELDS)
            if stray:
                # A count, never the field names: a closing brace moved by one
                # line makes the next access key a field of this entry.
                self.logger.warning(
                    f"\tscopes.json: {label} has {stray} field{'s' if stray != 1 else ''} "
                    f"that {'mean' if stray != 1 else 'means'} nothing here (a misplaced "
                    f"brace can cause this); an "
                    f"entry takes only {list(TOKEN_ENTRY_FIELDS)}.")
            raw_scopes = info.get("scopes")
            if raw_scopes is None:
                # No scopes given is NOT "inherit the default": with no
                # default_scopes that default is every scope, so a typo such
                # as "scope" for "scopes" made a read-only key an admin key.
                self.logger.warning(
                    f"\tscopes.json: {label} has no 'scopes' list, so that key gets no "
                    f'scopes at all. Add "scopes": ["read"] (or more) and reload.')
                scopes: List[str] = []
            else:
                scopes = self._coerce_scopes(raw_scopes, label)
                self._warn_half_scopes(scopes, label)
            new_tokens[token] = {"name": name, "scopes": scopes}
        return _ScopeState(new_tokens, default, True, default_explicit)

    def _set_status(self, result: str, message: str) -> None:
        self.last_reload = {"result": result, "message": message}

    def status_line(self) -> str:
        """One plain sentence on the scopes in force, for the reload menu."""
        return self.last_reload.get("message", "")

    # ── Classification audit (startup self-check) ──────────────────────────

    def audit_classification(self, tool_names) -> Dict[str, List[str]]:
        """
        Verify every registered tool is classified. A registry tool always is;
        a plugin-provided one is classified when it registers. Anything else in
        the list is unclassified, logged as an ERROR, and fails closed to admin.
        Returns a report.
        """
        from .. import registry
        names = set(tool_names or [])
        built_in = set(registry.load())
        dynamic = names & dynamic_scope_names()
        unclassified = sorted(names - built_in - dynamic)
        stale = sorted(built_in - names)   # declared but not registered on this handler
        if unclassified:
            self.logger.error(
                f"\tScope classification GAP — {len(unclassified)} registered tool(s) "
                f"are unclassified and will require ADMIN: {unclassified}"
            )
        if stale:
            self.logger.debug(f"\tScope classification: declared-but-not-registered: {stale}")
        if not unclassified:
            counts = {sc: len(names & registry.names_in_scope(sc)) for sc in ("read", "write", "admin")}
            self.logger.debug(
                f"\tScope classification OK — {len(names)} tools "
                f"(read={counts['read']}, write={counts['write']}, admin={counts['admin']}"
                + (f", plugin-provided={len(dynamic)}" if dynamic else "") + ")"
            )
        return {"unclassified": unclassified, "multi_classified": [], "stale": stale}

    # ── Lookup ────────────────────────────────────────────────────────────

    @property
    def is_configured(self) -> bool:
        """False while there is no scopes.json — every key then has every scope."""
        return self._configured

    def scopes_for_token(self, bearer: Optional[str]) -> Set[str]:
        """
        Return the scope set for the given bearer token.

        Unconfigured (no scopes.json): full DEFAULT_SCOPES — backward compatible.
        Configured: a listed token gets its own scopes (explicit [] = none); an
        unlisted token gets default_scopes only if it was set explicitly, else
        an empty set (deny).
        """
        state = self._state
        if not state.configured:
            return set(state.default)
        if not bearer:
            return set()
        info = state.tokens.get(bearer)
        if info is not None:
            return set(info.get("scopes") or [])
        # Unknown token under a configured file: only the explicit default grants.
        return set(state.default) if state.default_explicit else set()

    def is_listed(self, bearer: Optional[str]) -> bool:
        """True for a key scopes.json lists by name, and for every caller on
        an install with no scopes.json (there is only the one key there)."""
        state = self._state
        if not state.configured:
            return True
        return bool(bearer) and bearer in state.tokens

    def has_any_scope(self, bearer: Optional[str]) -> bool:
        """False for a key that holds none of read, write or admin: listed
        with no scopes, or not listed when there is no default. Such a key is
        shown nothing at all, not even the tool list. Always True with no
        scopes.json, where every key has every scope."""
        from .. import registry
        return bool(self.scopes_for_token(bearer) & set(registry.SCOPES))

    def name_for_token(self, bearer: Optional[str]) -> str:
        """Friendly label for a bearer token, used in logs/health snapshots.
        A key scopes.json does not list is 'unregistered'; one it lists
        without a name is 'unnamed', so the two can be told apart."""
        if not bearer:
            return "anonymous"
        state = self._state
        info = state.tokens.get(bearer)
        if info is None:
            return "unregistered" if state.configured else "default"
        return info.get("name") or "unnamed"

    def check(self, bearer: Optional[str], tool_name: str,
              tool_args: Optional[Dict] = None,
              required: Optional[str] = None) -> Set[str]:
        """
        Raise :class:`ScopeDenied` if the token lacks the scope for *tool_name*
        (and, given the call's arguments, for the action it chose).
        `required` names a higher scope the call needs because of what it acts
        on, which only the dispatcher knows once the target is resolved
        (device_control on a lock needs admin, as lock_control does).
        Returns the resolved scope set (so callers can log/cache it).
        """
        scopes   = self.scopes_for_token(bearer)
        required = required or required_scope_for(tool_name, tool_args)
        if required not in scopes:
            action = (tool_args or {}).get("action")
            raise ScopeDenied(tool_name, required, scopes,
                              action if required != required_scope_for(tool_name) else None)
        return scopes

    def summary(self) -> Dict:
        """Health-endpoint summary — never exposes the token strings."""
        state = self._state
        return {
            "configured":        state.configured,
            "tokens_configured": len(state.tokens),
            "default_scopes":    (_shown(state.default)
                                  if (state.default_explicit or not state.configured) else []),
            "names": [
                {"name": info["name"] or "unnamed", "scopes": _shown(info["scopes"])}
                for info in state.tokens.values()
            ],
            "last_reload":       dict(self.last_reload),
        }
