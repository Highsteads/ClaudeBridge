"""
MCP Handler for Indigo IWS integration.
Implements standards-compliant MCP protocol over Indigo's built-in web server.
"""

import json
import logging
import os
import secrets
import threading
import time
from collections import deque
from typing import Any, Dict, Optional

from . import registry
from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from .adapters.indigo_data_provider import IndigoDataProvider
from .common import exec_lock
from .common.arg_coercion import allowed_types, coerce_to_schema
from .common.json_encoder import safe_json_dumps, wire_json
from .common.names import whole_id
from .common.outcome import succeeded
from .common.text_safety import half_character_in, short_label, whole_text
from .common.tool_cache import ToolCache
from .common.entity_index import EntityIndexManager
from .handlers.list_handlers import ListHandlers
from .server_instructions import INSTRUCTIONS
from .security import (RateLimiter, RateLimitExceeded, ScopeManager, ScopeDenied,
                       delete_gate, DeleteDenied)
from .security.delete_gate import DeleteArgumentError
from .common import delete_effects
from .tools.action_control import ActionControlHandler
from .tools.device_control import DeviceControlHandler
from .tools.get_devices_by_type import GetDevicesByTypeHandler
from .tools.log_query import LogQueryHandler
from .tools.plugin_control import PluginControlHandler
from .tools.search_entities import SearchEntitiesHandler
from .tools.variable_control import VariableControlHandler
from .tools.system_tools import SystemToolsHandler
from .tools.schedule_control import ScheduleControlHandler
from .tools.audit import AuditHandler
from .tools.script_tools import ScriptToolsHandler
from .tools.home_status import HomeStatusHandler
from .tools.energy_tools import EnergyToolsHandler
from .tools.scripting_shell import ScriptingShellHandler
from .tools.extended_tools import ExtendedToolsHandler
from .tools.plugin_dev_tools import PluginDevToolsHandler
from .tools.automation_detail import AutomationDetailHandler
from .tools.automation_detail.device_control_map import DeviceControlMap
from .adapters.indidb import IndiDbStructureStore
from .external_tools import WRITE_GATE_MESSAGE, ExternalToolManager, manifest_fingerprint
from .common.proxy_seen import ProxySeen
from .security.scope_manager import _shown as shown_scopes
from .security.scope_manager import (register_dynamic_scope, required_scope_for,
                                     scopes_offering, unregister_dynamic_scopes)
from .security import change_log as change_log_mod
from .security import change_record
from .security import confirm_gate
from .security.origin_guard import OriginGuard
from .security.secret_redactor import SecretRedactor
from . import protocol_era as era
from . import tool_explorer


class ResourceNotFound(Exception):
    """A resource read for an object that does not exist (-32002)."""


class BadResourceId(ValueError):
    """A resource URI whose id is not a number (-32602). Only this is called
    "Invalid params" and echoed: any other ValueError a reader raises is a
    fault, whose text stays in the event log."""


# What a key with no scopes is told when it asks to see anything.
NO_SCOPES_MESSAGE = ("This access key has no scopes in scopes.json, so Claude Bridge shows it "
                     "nothing. Give it scopes there and choose Reload scopes.json.")


class MCPHandler:
    """Handles MCP protocol requests through Indigo IWS."""
    
    # MCP Protocol version we support
    PROTOCOL_VERSION = "2025-06-18"

    # Most sessions one access key may hold. initialize past it evicts that
    # key's own least recently used session, never another key's.
    # Sessions one key may hold. One key is often shared by every Claude Code,
    # Codex and Claude Desktop window on a Mac, so this is set well above what
    # they use: a client that does not re-initialise on 404 would otherwise
    # lose a live session. Past it, the key's least recently used goes, so a
    # session used in the last hour is dropped only when all of that key's
    # sessions are that fresh. SESSION_MAX stays the hard stop for all keys.
    SESSION_MAX_PER_KEY = 200
    # A caller with no key, or with a key scopes.json does not list (any key
    # IWS accepts), holds at most this many, so callers that are not the
    # owner's listed keys cannot push his sessions out (audit C10).
    SESSION_MAX_PER_UNLISTED = 32
    # initialize is logged at INFO once per key per this many seconds.
    INIT_LOG_INTERVAL = 3600.0

    # This plugin's own id — never a provider to itself (v2.26.0).
    SELF_PLUGIN_ID = "com.clives.indigoplugin.claudebridge"
    # tools/list checks for a new, changed or vanished provider manifest at
    # most this often (one stat() per installed bundle).
    EXTERNAL_RESCAN_MIN_INTERVAL = 60.0

    # Which tools scrub or redact a failure, which refresh the search index,
    # which are gated deletes, which are cached — all of it is declared on each
    # tool in mcp_server/toolsets/ and read from mcp_server/registry.py. Nothing
    # here repeats it. A plugin-provided tool is not in the registry, so it gets
    # the plain defaults: its errors pass through, it is never cached.

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None,
        plugin=None,
        rate_limit_per_minute: int = 120,
        rate_limit_per_day:    int = 5_000,
        cache_ttl_seconds:     int = 60,
        scopes_file:           Optional[str] = None,
        change_log_dir:        Optional[str] = None,
        scopes_seen_before:    bool = False,
        note_scopes_seen=None,
    ):
        """
        Initialize the MCP handler.

        Args:
            data_provider: Data provider for accessing entity data
            logger: Optional logger instance
            plugin: Owning Plugin instance — used for triggerEvent() calls
                    and tool-call telemetry. May be None in test contexts.
            rate_limit_per_minute: Per-access-key sliding-window cap (default 120;
                                   an admin key gets 10x).
            rate_limit_per_day:    Per-access-key daily cap (default 5000; admin 10x).
            cache_ttl_seconds:     TTL for cacheable read tools, 0 disables.
            scopes_file: Optional path to scopes.json for per-token authorisation.
            change_log_dir: Folder for the permanent change log (3.4.0). None
                            (tests) records nothing.
            scopes_seen_before: This house has had a scopes.json, so one that is
                            missing means read-only, not no limits.
            note_scopes_seen: Told True when a scopes.json is first read and
                            False when the owner gives it up.
        """
        self.data_provider = data_provider
        self.logger = logger or logging.getLogger("Plugin")
        self.plugin = plugin
        self._secret_redactor: Optional[SecretRedactor] = None   # built on first failure
        # Every call needing write or admin, kept for good (3.4.0). Redaction
        # and the disk write happen on the change log's own thread.
        self.change_log: Optional[change_log_mod.ChangeLog] = None
        if change_log_dir:
            self.change_log = change_log_mod.ChangeLog(
                change_log_dir,
                secret_values=lambda: self._get_secret_redactor().load(),
                logger=self.logger,
            )

        # Session management. _sessions_lock guards every read/write/iteration
        # of _sessions under concurrent IWS dispatch.
        self._sessions = {}  # session_id -> {created, last_seen, client_info}
        self._sessions_lock = threading.Lock()
        self._session_idle_ttl = 24 * 3600   # prune sessions idle longer than this
        self._session_max = 500              # hard cap as a backstop
        self._session_max_per_key = MCPHandler.SESSION_MAX_PER_KEY

        # Tool-call telemetry — rolling window of recent calls for /health metrics.
        # deque(maxlen) is append-atomic and self-trimming; _telemetry_lock guards
        # the snapshot reads in get_health_data and the error counter.
        # Each entry: {"name": str, "duration_ms": int, "ok": bool, "ts": float}
        self._tool_call_log: "deque[Dict[str, Any]]" = deque(maxlen=200)
        self._telemetry_lock = threading.Lock()
        self._tool_error_count = 0

        self.proxy_seen = ProxySeen(getattr(plugin, "pluginVersion", ""),
                                    getattr(plugin, "writes_go_between", None))
        self.entity_index_manager = None
        try:
            self._start(data_provider, rate_limit_per_minute, rate_limit_per_day,
                        cache_ttl_seconds, scopes_file, scopes_seen_before, note_scopes_seen)
        except Exception:
            # Nobody is handed a half-made handler, so nobody else could stop
            # the threads it had already started.
            self.stop()
            raise

    def _start(self, data_provider, rate_limit_per_minute, rate_limit_per_day,
               cache_ttl_seconds, scopes_file, scopes_seen_before, note_scopes_seen) -> None:
        """The second half of the constructor: everything that runs or listens."""
        # ── Phase 2 hardening ─────────────────────────────────────────────
        self.rate_limiter = RateLimiter(
            per_minute=rate_limit_per_minute,
            per_day=rate_limit_per_day,
            logger=self.logger,
        )
        self.tool_cache = ToolCache(
            default_ttl=cache_ttl_seconds,
            logger=self.logger,
            folder_names=lambda: self.data_provider.device_folder_names(),
        )
        # A background exec job can change anything AFTER its call returned
        # (and after that call's cache invalidation), so clear the cache again
        # the moment one finishes.
        exec_lock.set_finish_listener(self._on_exec_job_finished)
        # A failed run's output is redacted whole BEFORE it is clipped, so a
        # credential that straddles the clip point is not left half shown.
        from .common import output_clip
        output_clip.set_failure_redactor(self._blank_secrets)
        self.scope_manager = ScopeManager(
            scopes_file=scopes_file or "",
            logger=self.logger,
            seen_before=scopes_seen_before,
            note_seen=note_scopes_seen,
        )
        # In-memory entity index behind search_entities, rebuilt when it changes.
        self.entity_index_manager = EntityIndexManager(
            data_provider=data_provider,
            logger=self.logger,
            update_interval=300,  # 5 minutes
        )

        # The empty index is created synchronously so handlers wire up fine,
        # but the initial load (an IOM walk of every entity) runs on a daemon
        # thread so a restart does not leave the MCP endpoint routable but
        # blocked. See EntityIndexManager.start_async(). v2.6.2 fix.
        self.entity_index_manager.start_async()

        # Initialize handlers
        self._init_handlers()

        # Register tools and resources. Every built-in tool comes from the
        # registry: one decorated function per tool in mcp_server/toolsets/.
        self._tools = self._build_tools()
        self._resources = {}
        self._register_resources()

        # Deny-by-default self-check. Every registry tool carries a scope by
        # construction, so this now guards the one way a gap can still open:
        # something in _tools that did not come from the registry.
        self.scope_manager.audit_classification(list(self._tools.keys()))

        # Plugin-provided tools (v2.26.0): other plugins' manifests, registered
        # AFTER the audit so the audit judges the built-in set, and each
        # external tool is classified read/write as it is registered.
        self._builtin_tool_names = frozenset(self._tools)
        self.external_tools = ExternalToolManager(
            logger=self.logger,
            self_plugin_id=self.SELF_PLUGIN_ID,
            write_gate_supplier=self._external_writes_allowed,
            late_outcome_listener=self._on_external_call_finished,
        )
        self._external_lock        = threading.Lock()
        self._external_fingerprint = None
        self._external_checked_at  = 0.0
        try:
            self.refresh_external_tools()
        except Exception as _ext_e:
            self.logger.error(f"\t❌ Plugin-provided tool scan failed: {_ext_e}")

        self.logger.debug(f"\t🚀 Claude Bridge ready ({len(self._tools)} tools, {len(self._resources)} resources)")
        self.logger.debug("\t🌐 Endpoint: /message/com.clives.indigoplugin.claudebridge/mcp/")
        
    def _init_handlers(self):
        """Initialize all handler instances."""
        # Search handler over the in-memory entity index
        self.search_handler = SearchEntitiesHandler(
            data_provider=self.data_provider,
            entity_index=self.entity_index_manager.get_entity_index(),
            logger=self.logger,
            freshen=self.entity_index_manager.refresh_if_dirty,
            ready=self.entity_index_manager.is_ready,
            missing=lambda: self.entity_index_manager.unreadable,
        )
        
        # Get devices by type handler
        self.get_devices_by_type_handler = GetDevicesByTypeHandler(
            data_provider=self.data_provider, 
            logger=self.logger
        )
        
        # List handlers for shared logic
        self.list_handlers = ListHandlers(
            data_provider=self.data_provider, 
            logger=self.logger
        )
        
        # Control handlers
        self.device_control_handler = DeviceControlHandler(
            data_provider=self.data_provider, 
            logger=self.logger
        )
        self.variable_control_handler = VariableControlHandler(
            data_provider=self.data_provider, 
            logger=self.logger
        )
        self.action_control_handler = ActionControlHandler(
            data_provider=self.data_provider, 
            logger=self.logger
        )
        self.log_query_handler = LogQueryHandler(
            data_provider=self.data_provider,
            logger=self.logger
        )
        self.plugin_control_handler = PluginControlHandler(
            data_provider=self.data_provider,
            logger=self.logger,
            provider_tools=self._tools_behind_action,
            late_outcome_listener=self._on_external_call_finished,
        )
        self.data_provider.late_outcome_listener = self._on_external_call_finished
        self.system_tools_handler = SystemToolsHandler(
            data_provider=self.data_provider,
            logger=self.logger
        )
        self.schedule_control_handler = ScheduleControlHandler(
            data_provider=self.data_provider,
            logger=self.logger
        )
        self.audit_handler = AuditHandler(
            data_provider=self.data_provider,
            logger=self.logger
        )
        self.script_tools_handler = ScriptToolsHandler(
            data_provider=self.data_provider,
            logger=self.logger
        )
        self.home_status_handler = HomeStatusHandler(
            data_provider=self.data_provider,
            logger=self.logger,
            plugins=self.plugin_control_handler.list_plugins
        )
        self.energy_tools_handler = EnergyToolsHandler(
            data_provider=self.data_provider,
            logger=self.logger
        )
        self.scripting_shell_handler = ScriptingShellHandler(
            data_provider=self.data_provider,
            logger=self.logger
        )
        self.extended_tools_handler = ExtendedToolsHandler(
            data_provider=self.data_provider,
            logger=self.logger
        )
        self.plugin_dev_tools_handler = PluginDevToolsHandler(
            data_provider=self.data_provider,
            logger=self.logger,
            restarter=self.plugin_control_handler.restart_plugin,
        )
        # Read-only view of the .indiDb for action steps / conditions the
        # IOM never exposes. The lambda defers getDbFilePath() to first use
        # (and lets tests substitute a fixture path).
        self.indidb_store = IndiDbStructureStore(
            db_path_supplier=self._get_db_file_path,
            logger=self.logger,
        )
        self.schedule_control_handler.structure_store = self.indidb_store
        self.audit_handler.structure_store = self.indidb_store
        self.automation_detail_handler = AutomationDetailHandler(
            data_provider=self.data_provider,
            structure_store=self.indidb_store,
            log_query_handler=self.log_query_handler,
            logger=self.logger,
        )
        # who_controls / explain_device_changes. Control-page layouts come
        # through the extended handler's raw GetControlPage reader.
        self.device_control_map = DeviceControlMap(
            detail_handler=self.automation_detail_handler,
            structure_store=self.indidb_store,
            page_reader=self.extended_tools_handler._control_page_elements,
            history_reader=lambda did, hours, columns, seconds=None: (
                self.plugin_dev_tools_handler.history_rows(did, hours, columns, seconds)),
            column_reader=lambda did: self.plugin_dev_tools_handler.device_history(
                did, list_columns=True),
            change_log_reader=getattr(getattr(self, "change_log", None), "read", None),
            variable_history_reader=lambda vid, hours, seconds=None: (
                self.plugin_dev_tools_handler.variable_rows(vid, hours, seconds)),
            logger=self.logger,
        )

    def _build_tools(self) -> Dict[str, Dict[str, Any]]:
        """The tools/list entries for every registry tool, each with a function
        that calls the tool with this handler as its context."""
        return {name: {"description": spec.description,
                       "inputSchema": spec.input_schema,
                       "function": self._tool_function(spec)}
                for name, spec in registry.load().items()}

    def _tool_function(self, spec: "registry.ToolSpec"):
        """Wrap one registry tool: call it with this handler as ctx, serialise a
        dict result, and turn an exception into a failure payload (after logging
        it) so it flows through the same error handling as a returned error."""
        def _call(**args):
            try:
                result = spec.func(self, **args)
            except Exception as exc:
                self.logger.error(f"{spec.name} error: {type(exc).__name__}: {exc}")
                result = {"success": False, "error": f"{type(exc).__name__}: {exc}"}
            return result if isinstance(result, str) else safe_json_dumps(result)
        _call.__name__ = spec.name
        return _call

    def _on_exec_job_finished(self, job) -> None:
        """exec_lock finish listener: drop every cached read, and record the
        outcome of a run whose call came back "running" (3.4.0)."""
        dropped = self.tool_cache.clear()
        if dropped:
            self.logger.debug(f"Cache: dropped {dropped} entries after job {job.job_id} finished")
        if getattr(self, "change_log", None) is not None:
            result = job.result if isinstance(job.result, dict) else {}
            ok = succeeded(result)
            self.change_log.record_job_finished(
                tool=job.tool, job_id=job.job_id, ok=ok,
                error=None if ok else str(result.get("error") or "failed"),
                seconds=job.elapsed())

    def _on_external_call_finished(self, *, tool: str, call_id: str, ok: bool,
                                   error: Optional[str], seconds: float) -> None:
        """A plugin-provided tool call, or a plugin action run by
        execute_device_action, whose reply went back as "running" has
        landed: drop cached reads (it may have changed something) and record
        its end in the change log, as for a background job."""
        try:
            self.tool_cache.clear()
        except Exception:       # noqa: BLE001
            pass
        if getattr(self, "change_log", None) is not None:
            self.change_log.record_job_finished(tool=tool, job_id=call_id, ok=ok,
                                                error=None if ok else (error or "failed"),
                                                seconds=seconds)

    @staticmethod
    def _get_db_file_path():
        """Path of Indigo's active database file (None outside Indigo)."""
        try:
            import indigo
            return indigo.server.getDbFilePath()
        except Exception:
            return None

    def stop(self):
        """Stop the MCP handler and cleanup resources."""
        if exec_lock._on_finished == self._on_exec_job_finished:
            exec_lock.set_finish_listener(None)
        from .common import output_clip
        if output_clip._failure_redactor == self._blank_secrets:
            output_clip.set_failure_redactor(None)
        # A run still going ends with this process, and nothing else would
        # ever say so: its last line in the change log would be "running".
        job = exec_lock.interrupted_by_stop()
        if job is not None:
            self.logger.warning(f"⚠️ A {job.tool} run started at {job.started_local} was still "
                                f"going when Claude Bridge stopped. It has been cut off and may "
                                f"have done only part of its work.")
            if getattr(self, "change_log", None) is not None:
                self.change_log.record_job_finished(
                    tool=job.tool, job_id=job.job_id, ok=False, seconds=job.elapsed(),
                    error="cut off when Claude Bridge stopped; it may have done part of its work")
        if getattr(self, "change_log", None) is not None:
            self.change_log.stop()
        if self.entity_index_manager:
            self.entity_index_manager.stop()

    ########################################
    # Health / Diagnostics
    ########################################

    def _prune_sessions_locked(self, now_ts: float) -> None:
        """
        Evict idle sessions so _sessions cannot grow unbounded. MUST be called
        with _sessions_lock held. Also clears each evicted session's
        rate-limiter buckets. Applies an idle TTL plus a hard-cap backstop.
        """
        stale = [
            sid for sid, info in self._sessions.items()
            if (now_ts - info.get("last_seen", 0)) > self._session_idle_ttl
        ]
        # Hard cap: if still over the limit, drop the oldest by last_seen,
        # every unlisted or no-key caller's before any listed key's.
        if (len(self._sessions) - len(stale)) > self._session_max:
            remaining = sorted(
                (s for s in self._sessions if s not in stale),
                key=lambda s: (self._owner_is_listed(self._sessions[s].get("owner")),
                               self._sessions[s].get("last_seen", 0)),
            )
            overflow = len(self._sessions) - len(stale) - self._session_max
            stale.extend(remaining[:overflow])
        for sid in stale:
            self._sessions.pop(sid, None)
            try:
                self.rate_limiter.reset_session(sid)
            except Exception:
                pass

    def get_health_data(self, plugin_start_time: float = None) -> Dict[str, Any]:
        """
        Return a snapshot of plugin health for the /health endpoint.
        Includes uptime, session count, tool inventory, recent tool latencies,
        and entity-index status. Cheap to compute — safe to call frequently.
        """
        now = time.time()

        # Snapshot the telemetry under the lock, then aggregate off-lock.
        with self._telemetry_lock:
            call_log = list(self._tool_call_log)
            error_count = self._tool_error_count
        with self._sessions_lock:
            session_count = len(self._sessions)
        # 2026-07-28 clients have no session, so they are counted by name.
        modern_lock = getattr(self, "_modern_lock", None)
        modern_clients: Dict[str, Any] = {}
        if modern_lock is not None:
            with modern_lock:
                modern_clients = {
                    name: {"version": e.get("version", ""), "requests": e["requests"],
                           "last_seen_ago_seconds": round(now - e["last_seen"], 1)}
                    for name, e in (getattr(self, "_modern_clients", None) or {}).items()
                }

        # Per-tool latency + payload aggregates over the rolling window
        per_tool: Dict[str, Dict[str, Any]] = {}
        for entry in call_log:
            agg = per_tool.setdefault(entry["name"], {"calls": 0, "errors": 0, "total_ms": 0,
                                                      "max_ms": 0, "total_bytes": 0, "max_bytes": 0})
            agg["calls"]       += 1
            agg["errors"]      += 0 if entry["ok"] else 1
            agg["total_ms"]    += entry["duration_ms"]
            agg["max_ms"]       = max(agg["max_ms"], entry["duration_ms"])
            agg["total_bytes"] += entry.get("bytes", 0)
            agg["max_bytes"]    = max(agg["max_bytes"], entry.get("bytes", 0))
        for name, agg in per_tool.items():
            agg["avg_ms"]    = round(agg["total_ms"] / agg["calls"], 1) if agg["calls"] else 0
            agg["avg_bytes"] = round(agg["total_bytes"] / agg["calls"]) if agg["calls"] else 0

        # Entity index status (best-effort) — read via the manager's own get_stats()
        index_status = {"available": False}
        try:
            if self.entity_index_manager:
                stats = self.entity_index_manager.get_stats()
                index_status["available"]       = True
                index_status["last_update"]     = stats.get("last_update")
                index_status["update_interval"] = stats.get("update_interval")
                index_status["is_running"]      = self.entity_index_manager.is_running
                if stats.get("unreadable"):
                    index_status["unreadable"]  = stats["unreadable"]
        except Exception as e:
            index_status["error"] = str(e)

        # Exec path. A job past the hard ceiling is WEDGED: it keeps the output
        # capture and every execute_indigo_python / run_script call is refused,
        # so surface it here rather than leaving the operator to infer it from
        # repeated "busy" errors. A job merely running is normal and reported.
        exec_status: Dict[str, Any] = {"wedged": False}
        try:
            wedge = exec_lock.wedged_info()
            if wedge:
                exec_status = {"wedged": True, **wedge}
            exec_status["jobs"] = exec_lock.status()
        except Exception as e:
            exec_status["error"] = str(e)

        return {
            "status":           "degraded" if exec_status["wedged"] else "ok",
            "plugin":           "Claude Bridge",
            "protocol_version": self.PROTOCOL_VERSION,
            "protocol_versions": list(era.SUPPORTED_VERSIONS),
            "exec":             exec_status,
            "uptime_seconds":   round(now - plugin_start_time, 1) if plugin_start_time else None,
            "sessions":         session_count,
            "modern_clients":   modern_clients,
            "go_betweens":      self.go_betweens(),
            "tools":            len(self._tools),
            "resources":        len(self._resources),
            "tool_calls": {
                "total_in_window": len(call_log),
                "errors_lifetime": error_count,
                "not_valid_json_lifetime": getattr(self, "_bad_json_count", 0),
                "per_tool":        per_tool,
                "recent": [
                    {"name": e["name"], "duration_ms": e["duration_ms"], "ok": e["ok"],
                     "cache_hit": e.get("cache_hit", False),
                     "ago_seconds": round(now - e["ts"], 1)}
                    for e in call_log[-10:]
                ],
            },
            "entity_index": index_status,
            "rate_limiter": self._rate_limit_report(),
            "cache":  self.tool_cache.stats(),
            "scopes": self.scope_manager.summary(),
            "change_log": (self.change_log.stats()
                           if getattr(self, "change_log", None) is not None
                           else {"running": False}),
        }

    def go_betweens(self) -> list:
        """The copies of the go-between script heard from, and which are old."""
        seen = getattr(self, "proxy_seen", None)
        return seen.report() if seen is not None else []

    def _note_go_between(self, headers: Dict[str, str], method: str,
                         params: Dict[str, Any]) -> None:
        """Remember which copy of the script sent this, by the client's own
        name. Never a reason to refuse or fail a request."""
        seen = getattr(self, "proxy_seen", None)
        if seen is None:
            return
        try:
            info = (params.get("clientInfo") if method == "initialize"
                    else (era.request_meta(params) or {}).get(era.META_CLIENT_INFO))
            if not isinstance(info, dict):
                with self._sessions_lock:
                    session = self._sessions.get(headers.get("mcp-session-id")) or {}
                info = session.get("client_info") or {}
            seen.note(headers, self._extract_bearer(headers), str(info.get("name") or ""))
        except Exception as exc:                               # noqa: BLE001
            self.logger.debug(f"Could not note the go-between's version: {exc}")

    def _rate_limit_report(self) -> Dict[str, Any]:
        """The limits as they are actually applied. Configure's two figures are
        counted per access key, and an admin key gets admin_multiplier times
        them — which, with no scopes.json, is every key."""
        every_key_admin = not self.scope_manager.is_configured
        return {
            "counted_per":      "access key",
            "configured":       {"per_minute": self.rate_limiter.per_minute,
                                 "per_day":    self.rate_limiter.per_day},
            "admin_multiplier": self.rate_limiter.admin_multiplier,
            "effective":        self.rate_limiter.effective_limits(),
            "every_key_is_admin": every_key_admin,
            "note": ("Limits count calls per access key. A key with the admin scope gets "
                     f"{self.rate_limiter.admin_multiplier:g}x the configured figures"
                     + ("; there is no scopes.json, so every key is admin and the admin "
                        "limits apply to all of them." if every_key_admin else ".")),
            "per_key":          self.rate_limiter.snapshot(),
        }

    def health_for_caller(self, headers: Optional[Dict[str, str]],
                          plugin_start_time: float = None) -> Dict[str, Any]:
        """/health as the calling key may see it. The full snapshot names the
        configured keys and their scopes and lists recent tool calls, so only
        an admin key gets it; any other key gets the basic status and its own
        rate limits."""
        headers = {str(k).lower(): v for k, v in (headers or {}).items()}
        scopes = self.scope_manager.scopes_for_token(self._extract_bearer(headers))
        data = self.get_health_data(plugin_start_time=plugin_start_time)
        if "admin" in scopes:
            return data
        per_minute, per_day = self.rate_limiter._limits_for_scope(scopes)
        return {
            "status":           data["status"],
            "plugin":           data["plugin"],
            "protocol_version": data["protocol_version"],
            "uptime_seconds":   data["uptime_seconds"],
            "tools":            data["tools"],
            "resources":        data["resources"],
            "rate_limit":       {"counted_per": "access key",
                                 "per_minute": per_minute, "per_day": per_day},
            "detail":           "Key names, scopes and recent calls need an admin key.",
        }

    def get_tool_explorer_html(self, endpoint_url: str = "") -> str:
        """The web page that lists every registered tool (tool_explorer.py)."""
        return tool_explorer.page(self._tools, len(self._resources), era.SUPPORTED_VERSIONS,
                                  endpoint_url)

    def handle_request(
        self,
        method: str,
        headers: Dict[str, str],
        body: str
    ) -> Dict[str, Any]:
        """
        Handle an MCP request from Indigo IWS.

        Args:
            method: HTTP method (GET, POST, etc.)
            headers: Request headers
            body: Request body as string

        Returns:
            Dict with status, headers, and content for IWS response
        """
        # Normalize headers to lowercase. A header is the caller's text too, so
        # half a character in one is replaced before it is compared or logged.
        headers = {k.lower(): whole_text(v) for k, v in headers.items()}
        accept = headers.get("accept", "")

        # The Origin check the MCP transport requires of every server (DNS
        # rebinding): a browser page from any other site is refused. No Origin
        # at all is a client that is not a browser, and is let through.
        origin = headers.get("origin")
        if not self._origin_allowed(origin):
            self.logger.warning(f"⛔ Refused an MCP request from a web page at '{short_label(origin)}': "
                                f"not this Mac or the Indigo server")
            return self._json_response(
                self._json_error(None, -32600, "Forbidden: requests from this Origin are "
                                               "not accepted"),
                status=403)
        
        # Only support POST. The body is never empty: Indigo's web server
        # turns an empty "content" into a 500 and a Web Server Error (see
        # _accepted), so the 405 carries a short JSON-RPC error instead.
        if method != "POST":
            return {
                "status": 405,
                "headers": {"Allow": "POST", "Content-Type": "application/json; charset=utf-8"},
                "content": json.dumps(self._json_error(
                    None, -32600, "Method not allowed: this endpoint takes POST only")),
            }

        # Check Accept header - client must accept json or event-stream
        if "application/json" not in accept and "text/event-stream" not in accept:
            self.logger.debug(f"Invalid Accept header: '{short_label(accept)}'")
            return {"status": 406, "content": "Not Acceptable"}

        # Parse JSON body
        try:
            payload = json.loads(body) if body else None
        except Exception as e:
            # A client's slip, not a fault here: it is answered, and counted in
            # Plugin Health, and the event log is left alone.
            self.logger.debug(f"A request was not valid JSON: {type(e).__name__}")
            with self._telemetry_lock:
                self._bad_json_count = getattr(self, "_bad_json_count", 0) + 1
            return self._json_response(
                self._json_error(None, -32700, "Parse error"),
                status=200
            )

        # Half of an emoji (JSON lets one half of the pair through on its own)
        # cannot be written in any encoding, and real Indigo stops this plugin
        # the moment one reaches it, even in a log line. So the request goes no
        # further than this: not logged, not kept, not run.
        half = half_character_in(payload)
        if half:
            is_request = (isinstance(payload, dict) and "id" in payload
                          and self._usable_id(payload["id"]))
            return self._json_response(
                self._json_error(payload["id"] if is_request else None, -32600,
                                 f"Invalid Request: the text at {half} holds half of an emoji "
                                 f"or other character, which cannot be stored or logged. "
                                 f"Nothing was run. Send the whole character, or leave it out."),
                status=200 if is_request else 400)

        # Handle empty or invalid payload
        if not payload:
            return self._json_response(
                self._json_error(None, -32600, "Invalid Request"),
                status=200
            )

        # MCP 2025-06-18 spec removes support for JSON-RPC batching
        if isinstance(payload, list):
            self.logger.debug("Batch requests not supported")
            return self._json_response(
                self._json_error(None, -32600, "Batch requests not supported"),
                status=200
            )
        
        # The request id is read BEFORE dispatch, so even an unexpected fault
        # below is answered against the id the client is waiting on. A reply
        # with no id leaves that request pending in the client for ever.
        msg_id = payload.get("id") if isinstance(payload, dict) else None

        # A JSON-RPC RESPONSE from the client (an id, a result or error, no
        # method). This server never sends the client a request, so there is
        # nothing to match it to; it is accepted and dropped, as the
        # Streamable HTTP transport requires: 202, no body.
        if (isinstance(payload, dict) and payload.get("jsonrpc") == "2.0"
                and "method" not in payload and "id" in payload
                and ("result" in payload or "error" in payload)):
            return self._accepted()

        is_notification = isinstance(payload, dict) and "id" not in payload

        # An id that is null, true, a list or the like matches no request the
        # client is waiting on, so the caller would never learn what was done.
        if isinstance(payload, dict) and "id" in payload and not self._usable_id(msg_id):
            self.logger.debug("Refused a request whose id is not a string or a whole number")
            return self._json_response(
                self._json_error(None, -32600,
                                 "Invalid Request: the id must be a string or a whole number. "
                                 "Nothing was run."),
                status=400)

        # A REQUEST sent without an id (tools/call, resources/read...) is not a
        # notification, whatever its shape. It is never run: the caller could
        # not be told what happened, so a switch or a delete would take effect
        # behind a bare 202.
        if is_notification and self._is_idless_request(payload):
            name = short_label(payload["method"])
            self.logger.debug(f"Refused {name} sent without an id")
            return self._json_response(
                self._json_error(None, -32600,
                                 f"Invalid Request: '{name}' is a request and "
                                 f"needs an id; nothing was run"),
                status=400)

        # Process single message
        try:
            # Single message
            resp = self._dispatch_message(payload, headers)

            # A notification the server accepts gets 202 Accepted and no body
            # (MCP Streamable HTTP, 2025-03-26 and 2025-06-18). One it cannot
            # accept — not a JSON-RPC message at all — gets 400. Until 3.3.0
            # both got 200 with "{}".
            if is_notification:
                if isinstance(resp, dict) and "error" in resp:
                    return self._json_response(resp, status=400)
                return self._accepted()
            if resp is None:
                # A notification method sent WITH an id: it is answered as the
                # request it claims to be, with an empty result, never "null".
                resp = {"jsonrpc": "2.0", "id": msg_id, "result": {}}

            # An HTTP status other than 200, asked for by the dispatcher: 404
            # for a session this server does not know, 400 for a missing one.
            status = 200
            if isinstance(resp, dict) and "_http_status" in resp:
                status = resp.pop("_http_status")

            # Check for session ID in response
            extra_headers = {}
            if isinstance(resp, dict) and "_mcp_session_id" in resp:
                session_id = resp.pop("_mcp_session_id")
                extra_headers["Mcp-Session-Id"] = session_id

            return {
                "status": status,
                "headers": {
                    "Content-Type": "application/json; charset=utf-8",
                    **extra_headers
                },
                "content": wire_json(resp)
            }

        except Exception:
            self.logger.exception("Unhandled MCP error")
            if is_notification:
                # A notification never gets a reply, fault or not.
                return self._accepted()
            return self._json_response(
                self._json_error(msg_id, -32603, "Internal error"),
                status=200
            )

    @staticmethod
    def _is_idless_request(payload: Dict[str, Any]) -> bool:
        """A well-formed JSON-RPC message with no id whose method is not a
        notification, in either protocol version."""
        method = payload.get("method")
        return (payload.get("jsonrpc") == "2.0" and isinstance(method, str)
                and not method.startswith("notifications/"))

    @staticmethod
    def _usable_id(value: Any) -> bool:
        """An id a reply can be matched to: text or a whole number. true is an
        int to Python, and NaN is a float that JSON cannot carry back."""
        if isinstance(value, float):
            return value.is_integer()
        return isinstance(value, (str, int)) and not isinstance(value, bool)

    @staticmethod
    def _accepted() -> Dict[str, Any]:
        """202 Accepted: a notification or response taken in.

        The body is ONE SPACE, not empty. Indigo's web server refuses a reply
        whose "content" is empty or missing, answering the client 500 "incorrect
        value returned from plugin" and logging a Web Server Error, while it
        passes 202 itself through untouched (measured live 25-09-2026 against
        3.3.0, which sent "" and logged one error per new MCP session). A client
        ignores the body of a 202, so a single space is the nearest thing to
        "no body" this server can send.
        """
        return {"status": 202, "headers": {}, "content": " "}
    
    def _guard(self) -> OriginGuard:
        guard = getattr(self, "_origin_guard", None)
        if guard is None:
            guard = self._origin_guard = OriginGuard()
        return guard

    def _origin_allowed(self, origin: Optional[str]) -> bool:
        return self._guard().allowed(origin)

    def find_own_names(self) -> None:
        """Called once as the plugin starts, so that the first page opened by
        this Mac's own name is not refused while the name is looked up."""
        self._guard().look_up_now()

    def _dispatch_message(
        self,
        msg: Dict[str, Any],
        headers: Dict[str, str]
    ) -> Optional[Dict[str, Any]]:
        """
        Dispatch a single JSON-RPC message.

        Args:
            msg: JSON-RPC message
            headers: Request headers

        Returns:
            JSON-RPC response or None for notifications
        """
        # Validate JSON-RPC structure
        msg_id = msg.get("id") if isinstance(msg, dict) else None  # None for notifications
        if (not isinstance(msg, dict) or msg.get("jsonrpc") != "2.0"
                or not isinstance(msg.get("method"), str)):
            self.logger.debug("Invalid JSON-RPC message structure")
            return self._json_error(msg_id, -32600, "Invalid Request")

        method = msg["method"]
        params = msg.get("params")
        if params is None:
            params = {}
        elif not isinstance(params, dict):
            # MCP parameters are always an object. A list (legal in bare
            # JSON-RPC) used to reach params.get() and come back as -32603
            # with a traceback in the log.
            return self._json_error(msg_id, -32602, "Invalid params: params must be a JSON object")

        self._note_go_between(headers, method, params)

        # Log incoming request at INFO level (concise)
        session_id = headers.get("mcp-session-id", "")
        session_short = short_label(session_id[:8]) if session_id else "none"

        # Format method for logging
        shown = short_label(method)       # the caller's text, wherever it is logged
        if shown.startswith("notifications/"):
            log_method = shown.replace("notifications/", "notify:")
        elif "/" in shown:
            log_method = shown.replace("/", ":")
        else:
            log_method = shown

        # DEBUG, not INFO: this runs for every request, and INFO is for
        # something that changed.
        self.logger.debug(f"📨 {log_method} | session: {session_short}")
        
        # MCP 2026-07-28 (3.7.0): a request whose params._meta names its
        # protocol version is MODERN. There is no handshake and no session;
        # it is served on its own, statelessly. Everything below this branch
        # is the 2025-06-18 path, unchanged.
        meta = era.request_meta(params)
        if meta is not None:
            return self._dispatch_modern(msg, msg_id, method, params, meta, headers)

        # MCP 2025-06-18 requires MCP-Protocol-Version header for HTTP transport.
        # A PRESENT-but-mismatched version is always wrong, so enforce this
        # independently of the session-store state below. (Previously this was
        # also gated on `and self._sessions`, so the empty-_sessions reconnect
        # window after a restart silently accepted a mismatched protocol version.)
        # A missing header is still tolerated — only a wrong one is rejected.
        protocol_version_header = headers.get("mcp-protocol-version")
        if method != "initialize" and not method.startswith("notifications/"):
            if protocol_version_header and protocol_version_header != self.PROTOCOL_VERSION:
                self.logger.debug(f"Invalid protocol version: "
                                  f"{short_label(protocol_version_header)}")
                if protocol_version_header in era.MODERN_VERSIONS:
                    # A modern header on a body without the modern _meta: the
                    # request is missing a required field (basic/index: -32602,
                    # HTTP 400).
                    return self._http_error(
                        400, msg_id, -32602,
                        f"Invalid params: a {protocol_version_header} request must carry "
                        f"{era.META_PROTOCOL_VERSION} in params._meta")
                # 400 Bad Request, as the 2025-06-18 transport requires.
                return self._http_error(400, msg_id, -32600,
                                        f"Unsupported protocol version: {protocol_version_header}")

        # Session validation (skip for initialize and notifications).
        # NOTE: the `and self._sessions` grace clause is deliberately retained.
        # After a Claude Bridge restart every client still holds a pre-restart
        # session id. The bundled proxy (1.4+) re-handshakes on a session error,
        # but other clients (mcp-remote, a hand-written one) may not, and the
        # empty-store grace is what lets those carry on after a restart.
        #
        # Once sessions exist, the HTTP status says what is wrong, as the
        # Streamable HTTP transport requires: 404 Not Found for a session id
        # this server does not know (the client must initialize again) and 400
        # Bad Request for no session id at all. The JSON-RPC body still names
        # the session, so a client that reads only the body can recover too.
        #
        # `server/discover` is exempt too (3.6.1). A modern one never reaches
        # here (it carries _meta, see above); one WITHOUT the modern _meta is
        # not a request either era defines, so it gets a plain -32601 from the
        # unknown-method branch rather than a session error.
        session_id = headers.get("mcp-session-id")
        if (method not in ("initialize", "server/discover")
                and not method.startswith("notifications/") and self._sessions):
            with self._sessions_lock:
                known = bool(session_id) and session_id in self._sessions
                if known:
                    self._sessions[session_id]["last_seen"] = time.time()
            if not known:
                self.logger.debug(f"{'Unknown' if session_id else 'Missing'} session ID for {shown}")
                if session_id:
                    return self._http_error(404, msg_id, -32600,
                                            "Unknown or expired Mcp-Session-Id: send initialize "
                                            "to start a new session")
                return self._http_error(400, msg_id, -32600, "Missing Mcp-Session-Id header")

        # Route to appropriate handler
        if method == "initialize":
            return self._handle_initialize(msg_id, params, headers)
        elif method == "ping":
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}
        elif method == "notifications/cancelled":
            self._handle_cancelled(params)
            return None
        elif method == "notifications/initialized":
            return None

        # Tools, resources and prompts: the same in both eras.
        resp = self._route_shared(msg_id, method, params, headers)
        if resp is not None:
            return resp

        # Unknown method
        if method.startswith("notifications/"):
            # Unknown notifications ignored gracefully
            return None
        self.logger.debug(f"Unknown method: {shown}")
        return self._json_error(msg_id, -32601, "Method not found")

    def _route_shared(self, msg_id: Any, method: str, params: Dict[str, Any],
                      headers: Dict[str, str]) -> Optional[Dict[str, Any]]:
        """The methods both protocol eras serve the same way. None for any
        other method, so each era decides what an unknown one gets."""
        if method in self._NEED_SOME_SCOPE:
            # A key scopes.json gives no scopes at all is shown nothing: not
            # the tool list, not the prompts. (Resources need read already.)
            refused = self._no_scope_refusal(msg_id, headers, method)
            if refused:
                return refused
        if method in self._RATE_LIMITED_METHODS:
            # The same data as the read tools, so the same per-key limit.
            limited = self._rate_limit_refusal(msg_id, headers, method)
            if limited:
                return limited
        if method == "tools/list":
            return self._handle_tools_list(msg_id, params, headers)
        if method == "tools/call":
            return self._handle_tools_call(msg_id, params, headers)
        if method == "resources/list":
            return self._handle_resources_list(msg_id, params, headers)
        if method == "resources/read":
            return self._handle_resources_read(msg_id, params, headers)
        if method == "resources/templates/list":
            return self._handle_resource_templates_list(msg_id, params, headers)
        if method == "prompts/list":
            from .prompts import list_prompts
            return {"jsonrpc": "2.0", "id": msg_id, "result": {"prompts": list_prompts()}}
        if method == "prompts/get":
            from .prompts import PromptArgumentRefused, get_prompt
            p_args = params.get("arguments") or {}
            if not isinstance(p_args, dict):
                return self._json_error(msg_id, -32602, "Invalid params: arguments must be a JSON object")
            try:
                result = get_prompt(str(params.get("name") or ""), p_args)
            except PromptArgumentRefused as exc:
                return self._json_error(msg_id, -32602, str(exc))
            if result is None:
                return self._json_error(msg_id, -32602, f"Unknown prompt: '{short_label(params.get('name'))}'")
            return {"jsonrpc": "2.0", "id": msg_id, "result": result}
        return None

    # Methods a key with no scopes at all is refused (tools/call and the
    # resources check their own scopes), and the methods counted against a
    # key's rate limit besides tools/call.
    _NEED_SOME_SCOPE = frozenset({"tools/list", "prompts/list", "prompts/get"})
    _RATE_LIMITED_METHODS = frozenset({"resources/read", "prompts/get"})

    def _no_scope_refusal(self, msg_id: Any, headers: Optional[Dict[str, str]],
                          what: str) -> Optional[Dict[str, Any]]:
        """A refusal for a key that scopes.json lists with no scopes, or
        does not list when there is no default; None otherwise."""
        bearer = self._extract_bearer(headers or {})
        if self.scope_manager.has_any_scope(bearer):
            return None
        self.logger.warning(f"⛔ {what} refused: key "
                            f"'{self.scope_manager.name_for_token(bearer)}' has no scopes")
        return self._json_error(msg_id, -32099, NO_SCOPES_MESSAGE)

    def _rate_key(self, bearer: Optional[str], headers: Optional[Dict[str, str]]) -> str:
        """The rate-limit bucket for a caller: its key, or with no Bearer
        header one shared "anonymous" bucket. Never a session id: initialize
        is free, so a caller with no key that took a new session for each
        burst would get a fresh bucket each time, and a session id the client
        made up would do the same."""
        return bearer or "anonymous"

    def _rate_limit_refusal(self, msg_id: Any, headers: Optional[Dict[str, str]],
                            what: str) -> Optional[Dict[str, Any]]:
        bearer = self._extract_bearer(headers or {})
        scopes = self.scope_manager.scopes_for_token(bearer)
        try:
            self.rate_limiter.check(self._rate_key(bearer, headers), scopes)
        except RateLimitExceeded as rle:
            self.logger.warning(f"⛔ Rate limit hit ({rle.window}) for {what}")
            return self._json_error(
                msg_id, -32099,
                f"Rate limit exceeded: {rle.window}={rle.limit}; retry in {int(rle.retry_after)}s")
        return None

    def _dispatch_modern(self, msg: Dict[str, Any], msg_id: Any, method: str,
                         params: Dict[str, Any], meta: Dict[str, Any],
                         headers: Dict[str, str]) -> Optional[Dict[str, Any]]:
        """Serve one MCP 2026-07-28 message. No session is read, checked or
        minted. The checks run in the order the failures are most useful to
        a client: a version it can retry with first, then a malformed
        request, then headers that disagree with the body."""
        if "id" not in msg:
            # The only client notification the revision defines is
            # notifications/cancelled, and it sets no header rules for a
            # notification POST. Accept, and act on a cancellation.
            if method == "notifications/cancelled":
                self._handle_cancelled(params)
            return None

        version = meta.get(era.META_PROTOCOL_VERSION)
        if not isinstance(version, str) or version not in era.MODERN_VERSIONS:
            self.logger.debug(f"Modern request for unsupported protocol "
                              f"'{short_label(version)}'")
            return self._http_error(
                400, msg_id, era.UNSUPPORTED_PROTOCOL_VERSION, "Unsupported protocol version",
                data={"supported": list(era.SUPPORTED_VERSIONS),
                      "requested": short_label(version) if isinstance(version, str) else "not text"})

        if not isinstance(meta.get(era.META_CLIENT_CAPABILITIES), dict):
            return self._http_error(
                400, msg_id, -32602,
                f"Invalid params: {era.META_CLIENT_CAPABILITIES} is required in params._meta")

        problem = era.header_problem(method, params, version, headers)
        if problem:
            self.logger.debug(f"Header mismatch on {short_label(method)}: "
                              f"{short_label(problem, 200)}")
            return self._http_error(400, msg_id, era.HEADER_MISMATCH, f"Header mismatch: {problem}")

        self._note_modern_client(meta, method)

        if method == "server/discover":
            resp = {"jsonrpc": "2.0", "id": msg_id, "result": {
                "supportedVersions": list(era.SUPPORTED_VERSIONS),
                "capabilities":      {**self._server_capabilities(),
                                      "extensions": {era.TASKS_EXTENSION: {}}},
                "instructions":      INSTRUCTIONS,
            }}
        elif method in era.TASK_METHODS:
            resp = self._handle_task(msg_id, method, params, meta, headers)
        elif method == "tools/call" and era.names_extension(meta, era.TASKS_EXTENSION):
            with exec_lock.offering_tasks() as offer:
                resp = self._route_shared(msg_id, method, params, headers)
            if offer.job is not None and "result" in resp:
                # In place of "running" and a job_id to collect.
                exec_lock.task_id_for(offer.job)
                resp["result"] = {"resultType": "task",
                                  **exec_lock.task_fields(offer.job, finished=False),
                                  "pollIntervalMs": era.TASK_POLL_MS}
        elif method in era.MODERN_METHODS:
            resp = self._route_shared(msg_id, method, params, headers)
        else:
            resp = None
        if resp is None:
            # Streamable HTTP 2026-07-28: an RPC the server does not implement
            # is 404 with -32601. That includes initialize and ping, which the
            # revision removed.
            self.logger.debug(f"Unknown method for MCP {version}: {short_label(method)}")
            return self._http_error(404, msg_id, -32601, "Method not found")
        return self._modernise_reply(method, params, resp)

    def _handle_task(self, msg_id: Any, method: str, params: Dict[str, Any],
                     meta: Dict[str, Any], headers: Dict[str, str]) -> Dict[str, Any]:
        """tasks/get, tasks/update and tasks/cancel: a background run of
        execute_indigo_python or run_script, for a client that knows tasks.
        Never waits."""
        if not era.names_extension(meta, era.TASKS_EXTENSION):
            return self._http_error(
                400, msg_id, era.MISSING_CLIENT_CAPABILITY, "Missing required client capability",
                data={"requiredCapabilities": {"extensions": {era.TASKS_EXTENSION: {}}}})
        limited = self._rate_limit_refusal(msg_id, headers, method)
        if limited:
            return limited
        bearer = self._extract_bearer(headers)
        caller = exec_lock.set_caller(bearer)
        try:
            job = exec_lock.job_for_task(params.get("taskId"))
        finally:
            exec_lock.reset_caller(caller)
        if job is None:
            return self._json_error(msg_id, -32602, "Unknown task: no such task, or it has expired")
        collect = {"job_id": job.job_id, "wait_seconds": 0}
        try:
            # A key that has lost the scope to run code may not follow a run.
            self.scope_manager.check(bearer, job.tool, collect)
        except ScopeDenied as sd:
            return self._json_error(msg_id, -32099, str(sd))

        if method != "tasks/get":
            # An update answers a question a task asked, and these ask none.
            if method == "tasks/cancel":
                exec_lock.ask_to_cancel(job)
            return {"jsonrpc": "2.0", "id": msg_id, "result": {}}

        result: Dict[str, Any] = {}
        finished = job.done.is_set()
        if finished:
            # The tool's own door, so that the result is hidden, cut, counted
            # and recorded as it is for any other client.
            reply = self._handle_tools_call(msg_id, {"name": job.tool, "arguments": collect},
                                            headers)
            if "result" not in reply:
                return reply
            result["result"] = era.decorate_result("tools/call", reply["result"],
                                                   self._server_info())
        return {"jsonrpc": "2.0", "id": msg_id, "result": {
            **exec_lock.task_fields(job, finished), "pollIntervalMs": era.TASK_POLL_MS, **result}}

    def _modernise_reply(self, method: str, params: Dict[str, Any],
                         resp: Dict[str, Any]) -> Dict[str, Any]:
        """Turn a reply from the shared handlers into a 2026-07-28 one."""
        err = resp.get("error")
        if isinstance(err, dict):
            code = err.get("code")
            if era.is_reserved_refusal(code) and method == "tools/call":
                # Claude Bridge's own refusals (rate limit, access key scope,
                # delete gate) use -32099, inside the range the revision
                # reserves for itself. On a tool call the refusal becomes a
                # tool result marked as an error, so the model reads why and
                # can act on it (pass confirm=true, say it needs admin).
                tool = params.get("name")
                resp = self._tool_result(resp.get("id"), tool if isinstance(tool, str) else "",
                                         str(err.get("message", "")), is_error=True)
            else:
                err["code"] = era.modern_error_code(code)
                return resp
        if isinstance(resp.get("result"), dict):
            era.decorate_result(method, resp["result"], self._server_info())
        return resp

    def _note_modern_client(self, meta: Dict[str, Any], method: str) -> None:
        """Remember who speaks 2026-07-28 to this server, for Plugin Health.
        There is no session to count, so a client is known by the name it
        gives. Lazily created: tests build the handler without __init__."""
        info = meta.get(era.META_CLIENT_INFO)
        if not isinstance(info, dict):
            info = {}
        name = short_label(info.get("name") or "unknown")
        now_ts = time.time()
        lock = getattr(self, "_modern_lock", None)
        if lock is None:
            lock = self._modern_lock = threading.Lock()
        with lock:
            clients = getattr(self, "_modern_clients", None)
            if clients is None:
                clients = self._modern_clients = {}
            entry = clients.get(name)
            if entry is None:
                if len(clients) >= 50:          # a client cannot grow this without bound
                    oldest = min(clients, key=lambda k: clients[k]["last_seen"])
                    del clients[oldest]
                entry = clients[name] = {"first_seen": now_ts, "requests": 0}
            entry["last_seen"] = now_ts
            entry["requests"] += 1
            entry["version"] = short_label(info.get("version") or "", 40)
        if method == "server/discover":
            self.logger.debug(f"server/discover from {name} (MCP 2026-07-28)")

    def _server_capabilities(self) -> Dict[str, Any]:
        """What this server offers, the same in both eras.

        ONLY what this server can actually honour. There is no push channel
        to a client: IWS answers one request with one plain JSON response,
        never an open stream. So a `listChanged` notification can never be
        sent, and `logging` (server-initiated notifications/message, plus a
        logging/setLevel this server does not implement) can never be
        honoured either.

        Advertising them was not harmless. A client told it will be notified
        when the tool list changes has no reason to re-read it — which is
        exactly why a session connected before v2.24.0 went on stripping the
        new `confirm` argument for hours while the plugin refused calls that
        were correctly made (29-08-2026). The honest declaration makes a
        client re-read on its own terms instead of waiting for a message that
        will never arrive.

        `subscribe: False` STAYS: that is an accurate statement that resource
        subscription is unsupported. If a real push channel is ever added,
        the claims can come back with it.
        """
        return {
            "prompts": {},
            "resources": {"subscribe": False},
            "tools": {},
        }

    def _server_info(self) -> Dict[str, str]:
        """Name and version, as initialize and every modern result give them."""
        return {
            "name": "Indigo Claude Bridge",
            "version": (self.plugin.pluginVersion
                        if self.plugin and hasattr(self.plugin, "pluginVersion")
                        else "unknown"),
        }

    def _handle_initialize(
        self,
        msg_id: Any,
        params: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Handle initialize request.

        Version negotiation per MCP 2025-06-18: a client asking for a version
        this server does not speak gets a normal reply carrying the version it
        DOES speak, and decides for itself whether to carry on. Until 3.0.2 it
        got -32602 instead, which a client that could have spoken 2025-06-18
        read as "this server is broken".
        """
        requested_version = str(params.get("protocolVersion") or "")
        client_info = params.get("clientInfo")
        if not isinstance(client_info, dict):
            client_info = {}      # null or junk must not fail the handshake
        client_name = short_label(client_info.get("name") or "Unknown")

        if requested_version != self.PROTOCOL_VERSION:
            self.logger.debug(f"Client asked for protocol '{short_label(requested_version)}'; "
                              f"offering {self.PROTOCOL_VERSION}")

        # Create new session. Each session remembers the key that made it,
        # so one key re-initialising in a loop pushes out only its own.
        bearer = self._extract_bearer(headers or {})
        owner = bearer or "anonymous"
        session_id = secrets.token_urlsafe(24)
        now_ts = time.time()
        with self._sessions_lock:
            self._prune_sessions_locked(now_ts)
            self._evict_own_sessions_locked(owner)
            self._sessions[session_id] = {
                "created": now_ts,
                "last_seen": now_ts,
                # Only what is used, cut short: the client chooses this text.
                "client_info": {"name": client_name,
                                "version": short_label(client_info.get("version") or "", 40)},
                "owner": owner,
            }

        result = {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "protocolVersion": self.PROTOCOL_VERSION,
                "capabilities": self._server_capabilities(),
                "serverInfo": self._server_info(),
                "instructions": INSTRUCTIONS,
            }
        }

        # Add session ID for header
        result["_mcp_session_id"] = session_id

        line = f"\t✅ Client initialized: {client_name} | session: {session_id[:8]}"
        if self._first_init_this_hour(owner, now_ts):
            self.logger.info(line)
        else:
            self.logger.debug(line)

        return result

    def _evict_own_sessions_locked(self, owner: str) -> None:
        """Make room for one more session for `owner` by dropping its own
        least recently used ones. MUST be called with _sessions_lock held."""
        cap = getattr(self, "_session_max_per_key", self.SESSION_MAX_PER_KEY)
        if not self._owner_is_listed(owner):
            cap = min(cap, self.SESSION_MAX_PER_UNLISTED)
        own = sorted((sid for sid, info in self._sessions.items()
                      if info.get("owner", "anonymous") == owner),
                     key=lambda sid: self._sessions[sid].get("last_seen", 0))
        for sid in own[:max(0, len(own) - cap + 1)]:
            self._sessions.pop(sid, None)
            try:
                self.rate_limiter.reset_session(sid)
            except Exception:
                pass

    def _owner_is_listed(self, owner: Optional[str]) -> bool:
        """Whether a session's owner is a key scopes.json lists (always True
        with no scopes.json). A session made with no key is owned by
        "anonymous", which is never listed on a configured install."""
        bearer = None if owner in (None, "anonymous") else owner
        try:
            return bool(self.scope_manager.is_listed(bearer))
        except Exception:
            return False

    def _first_init_this_hour(self, owner: str, now_ts: float) -> bool:
        """True the first time a key initialises in INIT_LOG_INTERVAL, so a
        client re-initialising in a loop cannot flood the event log."""
        seen = getattr(self, "_init_logged", None)
        if seen is None:
            seen = self._init_logged = {}
        last = seen.get(owner)
        if last is not None and now_ts - last < self.INIT_LOG_INTERVAL:
            return False
        if len(seen) > 200:
            seen.clear()
        seen[owner] = now_ts
        return True

    def _handle_cancelled(self, params: Dict[str, Any]):
        """Handle cancellation notification."""
        # In a synchronous implementation, we can't really cancel ongoing work
        # This is for async implementations only
        pass
    
    def _handle_tools_list(
        self, 
        msg_id: Any, 
        params: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Handle tools/list request. A key that scopes.json limits is shown
        only the tools it may call: the rest would be refused, and a client
        that loads every description pays for each one. The scope check on the
        call itself stays the real enforcement."""
        self._maybe_rescan_external_tools()
        granted = self.scope_manager.scopes_for_token(self._extract_bearer(headers or {}))
        limited = self.scope_manager.is_configured
        # Convert tool functions to tool descriptions
        tools = []
        for name, info in self._tools.items():
            if limited and not (scopes_offering(name) & granted):
                continue
            entry = {
                "name": name,
                "description": info["description"],
                "inputSchema": info["inputSchema"]
            }
            annotations = self._tool_annotations(name, info)
            if annotations:
                entry["annotations"] = annotations
            if name == "confirm" and confirm_gate.person_must_approve():
                entry["_meta"] = dict(confirm_gate.ASK_A_PERSON)
            tools.append(entry)
        
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "tools": tools
            }
        }
    
    @staticmethod
    def _tool_annotations(name: str, info: Dict[str, Any]) -> Dict[str, Any]:
        """MCP tool annotations, derived from what the tool already declares.

        readOnlyHint comes from the read scope, except for `confirm`: it needs
        only read scope because the call it confirms was already checked for
        its own, but it carries that call out (a lock, a garage door), so it
        is neither read-only nor safe to send twice. destructiveHint is True
        for the gated deletes, for `confirm`, and for every admin tool —
        arbitrary code, plugin restarts and the like can undo things as
        surely as a delete — and False for an ordinary write. These are hints
        for a client's own prompting (and for the stdio proxy, which resends a
        read-only call after a dropped connection); the scope, delete and
        confirm gates stay the real enforcement.
        """
        spec = registry.spec_for(name)
        if spec is not None:
            carries_out = name in registry.CARRIES_OUT_OTHER_CALLS
            read_only = spec.scope == "read" and not carries_out
            destructive = (spec.gated or spec.scope == "admin" or carries_out
                           or any(sc == "admin" for _, sc in spec.action_scopes))
        elif info.get("external_provider"):
            read_only = not info.get("write", True)
            destructive = bool(info.get("destructive"))
        else:
            return {}
        out: Dict[str, Any] = {"readOnlyHint": read_only}
        if not read_only:
            out["destructiveHint"] = destructive
        return out

    def _handle_tools_call(
        self,
        msg_id: Any,
        params: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """
        Handle tools/call request with rate-limiting, per-token scope checks,
        TTL caching of read-only tools and cache invalidation after mutators.
        """
        headers   = headers or {}
        tool_name = params.get("name")
        tool_args = params.get("arguments")

        # Shape first: a list, a number or an unhashable name used to raise
        # inside the lookups below and come back as -32603 with a traceback.
        if not isinstance(tool_name, str):
            return self._json_error(msg_id, -32602, "Invalid params: the tool name must be a string")
        # Arguments that are not an object are refused only after the rate
        # limit, so the refusal cannot write to the permanent change log
        # faster than the limit allows.
        args_not_object = False
        if tool_args is None:
            tool_args = {}
        elif not isinstance(tool_args, dict):
            args_not_object, tool_args = True, {}

        if tool_name not in self._tools:
            if args_not_object:
                return self._json_error(
                    msg_id, -32602, f"Invalid params: arguments for {tool_name} must be a JSON object")
            return self._json_error(msg_id, -32602, registry.unknown_tool(tool_name))

        # ── Bearer / session identification ─────────────────────────────
        bearer = self._extract_bearer(headers)
        no_cache   = "no-cache" in (headers.get("cache-control") or "").lower()

        # ── Rate limit (admin scope gets 10x by default) ─────────────────
        # Key on the bearer first (stable per credential) so a session-rotating
        # client shares one bucket per token rather than escaping the limit;
        # with no bearer, only a session this server issued has a bucket of
        # its own (see _rate_key). Checked before a `confirm` spends its
        # token, so a confirm that is told to retry still has a token to
        # retry with.
        scopes = self.scope_manager.scopes_for_token(bearer)
        try:
            self.rate_limiter.check(self._rate_key(bearer, headers), scopes)
        except RateLimitExceeded as rle:
            self.logger.warning(f"⛔ Rate limit hit ({rle.window}) for {tool_name}")
            message = (f"Rate limit exceeded: {rle.window}={rle.limit}; "
                       f"retry in {int(rle.retry_after)}s")
            # A write or delete stopped by the limit shows intent, so it is
            # recorded, once per key and tool a minute: a flood stays one line.
            if self._first_refusal_this_minute(bearer, tool_name):
                self._log_change(bearer, tool_name, tool_args, "refused",
                                 error=message + " (further refusals this minute not recorded)")
            return self._json_error(msg_id, -32099, message)

        if args_not_object:
            self._log_change(bearer, tool_name, {}, "refused",
                             error="the arguments were not a JSON object")
            return self._json_error(msg_id, -32602,
                                    f"Invalid params: arguments for {tool_name} must be a JSON object")

        # ── A confirmed call becomes the call it confirms ────────────────
        # The token stands for one exact call made earlier by this same key.
        # From here on it goes through every check as that call (scope,
        # delete gate, arguments), so `confirm` itself grants nothing.
        confirmed = False
        if tool_name == "confirm":
            try:
                coerce_to_schema({"token": tool_args.get("token", "")},
                                 registry.spec_for("confirm").properties, ["token"])
            except Exception as exc:
                return self._refuse_arguments(msg_id, bearer, tool_name, {},
                                              f"Invalid arguments for {tool_name}: {exc}")
            entry, why = self._confirm_store().take(tool_args.get("token"), bearer)
            if entry is None:
                # Never the token itself: it is a credential for one call.
                self.logger.warning(
                    f"⛔ Confirm refused for key "
                    f"'{self.scope_manager.name_for_token(bearer)}': {why}")
                self._log_change(bearer, "confirm", {}, "refused", error=why, always=True)
                return self._tool_result(
                    msg_id, tool_name,
                    json.dumps({"success": False, "error": why}), is_error=True)
            tool_name, tool_args, confirmed = entry["tool"], dict(entry["args"]), True
            if tool_name not in self._tools:
                self._log_change(bearer, tool_name, tool_args, "refused",
                                 error="the confirmed tool no longer exists")
                return self._json_error(msg_id, -32602, registry.unknown_tool(tool_name))

        # ── Scope gate ──────────────────────────────────────────────────
        try:
            self.scope_manager.check(bearer, tool_name, tool_args)
        except ScopeDenied as sd:
            self.logger.warning(
                f"⛔ Scope denied for tool '{tool_name}' "
                f"(token='{self.scope_manager.name_for_token(bearer)}', has={sd.granted})"
            )
            self._log_change(bearer, tool_name, tool_args, "refused", error=str(sd))
            return self._json_error(msg_id, -32099, str(sd))

        spec = registry.spec_for(tool_name)   # None for a plugin-provided tool

        # ── Arguments a tool no longer takes ─────────────────────────────
        # Before every other check, so the answer is what to do instead and not
        # a complaint about something else in the call. One that asks for
        # nothing (a delay of 0) is dropped, as some clients send them all.
        if spec is not None and spec.retired:
            tool_args, why = spec.drop_retired(tool_args)
            if why:
                return self._refuse_arguments(msg_id, bearer, tool_name, tool_args, why)

        # ── A provider's write tool with provider writes switched off ────
        # Before the delete gate and the confirm step: both would put a person
        # to a question whose answer could change nothing.
        external = spec is None and bool(self._tools[tool_name].get("external_provider"))
        external_write = external and bool(self._tools[tool_name].get("write"))
        if external_write and not self._external_writes_allowed():
            self._log_change(bearer, tool_name, tool_args, "refused", error=WRITE_GATE_MESSAGE)
            return self._tool_result(msg_id, tool_name, safe_json_dumps({
                "success": False, "provider": self._tools[tool_name]["external_provider"],
                "error": WRITE_GATE_MESSAGE}), is_error=True)

        # ── Null arguments mean "not given" ──────────────────────────────
        # A JSON null reached the tool as Python None and beat the default:
        # set_enabled(enabled=null) disabled a trigger, and
        # find_automation_references(include_server_check=null) turned its
        # checks off. A null optional argument is now dropped, so the tool's
        # own default applies; a null REQUIRED argument is refused by name.
        # A misnamed one is still caught below, from the names as sent.
        schema   = self._tools[tool_name].get("inputSchema") or {}
        required = set(schema.get("required") or [])
        props    = schema.get("properties") or {}
        sent_names = list(tool_args)
        # One whose schema names null as a value it takes is kept: there it is
        # an answer ("no limit"), not a gap.
        nulls = {k for k, v in tool_args.items()
                 if v is None and "null" not in allowed_types(props.get(k))}
        null_required = sorted(nulls & required)
        if null_required:
            return self._refuse_arguments(
                msg_id, bearer, tool_name, tool_args,
                f"Required argument(s) for {tool_name} cannot be null: {', '.join(null_required)}")
        tool_args = {k: v for k, v in tool_args.items() if k not in nulls}

        # ── Irreversible-delete gate ─────────────────────────────────────
        # Sits AFTER the scope check and is independent of it. Admin scope
        # says the caller is trusted; it cannot say anyone meant to destroy
        # this particular object. Central here rather than in each handler so
        # a new built-in delete tool cannot be added without the gate
        # applying. A plugin-provided tool passes it only when its manifest
        # says "destructive": true; one that does not is the provider's own
        # business, and the delete setting does not cover it.
        try:
            delete_gate.check(tool_name, tool_args)
        except DeleteArgumentError as bad:
            return self._refuse_arguments(msg_id, bearer, tool_name, tool_args,
                                          f"Invalid arguments for {tool_name}: {bad}")
        except DeleteDenied as dd:
            self.logger.warning(f"⛔ Delete refused for '{tool_name}': {dd}")
            self._log_change(bearer, tool_name, tool_args, "refused", error=str(dd))
            # Name what would go with it before confirm is sent, not only
            # after. Never raises.
            return self._json_error(msg_id, -32099,
                                    str(dd) + delete_effects.refusal_note(tool_name, tool_args))
        gated = delete_gate.is_gated(tool_name, tool_args)
        if (spec is not None and spec.gated) or gated:
            # Consumed by the gate above. The handlers are called with
            # **tool_args and none of them takes a `confirm` parameter, so it
            # has to come out here or every gated delete TypeErrors.
            tool_args = {k: v for k, v in tool_args.items() if k != "confirm"}

        # ── Argument validation (required keys present) ──────────────────
        # A lightweight check against the tool's declared inputSchema so a
        # missing required field is refused by name rather than surfacing as
        # an opaque failure of the **kwargs call below.
        missing  = [k for k in required if k not in tool_args]
        if missing:
            return self._refuse_arguments(
                msg_id, bearer, tool_name, tool_args,
                f"Missing required argument(s) for {tool_name}: {', '.join(sorted(missing))}")

        # ── Unknown-argument rejection (v2.12.1) ─────────────────────────
        # A misnamed argument must FAIL LOUDLY, never silently vanish: a
        # dropped/unknown kwarg either TypeErrors in the **kwargs call below or
        # — worse, when a client strips non-schema properties before sending —
        # the parameter's DEFAULT silently wins and the tool does the opposite
        # of what the caller asked (live-hit 17-Jul-2026: enable_device called
        # with enable=false ran with value=True and re-enabled the device while
        # reporting success). Name the unknowns AND the valid names in the error.
        if props:
            unknown = [k for k in sent_names if k not in props]
            if unknown:
                return self._refuse_arguments(
                    msg_id, bearer, tool_name, tool_args,
                    f"Unknown argument(s) for {tool_name}: {', '.join(sorted(unknown))} "
                    f"— valid arguments: {', '.join(sorted(props))}")

        # ── Every argument checked against its schema ────────────────────
        # Converted where the schema asks for another type ("5" for a number),
        # then checked: type, choices, size, blank text. Nothing after this
        # line sees an argument its schema cannot hold.
        try:
            tool_args = coerce_to_schema(tool_args, props, required)
        except Exception as exc:
            return self._refuse_arguments(msg_id, bearer, tool_name, tool_args,
                                          f"Invalid arguments for {tool_name}: {exc}")

        # ── What the call acts on, and the confirm step ─────────────────
        # A tool that declares `actuates=` has its target worked out here, once,
        # with the tool's own resolver, and runs with that object's id: so the
        # confirm step judges exactly what the tool will act on, and a token
        # stores the id, not a name that could mean something else later.
        target = None
        resolve_started = time.perf_counter()
        if spec is not None and spec.actuates:
            try:
                target = confirm_gate.resolve_target(self, tool_name, tool_args)
            except Exception as exc:                            # noqa: BLE001
                # Refused, never held: a token for a call whose target is not
                # known would let the confirm resolve the name afresh and run
                # on an object nobody was shown. Nothing runs; the client may
                # simply try again.
                self.logger.warning(f"Confirm step: could not resolve the target of "
                                    f"{tool_name}: {exc}")
                what = ("look the device up" if spec.actuates == "device"
                        else "work out what this call acts on")
                # A confirmed call has spent its token, so only the original
                # call can be tried again.
                then = ("nothing was done; make the original call again if the person still "
                        "wants it." if confirmed else "nothing was done. Try again in a moment.")
                refusal = {"success": False,
                           "error": f"Claude Bridge could not {what} just now ({exc}), so {then}"}
                self._log_change(bearer, tool_name, tool_args, "failed",
                                 error=refusal["error"])
                return self._tool_result(msg_id, tool_name, json.dumps(refusal),
                                         is_error=True)
            if target.refusal is not None:
                self._log_change(bearer, tool_name, tool_args, "failed",
                                 error=str(target.refusal.get("error")))
                return self._tool_result(msg_id, tool_name, json.dumps(target.refusal),
                                         is_error=True)
            tool_args = target.args

            # Switching a lock through device_control is locking or unlocking
            # it, which needs admin as lock_control does. Applies with the
            # confirm step on or off.
            needed = confirm_gate.device_control_scope(tool_name, tool_args, target)
            if needed:
                try:
                    self.scope_manager.check(bearer, tool_name, tool_args, required=needed)
                except ScopeDenied as sd:
                    self.logger.warning(
                        f"⛔ Scope denied for '{tool_name}' on a lock "
                        f"(token='{self.scope_manager.name_for_token(bearer)}', has={sd.granted})")
                    self._log_change(bearer, tool_name, tool_args, "refused", error=str(sd))
                    return self._json_error(
                        msg_id, -32099, f"{sd} ({confirm_gate.lock_scope_note(target)})")

        # Locks, garage and door controllers, the devices the owner lists, and
        # automations that reach them do nothing on the first call: the reply
        # is a token, and the client must call `confirm` with it. Fails closed:
        # if the check itself breaks, or the target could not be worked out,
        # the call waits.
        detail = None
        if not confirmed and confirm_gate.is_enabled():
            if spec is not None and spec.actuates:
                store = getattr(self, "indidb_store", None)
                reader = getattr(store, "get_structure", None) or (lambda kind, eid: None)
                failing = getattr(store, "current_file_failing", None)
                try:
                    detail = confirm_gate.check(tool_name, tool_args, target, reader,
                                                plugin=getattr(self, "plugin", None),
                                                parse_failing=failing)
                except Exception as exc:                        # noqa: BLE001
                    self.logger.warning(f"Confirm step: could not check {tool_name}: {exc}")
                    detail = {"reason": "Claude Bridge could not check this call",
                              "action": tool_name}
            elif spec is None and self._tools[tool_name].get("confirm"):
                provider = self._tools[tool_name].get("external_provider")
                detail = {"reason": f"the plugin that provides it ({provider}) asks for every "
                                    f"call to be confirmed", "action": tool_name}
        if detail:
            # A confirmed call passes every check again, the delete gate too, so
            # it needs the confirm=true that gate has already been shown.
            token = self._confirm_store().issue(
                bearer, tool_name, {**tool_args, "confirm": True} if gated else tool_args)
            self._log_change(bearer, tool_name, tool_args, "awaiting confirmation")
            return self._tool_result(
                msg_id, tool_name,
                safe_json_dumps(confirm_gate.challenge(token, tool_name, detail, tool_args),
                                indent=None),
                is_error=False)

        # What the call is about to change, for the change log: afterwards a
        # deleted object has no name to give.
        about = None
        if getattr(self, "change_log", None) is not None:
            about = change_record.before_call(tool_name, tool_args, target.obj if target else None,
                                              getattr(self, "plugin", None))

        start = time.time()
        ok = False
        cache_hit = False
        resp_bytes = 0
        result = None
        failure = None          # the error text, for the change log
        try:
            # Cache-aware dispatch — only for tools in the read allow-list
            def _compute():
                return self._tools[tool_name]["function"](**tool_args)

            # Tools return an {"error": ...} payload instead of raising, so the
            # cache must NOT store an error result (it would be replayed as a
            # "hit" for the full TTL). cache_ok gates storage on a healthy result.
            # The key making the call, so a background job it starts belongs
            # to it, and only it can collect the job's result.
            from .common import text_filter
            caller_token = exec_lock.set_caller(bearer)
            # What a text search must hide from this key (none for admin).
            hide_token = text_filter.set_secrets(
                None if "admin" in scopes else lambda: self._get_secret_redactor().load())
            try:
                result, cache_hit = self.tool_cache.get_or_compute(
                    tool_name, tool_args, _compute, no_cache=no_cache,
                    cache_ok=self._storable,
                )
            finally:
                text_filter.reset_secrets(hide_token)
                exec_lock.reset_caller(caller_token)
            if target is not None and target.match:
                note = dict(target.match)
                if tool_name == "device_control":
                    # The time from the name to the reply, as the tool gave it
                    # when it resolved the name itself.
                    note["elapsed_ms"] = round((time.perf_counter() - resolve_started) * 1000)
                result = self._with_match_note(result, note)
            # A result that carries an error is a FAILED call. The earlier
            # except-only handling never saw it (the tool swallowed its own
            # exception and returned an error dict), so telemetry counted it as a
            # success and the sensitive-tool scrub never fired. Correct both here.
            ok = self._result_ok(result)
            if not ok:
                with self._telemetry_lock:
                    self._tool_error_count += 1
                if spec is not None and spec.redact:
                    result = self._redact_error_result(result)
                elif spec is not None and spec.sensitive:
                    result = self._scrub_sensitive_error(result)
            # A tool that shows file or log text — a script, an automation's
            # embedded script, the event log — can carry a credential the owner
            # typed into it. A caller without admin gets every known secret
            # value blanked, on success as well as failure. The cache holds the
            # plain reply; each caller's copy is redacted on the way out.
            # The change log goes further for a caller without admin: an
            # admin call's arguments and error text are left out altogether,
            # since they hold what admin tools exist to keep from it (the
            # Python run, an email's body, a webhook's address).
            if tool_name == "change_log" and "admin" not in scopes:
                result = change_log_mod.withhold_admin_args(result)
            # The reply hides a credential's value and the cache holds it so;
            # a caller with admin has it put back.
            if tool_name == "get_variable_by_id" and "admin" in scopes:
                result = self._with_variable_value(result)
            if spec is not None and spec.redact_output and "admin" not in scopes:
                result, redacted_ok = self._redact_for_non_admin(tool_name, result)
                ok = ok and redacted_ok
            # Payload size — the real cost driver is how much the CLIENT has to
            # read, not server latency; surfaced per-tool via /health.
            resp_bytes = len(result) if isinstance(result, (str, bytes)) else 0

            # Mutating tools invalidate related cache buckets
            if not cache_hit:
                dropped = self.tool_cache.invalidate_for_tool(tool_name)
                if dropped:
                    self.logger.debug(
                        f"Cache: dropped {dropped} entries after {tool_name}"
                    )
                # If the tool changed entity STRUCTURE (added/removed/renamed a
                # device/variable/action), the next search rebuilds the index.
                # Indigo's own callback for the change marks it too, and the
                # one rebuild covers both; rebuilding here made it two. Changes
                # made any other way, arbitrary code included, reach it through
                # those callbacks alone.
                if spec is not None and spec.refresh_search and self.entity_index_manager:
                    self.entity_index_manager.mark_dirty()

            return self._tool_result(msg_id, tool_name, result, is_error=not ok,
                                     cache_hit=cache_hit)

        except Exception as e:
            with self._telemetry_lock:
                self._tool_error_count += 1
            self.logger.error(f"Tool {tool_name} error: {e}")
            # Don't echo a secret-bearing tool's raw exception back to the client
            # (the response can travel over the reflector). Full detail is logged
            # above; the client gets a generic pointer to the log.
            if spec is not None and spec.redact:
                detail = self._redact_error_text(str(e))
            elif spec is not None and spec.sensitive:
                detail = "see the Claude Bridge event log for details"
            else:
                detail = str(e)
            failure = str(e)
            # A tool that failed is a tool RESULT with isError, not a protocol
            # error (MCP 2025-06-18): the model reads it and can correct
            # itself, where a JSON-RPC error is for the client, not the model.
            return self._tool_result(msg_id, tool_name,
                                     f"Tool '{tool_name}' execution failed: {detail}",
                                     is_error=True)
        finally:
            # What another plugin's tool changed is not known, nor whether one
            # that failed changed something first, so no cached read is kept.
            if external_write:
                self.tool_cache.clear()
            duration_ms = int((time.time() - start) * 1000)
            # deque(maxlen) self-trims; append is atomic but lock anyway so the
            # health snapshot never reads a torn list.
            with self._telemetry_lock:
                self._tool_call_log.append({
                    "name":        tool_name,
                    "duration_ms": duration_ms,
                    "ok":          ok,
                    "cache_hit":   cache_hit,
                    "bytes":       resp_bytes,
                    "ts":          time.time(),
                })
            if not cache_hit:
                outcome, job_id, error = self._change_outcome(result, ok, failure)
                self._log_change(bearer, tool_name, tool_args, outcome,
                                 error=error, duration_ms=duration_ms, job_id=job_id,
                                 about=about)

    def _refuse_arguments(self, msg_id: Any, bearer: Optional[str], tool_name: str,
                          tool_args: Any, message: str) -> Dict[str, Any]:
        """The reply to a known tool's arguments that cannot be used: missing,
        unknown, no longer taken, or of the wrong type or value. A tool result
        marked as an error, not a -32602: MCP has said since 2025-11-25 that
        clients should show the model such a result, so that it can put the
        call right, and need not show it a protocol error. An older client may
        be answered so too. Recorded in the change log when the tool is a
        write or admin one: nothing ran, but the call shows what someone tried
        to change."""
        self._log_change(bearer, tool_name, tool_args, "refused", error=message)
        return self._tool_result(msg_id, tool_name, message, is_error=True)

    def _first_refusal_this_minute(self, bearer: Optional[str], tool_name: str) -> bool:
        """True for the first rate-limit refusal of a key and tool in a
        minute, so a flood of refused calls is one change-log line."""
        seen = getattr(self, "_rate_refusals_logged", None)
        if seen is None:
            seen = self._rate_refusals_logged = {}
        now_ts = time.time()
        key = (self.scope_manager.name_for_token(bearer), tool_name)
        if now_ts - seen.get(key, 0.0) < 60.0:
            return False
        if len(seen) > 500:
            seen.clear()
        seen[key] = now_ts
        return True

    def _log_change(self, bearer: Optional[str], tool_name: str, tool_args: Any,
                    outcome: str, *, error: Optional[str] = None,
                    duration_ms: Optional[int] = None,
                    job_id: Optional[str] = None, always: bool = False,
                    about: Optional[Dict[str, Any]] = None) -> None:
        """Record a call in the change log when it needs write or admin
        (3.4.0), or when `always` (a refused `confirm`, which is a read tool
        but may be another key trying a token). Never raises: bookkeeping
        must not cost the caller a reply."""
        log = getattr(self, "change_log", None)   # absent on a test skeleton
        if log is None:
            return
        try:
            args = tool_args if isinstance(tool_args, dict) else {}
            required = required_scope_for(tool_name, args)
            if not always and not change_log_mod.is_change(required):
                return
            if outcome != "refused" and change_log_mod.is_collect_only(tool_name, args):
                return
            # A call that did not run changed nothing, so its entry says nothing
            # of the object; only the variable's name is looked at, to know
            # whether the value it was given is a credential.
            named = about
            if about is None and tool_name == "variable_update":
                named = change_record.before_call(tool_name, args)
            args = change_record.args_to_keep(tool_name, args, named)
            log.record(
                key=self.scope_manager.name_for_token(bearer), tool=tool_name,
                args=args, outcome=outcome, duration_ms=duration_ms,
                error=error, job_id=job_id, scope=required, about=about)
        except Exception as exc:        # noqa: BLE001
            self.logger.debug(f"Change log: could not record {tool_name}: {exc}")

    @staticmethod
    def _with_match_note(result: Any, match: Dict[str, Any]) -> Any:
        """Add back the note a device tool gives when it resolved a name
        (matched_device, match_score). The dispatcher now resolves the name
        and hands the tool the id, so the tool no longer adds it itself."""
        if not isinstance(result, str):
            return result
        try:
            obj = json.loads(result)
        except ValueError:
            return result
        if not isinstance(obj, dict):
            return result
        for key, value in match.items():
            obj.setdefault(key, value)
        return safe_json_dumps(obj)

    def _with_variable_value(self, result: Any) -> Any:
        """One variable's reply with the value it hides put back, for a caller
        with admin. If that cannot be done, the value stays hidden."""
        try:
            obj = json.loads(result)
            if not obj.get("masked"):
                return result
            obj["value"] = self.data_provider.variable_value(obj["id"])
            del obj["masked"], obj["masked_note"]
            return safe_json_dumps(obj)
        except Exception as exc:                                # noqa: BLE001
            self.logger.debug(f"Could not read a hidden variable's value: {exc}")
            return result

    def _confirm_store(self) -> "confirm_gate.PendingStore":
        """The pending-confirmation tokens, made on first use (a test skeleton
        built without __init__ gets one too)."""
        store = getattr(self, "_confirm_pending", None)
        if store is None:
            store = confirm_gate.PendingStore()
            self._confirm_pending = store
        return store

    @staticmethod
    def _change_outcome(result: Any, ok: bool, failure: Optional[str]):
        """(outcome, job_id, error) for the change log. A run that was handed
        to a background job reports "running" with its job id, and its end is
        recorded when the job finishes."""
        obj = None
        if isinstance(result, str) and result.lstrip().startswith("{"):
            try:
                obj = json.loads(result)
            except (ValueError, TypeError):
                obj = None
        if ok and isinstance(obj, dict) and obj.get("status") == "running" and obj.get("job_id"):
            return "running", str(obj["job_id"]), None
        # A plugin-provided tool call still going inside its provider: capped
        # (ok) or past its own deadline (not ok). Either way it may still
        # finish, and its end is recorded against call_id when it lands.
        if isinstance(obj, dict) and obj.get("status") == "running" and obj.get("call_id"):
            return "running", str(obj["call_id"]), None
        if ok:
            return "ok", None, None
        if failure:
            return "failed", None, failure
        err = obj.get("error") if isinstance(obj, dict) else None
        return "failed", None, str(err if err is not None else "failed")

    @staticmethod
    def _tool_result(msg_id: Any, tool_name: str, text: Any, *, is_error: bool,
                     cache_hit: bool = False) -> Dict[str, Any]:
        """The tools/call reply. isError is always stated, so a failed call is
        visible to a client that reads only the flag."""
        return {
            "jsonrpc": "2.0",
            "id":      msg_id,
            "result": {
                "content": [
                    {"type": "text", "text": whole_text(text)}
                ],
                "isError": bool(is_error),
                # Hint to clients: 'cache-hit' lets Claude know the data
                # is up to TTL seconds stale; useful when debugging.
                "_meta": {
                    "cache_hit": cache_hit,
                    "tool":      tool_name,
                },
            },
        }

    @classmethod
    def _storable(cls, result: Any) -> bool:
        """May this result be kept in the read cache? Not an error, not a reply
        that says something could not be read (`unreadable`), so the next call
        looks again, and not a reply that says it was read live from Indigo
        (`read_live`): triggers, schedules and control pages tell the plugin
        nothing when they change, so a stored copy of such a search could be
        out of date."""
        if not cls._result_ok(result):
            return False
        if isinstance(result, str) and ('"read_live"' in result or '"unreadable"' in result):
            try:
                obj = json.loads(result)
            except (ValueError, TypeError):
                return True
            return not (isinstance(obj, dict)
                        and (obj.get("read_live") or obj.get("unreadable")))
        return True

    @staticmethod
    def _result_ok(result: Any) -> bool:
        """True if a tool result string does NOT represent an error.

        Tool wrappers return safe_json_dumps({"error":..,"success":False}) on
        failure instead of raising, so the dispatch layer must inspect the
        payload — otherwise error results get cached and replayed for the full
        TTL, counted as successes in telemetry, and (for sensitive tools) leak
        raw error text the except-branch scrub was meant to strip.
        """
        return succeeded(result)

    @staticmethod
    def _scrub_error_result(result: Any) -> str:
        """Replace a sensitive tool's raw error text with a generic pointer.

        The real error is already logged server-side by the tool wrapper; only
        the client copy (which can travel over the reflector) is scrubbed.
        """
        try:
            obj = json.loads(result) if isinstance(result, str) else {}
        except (ValueError, TypeError):
            obj = {}
        if not isinstance(obj, dict):
            obj = {}
        # Build from a WHITELIST rather than overwriting two keys of the original.
        # These tools' failure payloads carry `traceback` (whose last line is the
        # very error text being scrubbed, plus code context), `stderr`, `stdout`
        # and, for run_script, the full script path — so a scrub that only
        # replaced `error` shipped the same secret by another name, and more of
        # it than the exception path ever exposed.
        scrubbed = {
            "success": False,
            "error":   "see the Claude Bridge event log for details",
        }
        # Carried through deliberately: control-flow flags a client needs to act
        # on (a busy refusal must still say WHICH job to collect), none of which
        # can hold tool output or credentials.
        for key in ("timed_out", "busy", "wedged", "wedged_since", "status", "job_id",
                    "running_job_id", "elapsed_seconds"):
            if key in obj:
                scrubbed[key] = obj[key]
        # A refusal to touch the deployed Claude Code proxy is the script
        # tools' own fixed wording, never tool output, so the caller sees it.
        if obj.get("protected_script") is True and isinstance(obj.get("error"), str):
            scrubbed["error"] = obj["error"]
            scrubbed["protected_script"] = True
        return safe_json_dumps(scrubbed)

    def _get_secret_redactor(self) -> SecretRedactor:
        """Build the redactor on first use. Paths are derived from the running
        server, never typed: IndigoSecrets.py sits at the Perceptive Automation
        root, secrets.json under the versioned folder's Preferences."""
        if self._secret_redactor is None:
            import indigo
            install = indigo.server.getInstallFolderPath()
            plugin = self.plugin

            def _plugin_prefs():
                prefs = getattr(plugin, "pluginPrefs", None) if plugin else None
                return dict(prefs) if prefs else {}

            self._secret_redactor = SecretRedactor(
                secrets_py_path=os.path.join(os.path.dirname(install), "IndigoSecrets.py"),
                iws_secrets_path=os.path.join(install, "Preferences", "secrets.json"),
                extra_values=_plugin_prefs,
                logger=self.logger,
            )
        return self._secret_redactor

    def _scrub_sensitive_error(self, result: Any) -> str:
        """A sensitive tool's failure for the caller. A refusal the tool raised
        on purpose for a bad argument (marked `argument_refused`) is fixed
        wording about what the caller sent, so it reaches the caller, with
        every known secret value blanked; if those values cannot be read it
        falls back to the generic scrub. Anything else gets the generic scrub."""
        try:
            obj = json.loads(result) if isinstance(result, str) else result
        except (ValueError, TypeError):
            obj = None
        if (isinstance(obj, dict) and obj.get("argument_refused") is True
                and isinstance(obj.get("error"), str)):
            try:
                values = self._get_secret_redactor().load()
                return safe_json_dumps({
                    "success": False,
                    "error": SecretRedactor.redact_text(obj["error"], values),
                    "argument_refused": True,
                })
            except Exception as exc:
                self.logger.warning(f"Refusal text not checked for credentials "
                                    f"({type(exc).__name__}); sent the generic reply")
        return self._scrub_error_result(result)

    def _redact_error_result(self, result: Any) -> str:
        """Keep a code-running tool's failure output, minus every known secret
        value. Fails closed: any problem loading the values or parsing the
        result falls back to the whole-payload scrub."""
        try:
            values = self._get_secret_redactor().load()
            obj = json.loads(result) if isinstance(result, str) else result
            if not isinstance(obj, dict):
                raise ValueError("failure payload is not a JSON object")
            return safe_json_dumps(SecretRedactor.redact_obj(obj, values))
        except Exception as exc:
            self.logger.warning(
                f"Error redaction unavailable ({type(exc).__name__}); "
                f"returning the scrubbed form instead"
            )
            return self._scrub_error_result(result)

    def _redact_for_non_admin(self, tool_name: str, result: Any):
        """A redact_output tool's reply for a caller without admin: every known
        secret value blanked. Fails closed — if the values cannot be read the
        reply is withheld, never sent unredacted. Returns (reply, ok)."""
        try:
            values = self._get_secret_redactor().load()
            if not isinstance(result, str):
                result = safe_json_dumps(result)
            try:
                obj = json.loads(result)
            except (ValueError, TypeError):
                return SecretRedactor.redact_text(result, values), True
            return safe_json_dumps(SecretRedactor.redact_obj(obj, values)), True
        except Exception as exc:
            self.logger.warning(f"⛔ {tool_name}: could not load the secret values to redact "
                                f"its reply ({type(exc).__name__}); reply withheld")
            return safe_json_dumps({
                "success": False,
                "error": (f"{tool_name} could not check its reply for credentials, so it is "
                          f"withheld from a key without admin scope. See the Claude Bridge "
                          f"event log."),
            }), False

    def _redact_error_text(self, text: str) -> str:
        """String form of _redact_error_result, for the raised-exception path."""
        try:
            return self._blank_secrets(text)
        except Exception:
            return "see the Claude Bridge event log for details"

    def _blank_secrets(self, text: str) -> str:
        """The text with every known secret value replaced. Raises if the
        values cannot be read."""
        return SecretRedactor.redact_text(text, self._get_secret_redactor().load())

    @staticmethod
    def _extract_bearer(headers: Dict[str, str]) -> Optional[str]:
        """Pull the Bearer token out of the Authorization header (case-insensitive)."""
        for key in ("authorization", "Authorization"):
            val = headers.get(key)
            if val:
                parts = val.split(None, 1)
                if len(parts) == 2 and parts[0].lower() == "bearer":
                    return parts[1].strip()
        return None
    
    def _resources_scope_denied(self, msg_id, headers):
        """Resources expose the same read-only data as the READ tools, so they
        must require the 'read' scope too — they previously bypassed the gate
        entirely. Returns a JSON-RPC error dict if denied, else None."""
        bearer = self._extract_bearer(headers or {})
        scopes = self.scope_manager.scopes_for_token(bearer)
        if "read" not in scopes:
            self.logger.warning(
                f"⛔ Scope denied for resources (token="
                f"'{self.scope_manager.name_for_token(bearer)}', has={shown_scopes(sorted(scopes))})"
            )
            return self._json_error(msg_id, -32099,
                                    "Resource access requires 'read' scope")
        return None

    def _handle_resources_list(
        self,
        msg_id: Any,
        params: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Handle resources/list request."""
        denied = self._resources_scope_denied(msg_id, headers)
        if denied:
            return denied
        # A URI with a {placeholder} is a TEMPLATE, not a resource, and is
        # listed by resources/templates/list. resources/list carries only URIs
        # a client can read exactly as given.
        resources = []
        for uri, info in self._resources.items():
            if "{" in uri:
                continue
            resources.append({
                "uri": uri,
                "name": info["name"],
                "description": info["description"],
                "mimeType": "application/json"
            })
        
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "resources": resources
            }
        }

    def _handle_resource_templates_list(
        self,
        msg_id: Any,
        params: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Handle resources/templates/list: the parameterised resources."""
        denied = self._resources_scope_denied(msg_id, headers)
        if denied:
            return denied
        templates = [
            {
                "uriTemplate": uri,
                "name": info["name"],
                "description": info["description"],
                "mimeType": "application/json",
            }
            for uri, info in self._resources.items() if "{" in uri
        ]
        return {"jsonrpc": "2.0", "id": msg_id, "result": {"resourceTemplates": templates}}
    
    def _handle_resources_read(
        self,
        msg_id: Any,
        params: Dict[str, Any],
        headers: Optional[Dict[str, str]] = None,
    ) -> Dict[str, Any]:
        """Handle resources/read request. A uri that is not a string is
        invalid params; a resource that cannot be read is an error reply,
        never a successful read carrying an error object."""
        denied = self._resources_scope_denied(msg_id, headers)
        if denied:
            return denied
        uri = params.get("uri")

        if uri is None or uri == "":
            return self._json_error(msg_id, -32602, "Missing uri parameter")
        if not isinstance(uri, str):
            return self._json_error(msg_id, -32602,
                                    f"Invalid params: uri must be a string, not {type(uri).__name__}")

        if uri in self._resources:
            return self._read_resource(msg_id, uri, self._resources[uri]["function"], (), headers)

        # Parameterised resources (e.g. "indigo://devices/{device_id}")
        for pattern, info in self._resources.items():
            if "{" in pattern:
                base_pattern = pattern.split("{")[0]
                if uri.startswith(base_pattern):
                    param_value = uri[len(base_pattern):]
                    if param_value:
                        return self._read_resource(msg_id, uri, info["function"],
                                                   (param_value,), headers)

        return self._json_error(msg_id, -32002, f"Resource not found: {uri}")

    def _read_resource(self, msg_id: Any, uri: str, function, args: tuple,
                       headers: Optional[Dict[str, str]]) -> Dict[str, Any]:
        shown = short_label(uri)
        try:
            content = function(*args)
        except ResourceNotFound as nf:
            self.logger.debug(f"Resource {shown}: {short_label(nf, 200)}")
            return self._json_error(msg_id, -32002, f"Resource not found: {uri} ({nf})")
        except BadResourceId as bad:
            self.logger.debug(f"Resource {shown}: {short_label(bad, 200)}")
            return self._json_error(msg_id, -32602, f"Invalid params: {bad}")
        except Exception as e:
            self.logger.error(f"Resource {shown} error: {type(e).__name__}: {e}")
            return self._json_error(msg_id, -32603,
                                    "Resource read failed: see the Claude Bridge event log")
        return self._resource_reply(msg_id, uri, content, headers)

    # The resources that show log text or an automation's embedded scripts.
    # For a caller without admin their text is redacted, as the matching tools'
    # replies are (redact_output in the registry).
    _REDACTED_RESOURCE_PREFIXES = ("indigo://logs/", "indigo://triggers/", "indigo://schedules/")

    def _resource_reply(self, msg_id: Any, uri: str, content: Any,
                        headers: Optional[Dict[str, str]]) -> Dict[str, Any]:
        """The resources/read reply for one resource's text."""
        scopes = self.scope_manager.scopes_for_token(self._extract_bearer(headers or {}))
        if uri.startswith("indigo://variables/") and "admin" in scopes:
            content = self._with_variable_value(content)
        if uri.startswith(self._REDACTED_RESOURCE_PREFIXES):
            if "admin" not in scopes:
                content, ok = self._redact_for_non_admin(uri, content)
                if not ok:
                    return self._json_error(msg_id, -32603, json.loads(content)["error"])
        return {
            "jsonrpc": "2.0",
            "id": msg_id,
            "result": {
                "contents": [
                    {
                        "uri": uri,
                        "mimeType": "application/json",
                        "text": whole_text(content)
                    }
                ]
            }
        }

    # ── Plugin-provided tools (v2.26.0) ─────────────────────────────────

    def _tools_behind_action(self, plugin_id: str, action_id: str) -> list:
        """The plugin-provided tools an action carries (see the manager)."""
        manager = getattr(self, "external_tools", None)
        return manager.tools_behind(plugin_id, action_id) if manager is not None else []

    def _external_writes_allowed(self) -> bool:
        """The Configure checkbox, read at every write call so a save applies
        at once. With no owning plugin (tests) writes are allowed."""
        if self.plugin is None:
            return True
        return bool(getattr(self.plugin, "external_tools_allow_writes", True))

    def refresh_external_tools(self, plugin_list=None) -> Dict[str, Any]:
        """Re-read every provider manifest and rebuild the external entries in
        the registry. The registry dict is REBOUND whole rather than mutated,
        so a tools/list iterating the old dict on the dispatch thread never
        sees a change under its feet. Returns what changed."""
        with self._external_lock:
            entries   = self.external_tools.rescan(self._builtin_tool_names, plugin_list=plugin_list)
            old_names = [n for n, t in self._tools.items() if t.get("external_provider")]
            unregister_dynamic_scopes(old_names)
            delete_gate.unregister_dynamic_destructive(old_names)
            new_tools = {n: t for n, t in self._tools.items() if not t.get("external_provider")}
            for name, entry in entries.items():
                register_dynamic_scope(name, "admin" if entry.get("admin") else
                                       "write" if entry.get("write") else "read")
                if entry.get("destructive"):
                    delete_gate.register_dynamic_destructive(name)
                new_tools[name] = entry
            self._tools = new_tools
            try:
                self._external_fingerprint = manifest_fingerprint(
                    self.SELF_PLUGIN_ID, plugin_list=plugin_list)
            except Exception:
                self._external_fingerprint = None
            self._external_checked_at = time.time()
        providers = self.external_tools.provider_ids()
        removed   = sorted(set(old_names) - set(entries))
        if entries:
            prefixes = ", ".join(sorted({m.prefix for m in self.external_tools.manifests}))
            # News after a change; at start, one more line nobody needs.
            say = self.logger.info if old_names else self.logger.debug
            say(f"\t🔌 Plugin-provided tools: {len(entries)} from "
                f"{len(providers)} provider(s) — {prefixes}")
        elif old_names:
            self.logger.info("\t🔌 Plugin-provided tools: none — the last provider has gone")
        else:
            self.logger.debug("\t🔌 Plugin-provided tools: none found")
        # A provider is only known after discovery, so the owning plugin
        # subscribes to each one's "mcp_tools_updated" broadcast from here.
        if self.plugin is not None and hasattr(self.plugin, "subscribe_to_provider_broadcasts"):
            try:
                self.plugin.subscribe_to_provider_broadcasts(providers)
            except Exception as exc:
                self.logger.warning(f"\t⚠️  Provider broadcast subscription failed: {exc}")
        return {"tools": sorted(entries), "providers": providers, "removed": removed}

    def _maybe_rescan_external_tools(self) -> None:
        """On tools/list: if a manifest appeared, vanished or changed since the
        last look, rescan. One stat() per installed bundle, at most once per
        EXTERNAL_RESCAN_MIN_INTERVAL, on the dispatch thread — no watcher
        thread, nothing to stop, and a new provider shows up on the next
        session's first listing."""
        if getattr(self, "external_tools", None) is None:
            return
        now = time.time()
        if now - self._external_checked_at < self.EXTERNAL_RESCAN_MIN_INTERVAL:
            return
        self._external_checked_at = now
        try:
            fp = manifest_fingerprint(self.SELF_PLUGIN_ID)
        except Exception:
            return
        if fp != self._external_fingerprint:
            try:
                self.refresh_external_tools()
            except Exception as exc:
                self.logger.error(f"\t❌ Plugin-provided tool rescan failed: {exc}")

    def _register_resources(self):
        """Register all available resources."""
        # Device resources
        self._resources["indigo://devices"] = {
            "name": "Devices",
            "description": "List all Indigo devices",
            "function": self._resource_list_devices
        }

        # Live event-log tail as a readable resource (server-wide, all plugins).
        self._resources["indigo://logs/recent"] = {
            "name": "Recent event log",
            "description": "The last 200 Indigo event-log lines (all plugins), newest last",
            "function": self._resource_recent_logs
        }
        
        self._resources["indigo://devices/{device_id}"] = {
            "name": "Device",
            "description": "Get a specific device",
            "function": self._resource_get_device
        }
        
        # Variable resources
        self._resources["indigo://variables"] = {
            "name": "Variables",
            "description": "List all Indigo variables",
            "function": self._resource_list_variables
        }
        
        self._resources["indigo://variables/{variable_id}"] = {
            "name": "Variable",
            "description": "Get a specific variable",
            "function": self._resource_get_variable
        }
        
        # Action resources
        self._resources["indigo://actions"] = {
            "name": "Action Groups",
            "description": "List all action groups",
            "function": self._resource_list_actions
        }
        
        self._resources["indigo://actions/{action_id}"] = {
            "name": "Action Group",
            "description": "Get a specific action group",
            "function": self._resource_get_action
        }

        # Automation resources. Triggers and schedules were reachable only
        # through tools, so a client had a stable read path for the objects it
        # could NOT mutate and none for the ones it could. These reuse the same
        # handlers as the tools — a resource that renders automations its own
        # way is a second contract to keep in step.
        self._resources["indigo://triggers"] = {
            "name": "Triggers",
            "description": "List all Indigo triggers",
            "function": self._resource_list_triggers
        }

        self._resources["indigo://triggers/{trigger_id}"] = {
            "name": "Trigger",
            "description": "Full definition of one trigger: event, conditions and action steps",
            "function": self._resource_get_trigger
        }

        self._resources["indigo://schedules"] = {
            "name": "Schedules",
            "description": "List all Indigo schedules, with each one's next run time",
            "function": self._resource_list_schedules
        }

        self._resources["indigo://schedules/{schedule_id}"] = {
            "name": "Schedule",
            "description": "Full definition of one schedule: timing, conditions and action steps",
            "function": self._resource_get_schedule
        }
    
    # Resource implementation methods. Each returns the resource's JSON text
    # or RAISES: ResourceNotFound for an object that does not exist, BadResourceId
    # for an id that is not a number. _handle_resources_read turns those into
    # error replies; until 3.12.3 they came back as a successful read whose
    # text was an error object.
    @staticmethod
    def _resource_id(raw: str, what: str) -> int:
        oid = whole_id(raw, signed=True)
        if oid is None:
            raise BadResourceId(f"the {what} id must be a number, got '{short_label(raw)}'")
        return oid

    @staticmethod
    def _list_text(rows: list, name: str) -> str:
        """A list resource: the bare list, or, when Indigo has objects it could
        not give, an object that holds the list and says how many are missing."""
        missing = getattr(rows, "unreadable", 0)
        if not missing:
            return safe_json_dumps(rows)
        return safe_json_dumps({
            "unreadable": missing,
            "note": (f"{missing} could not be read, so this list is not complete: one that is "
                     f"not here may still exist."),
            name: rows})

    def _resource_list_devices(self) -> str:
        """List all devices resource."""
        return self._list_text(self.list_handlers.list_all_devices(), "devices")

    def _resource_recent_logs(self) -> str:
        """Recent Indigo event-log lines (server-wide) as a readable resource.

        Backed by indigo.server.getEventLogList — the same proven API query_event_log
        uses — so no fragile live-broadcast subscription. TimeStamp is a LOCAL naive
        datetime (not JSON-serialisable), so it's formatted to a string here. TypeVal:
        1=Error, 3=Warning, 8=Info.
        """
        import indigo
        _LEVELS = {1: "Error", 3: "Warning", 8: "Info"}
        rows = indigo.server.getEventLogList(returnAsList=True, lineCount=200)
        lines = []
        for r in rows:
            ts = r.get("TimeStamp")
            lines.append({
                "time":    ts.strftime("%Y-%m-%d %H:%M:%S") if hasattr(ts, "strftime") else str(ts),
                "source":  r.get("TypeStr", ""),
                "level":   _LEVELS.get(r.get("TypeVal"), str(r.get("TypeVal", ""))),
                "message": r.get("Message", ""),
            })
        return safe_json_dumps({"count": len(lines), "lines": lines})

    def _resource_get_device(self, device_id: str) -> str:
        """Get specific device resource."""
        device = self.data_provider.get_device(self._resource_id(device_id, "device"))
        if device is None:
            raise ResourceNotFound(f"Device {short_label(device_id)} not found")
        return safe_json_dumps(device)

    def _resource_list_variables(self) -> str:
        """List all variables resource."""
        return self._list_text(self.list_handlers.list_all_variables(), "variables")

    def _resource_get_variable(self, variable_id: str) -> str:
        """Get specific variable resource."""
        variable = self.data_provider.get_variable(self._resource_id(variable_id, "variable"))
        if variable is None:
            raise ResourceNotFound(f"Variable {short_label(variable_id)} not found")
        return safe_json_dumps(variable)

    def _resource_list_actions(self) -> str:
        """List all action groups resource."""
        return self._list_text(self.list_handlers.list_all_action_groups(), "actions")

    def _resource_get_action(self, action_id: str) -> str:
        """Get specific action group resource."""
        action = self.data_provider.get_action_group(self._resource_id(action_id, "action group"))
        if action is None:
            raise ResourceNotFound(f"Action group {short_label(action_id)} not found")
        return safe_json_dumps(action)

    @staticmethod
    def _whole(reply: Any) -> str:
        """A handler's reply as a resource. A read that failed raises, so that
        it takes the -32603 path, which keeps the fault's text out of the
        reply."""
        if not succeeded(reply):
            raise RuntimeError(str(reply.get("error")))
        return safe_json_dumps(reply)

    def _resource_list_triggers(self) -> str:
        """List triggers — same source as the list_triggers tool."""
        return self._whole(self.schedule_control_handler.list_triggers())

    def _resource_get_trigger(self, trigger_id: str) -> str:
        """One trigger, through the same renderer as get_automation.

        Scripts are included, as they are for the tool's default. A resource is
        a read, and a caller that fetched a trigger to find out what it does is
        not helped by a body with the body left out.
        """
        return self._automation_resource("trigger", trigger_id)

    def _resource_list_schedules(self) -> str:
        """List schedules — same source as the list_schedules tool."""
        return self._whole(self.schedule_control_handler.list_schedules())

    def _resource_get_schedule(self, schedule_id: str) -> str:
        """One schedule, through the same renderer as get_automation."""
        return self._automation_resource("schedule", schedule_id)

    def _automation_resource(self, kind: str, raw_id: str) -> str:
        details = self.automation_detail_handler.get_details(
            kind, self._resource_id(raw_id, kind), include_scripts=True)
        if not succeeded(details):
            # "Not found" only for an object that really is missing. A database
            # that could not be read, or any other fault, takes the -32603 path,
            # which keeps its text out of the reply.
            if details.get("not_found"):
                raise ResourceNotFound(str(details["error"]))
            raise RuntimeError(str(details.get("error") or "it could not be read"))
        return safe_json_dumps(details)

    # Helper methods
    def _json_response(self, obj: Any, status: int = 200) -> Dict[str, Any]:
        """Create JSON response for IWS."""
        return {
            "status": status,
            "headers": {"Content-Type": "application/json; charset=utf-8"},
            "content": wire_json(obj)
        }
    
    def _http_error(self, http_status: int, msg_id: Any, code: int,
                    message: str, data: Any = None) -> Dict[str, Any]:
        """A JSON-RPC error that handle_request sends with this HTTP status."""
        error = self._json_error(msg_id, code, message, data)
        error["_http_status"] = http_status
        return error

    def _json_error(
        self, 
        msg_id: Any, 
        code: int, 
        message: str, 
        data: Any = None
    ) -> Dict[str, Any]:
        """Create JSON-RPC error response. The id is ALWAYS present — null when
        the request's id could not be read, as JSON-RPC 2.0 requires. A reply
        with no id at all matches no request, so the client waits for ever."""
        error = {
            "jsonrpc": "2.0",
            "id": msg_id,
            "error": {
                "code": code,
                "message": message
            }
        }
        
        if data is not None:
            error["error"]["data"] = data
        
        return error