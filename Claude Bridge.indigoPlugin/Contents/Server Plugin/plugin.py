#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    plugin.py
# Description: Claude Bridge - exposes Indigo to Claude over the Model Context Protocol (MCP)
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     3.16.0

try:
    import indigo
except ImportError:
    pass

import html as _html
import ipaddress
import json
import logging
import os
import socket
import time

# Master credentials file: IndigoSecrets.py at
# /Library/Application Support/Perceptive Automation/IndigoSecrets.py
# (renamed from secrets.py on 10-May-2026 — the old name shadowed Python's
# stdlib `secrets` module which mcp_handler uses for token_urlsafe().)
#
# We still use the importlib pattern (rather than putting the parent dir on
# sys.path) for two reasons: (1) belt-and-braces against any future stdlib
# collision, (2) lets us load plugin_utils.py from the same directory under a
# unique module name without registering "plugin_utils" globally.
import os as _os
import importlib.util as _ilu
from typing import Optional

# Files that exist but would not load: name -> exception type. Reported once
# the plugin's logger exists (startup), by type only, never the file's text.
_LOAD_FAILURES = {}


def _load_module_by_path(name: str, path: str):
    """Load a Python file as a module by an arbitrary name, without polluting sys.path."""
    if not _os.path.exists(path):
        return None
    try:
        spec = _ilu.spec_from_file_location(name, path)
        if spec is None or spec.loader is None:
            return None
        mod = _ilu.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod
    except Exception as exc:
        _LOAD_FAILURES[path] = type(exc).__name__
        return None

# Banner and log timestamp helper: the bundle's own copy only, so the plugin
# behaves the same on every Mac whatever shared file sits beside Indigo.
_pu = _load_module_by_path("clives_plugin_utils", _os.path.join(_os.getcwd(), "plugin_utils.py"))
log_startup_banner      = getattr(_pu, "log_startup_banner",      None) if _pu else None
install_timestamp_filter = getattr(_pu, "install_timestamp_filter", None) if _pu else None

# Master IndigoSecrets.py.  Any KEY not present falls back to default ("").
# Resolution order at runtime is: IndigoSecrets.py first, PluginConfig fallback.
_secrets_mod = _load_module_by_path(
    "indigo_user_secrets",
    "/Library/Application Support/Perceptive Automation/IndigoSecrets.py",
)
def _get_secret(name: str, default=""):
    return getattr(_secrets_mod, name, default) if _secrets_mod else default

CLAUDEBRIDGE_BEARER_TOKEN = _get_secret("CLAUDEBRIDGE_BEARER_TOKEN")
WEBHOOK_ALLOWLIST         = _get_secret("WEBHOOK_ALLOWLIST", [])

# Import our modules
from mcp_server import client_setup, orphan_prefs, runtime_config
from mcp_server.common import web_address
from mcp_server.adapters.indigo_data_provider import IndigoDataProvider
from mcp_server.common.device_roles import reversed_contacts_problem
from mcp_server.common.entity_index import index_fields_changed
from mcp_server.common.json_encoder import finite_only
from mcp_server.common.names import whole_id
from mcp_server.common.text_safety import install_log_text_filter, server_log, short_label
from mcp_server.mcp_handler import MCPHandler
from mcp_server.security import confirm_gate
from mcp_server.security.egress_guard import Allowlist
from mcp_server.security.secret_redactor import SecretRedactor
from mcp_server.webhooks import SubscriptionStore, SubscriptionManager, WebhookDispatcher
from mcp_server.webhooks.allowlist_loader import load_allowlist
from mcp_server.tools.webhooks import WebhookHandler
# The bundled copy, imported directly as well, for as_bool.
from plugin_utils import as_bool

# The shared address range (RFC 6598) that private networks such as Tailscale use.
_PRIVATE_NETWORK_RANGE = ipaddress.ip_network("100.64.0.0/10")


################################################################################

def _entries(value) -> list:
    """The entries of an allow-list field, by comma or by line."""
    return [e.strip() for e in str(value or "").replace("\n", ",").split(",") if e.strip()]


def _takes_trigger_data() -> bool:
    """Whether this Indigo's trigger.execute takes trigger_data (API 3.7, that is
    Indigo 2025.1, and later). The parts are compared as numbers: 3.10 is later
    than 3.7. A version that cannot be read is taken to be a new one."""
    try:
        parts = str(indigo.server.apiVersion).split(".")
        return (int(parts[0]), int(parts[1]) if len(parts) > 1 else 0) >= (3, 7)
    except Exception:
        return True


def confirm_ids_text(value) -> str:
    """The confirm list as "id, id, ...", whatever form the pref is in.

    3.12.0 stored it as typed text; from 3.12.1 the dialog is a device list,
    which saves a list of id strings. Both read the same here, so the gate
    (security/confirm_gate.listed_device_ids) always gets text.
    """
    if value is None:
        return ""
    if isinstance(value, str):
        return value
    try:
        return ", ".join(str(v).strip() for v in value if str(v).strip())
    except TypeError:
        return str(value)

class _WarningCounter(logging.Handler):
    """Counts the WARNING-or-worse records logged while it is attached."""

    def __init__(self):
        super().__init__(level=logging.WARNING)
        self.count = 0

    def emit(self, record) -> None:
        self.count += 1


class Plugin(indigo.PluginBase):
    ########################################
    def __init__(
        self,
        plugin_id: str,
        plugin_display_name: str,
        plugin_version: str,
        plugin_prefs: indigo.Dict,
        **kwargs: dict,
    ) -> None:
        """
        Initialize the MCP Server plugin.

        :param plugin_id: the ID string of the plugin from Info.plist
        :param plugin_display_name: the name string of the plugin from Info.plist
        :param plugin_version: the version string from Info.plist
        :param plugin_prefs: an indigo.Dict containing the prefs for the plugin
        :param kwargs: passthrough for any other keyword args
        """
        super().__init__(
            plugin_id, plugin_display_name, plugin_version, plugin_prefs, **kwargs
        )

        self.timestamp_enabled = as_bool(plugin_prefs.get("timestampEnabled"), True)
        if install_timestamp_filter:
            self._ts_filter = install_timestamp_filter(self, enabled=self.timestamp_enabled)
        else:
            self._ts_filter = None
        # After the timestamp filter, which rewrites the message: every line
        # the plugin logs stays one event log entry, whoever wrote the text.
        install_log_text_filter(self.logger, (getattr(self, "indigo_log_handler", None),
                                              getattr(self, "plugin_file_handler", None)))

        # Startup banner moved to showPluginInfo on demand (revised 25-May-2026
        # following Indigo's plugin-logging guidance).

        # Indigo trigger registry — populated by triggerStartProcessing/Stop.
        # Maps trigger.id -> trigger object so _fire_claude_event can find
        # triggers whose pluginTypeId matches the event being fired.
        self.event_triggers = {}

        # Default False and read the SAME way at every site — a pref that is
        # only refreshed on restart would let a Configure save appear to take
        # effect while the gate still held the old value.
        self.allow_destructive_delete = as_bool(
            plugin_prefs.get("allow_destructive_delete"), False)
        # The confirm step (3.12.0): on by default, plus the owner's device list.
        self.confirm_step_enabled = as_bool(plugin_prefs.get("confirm_step_enabled"), True)
        self.confirm_by_person    = as_bool(plugin_prefs.get("confirm_by_person"), False)
        self.confirm_devices = confirm_ids_text(plugin_prefs.get("confirm_devices"))
        # Door and window sensors that read "on" when shut.
        self.contacts_on_when_shut = str(plugin_prefs.get("contacts_on_when_shut") or "")
        self.notification_sound = str(plugin_prefs.get("notification_sound") or "").strip()
        # Plugin-provided tools (v2.26.0): may the tools another plugin marks as
        # writes make changes? Read through the handler's supplier at every
        # call, so a Configure save applies at once. Default on, as the
        # provider contract documents.
        self.external_tools_allow_writes = as_bool(
            plugin_prefs.get("external_tools_allow_writes"), True)
        self._provider_broadcasts_subscribed = set()

        # Phase 2: rate limit / cache (with safe parsing)
        try:
            self.rate_limit_per_minute = max(1, int(plugin_prefs.get("rate_limit_per_minute", 120)))
        except (TypeError, ValueError):
            self.rate_limit_per_minute = 120
        try:
            self.rate_limit_per_day = max(1, int(plugin_prefs.get("rate_limit_per_day", 5000)))
        except (TypeError, ValueError):
            self.rate_limit_per_day = 5000
        try:
            self.cache_ttl_seconds = max(0, min(300, int(plugin_prefs.get("cache_ttl_seconds", 60))))
        except (TypeError, ValueError):
            self.cache_ttl_seconds = 60

        # Component instances
        self.data_provider = None
        self.mcp_handler = None

        # Outbound webhook subsystem (built in startup(); ships dark)
        self.webhooks_enabled = False
        self.webhook_store = None
        self.webhook_manager = None
        self.webhook_dispatcher = None
        self.webhook_handler = None
        self._webhook_allowlist_path = None
        self._webhook_static_hosts = []
        self._webhook_static_http_hosts = []

        # Device management
        self.mcp_server_device = None

        # Plugin start time (used by /health endpoint)
        self._start_time = time.time()
        # When lastActivity was last written (monotonic). Written at most once a
        # minute: every write is an Indigo state change and a SQL Logger row.
        self._last_activity_write = 0.0

        # Set up logging properly — guard the coercion (a blank/non-numeric
        # stored value must not crash plugin start).
        try:
            self.log_level = int(plugin_prefs.get("log_level", logging.INFO))
        except (TypeError, ValueError):
            self.log_level = logging.INFO
            self.logger.warning("\tlog_level pref not numeric — defaulting to INFO")
        self.indigo_log_handler.setLevel(self.log_level)
        self.plugin_file_handler.setLevel(self.log_level)
        logging.getLogger("Plugin").setLevel(self.log_level)

    def _purge_orphan_prefs(self) -> None:
        """Drop stored settings whose Configure field no longer exists — the
        old Anthropic key and InfluxDB login among them. The allowed set comes
        from PluginConfig.xml; only the count is logged, never a value."""
        try:
            removed = orphan_prefs.purge_orphan_prefs(
                self.pluginPrefs, os.path.join(os.getcwd(), "PluginConfig.xml"))
        except Exception as exc:
            self.logger.warning(f"\tCould not tidy old settings: {exc}")
            return
        if removed:
            # Names only, never values (finding 81).
            self.logger.info(f"Removed {len(removed)} stored setting(s) left over from "
                             f"Configure fields that no longer exist: {', '.join(removed)}")

    def _remembered(self) -> dict:
        """What the plugin has to remember about this house. Kept here as
        well as in pluginPrefs, because saving a Configure dialog that was
        already open puts back the settings as they were when it opened."""
        if not hasattr(self, "_facts"):
            self._facts = {key: as_bool(self.pluginPrefs.get(key), False) for key in
                           (orphan_prefs.MCP_JSON_ENTRY_ADDED, orphan_prefs.MCP_JSON_GONE_TOLD,
                            orphan_prefs.SCOPES_FILE_SEEN)}
        return self._facts

    def _remember(self, facts: dict) -> None:
        """Keep some of those facts, on disk at once."""
        self._remembered().update({key: bool(value) for key, value in facts.items()})
        self._store_remembered()

    def _store_remembered(self) -> None:
        try:
            changed = [k for k, v in self._remembered().items()
                       if as_bool(self.pluginPrefs.get(k), False) != v]
            for key in changed:
                self.pluginPrefs[key] = self._remembered()[key]
            if changed:
                self.savePluginPrefs()
        except Exception as exc:
            self.logger.warning(f"\tCould not save a setting: {exc}")

    def _get_mcp_client_urls(self) -> list:
        """
        Every address an MCP client can reach the plugin at, the one for this
        Mac first, each with a line saying when to use it.

        :return: List of dicts [{"label": "...", "url": "...", "when": "..."}, ...]
        """
        # The scheme and port Indigo's web server really uses on this Mac, from
        # the same source the proxy is pointed with. Never the Reflector's.
        scheme, _host, port = client_setup.web_server_target(self._web_server_url())
        path = client_setup.MCP_PATH
        name = web_address.network_name()
        by_name = {"label": "Network (hostname)", "url": f"{scheme}://{name}:{port}{path}",
                   "when": "for another machine on your home network"}
        if scheme == "https" and name:
            # Over https a program checks the name against the certificate,
            # and Indigo's is most likely made for the Mac, not for "localhost".
            urls = [{**by_name, "when": "for a program on this Mac, or on another machine on "
                                        "your home network"}]
        else:
            urls = [{"label": "Local", "url": f"{scheme}://localhost:{port}{path}",
                     "when": "for a program on this Mac"}]
            if name:
                urls.append(by_name)
        for ip in self._own_addresses():
            when = "for another machine on your home network, if the name above does not work"
            label = "Network (IP)"
            if ipaddress.ip_address(ip) in _PRIVATE_NETWORK_RANGE:
                label = "Private network (IP)"
                when = "for a machine on the same private network (such as Tailscale), at home or away"
            urls.append({"label": label, "url": f"{scheme}://{ip}:{port}{path}", "when": when})

        # The Reflector, if one is set up
        reflector_url = self._reflector_url()
        if reflector_url:
            urls.append({"label": "Remote (Reflector)", "url": f"{reflector_url.rstrip('/')}{path}",
                         "when": "for anywhere away from home; it needs an API key from your "
                                 "Indigo account, not a local secret"})
        return urls

    def _own_addresses(self) -> list:
        """This Mac's IPv4 addresses that another machine could use."""
        found = []
        try:
            for info in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
                ip = info[4][0]
                address = ipaddress.ip_address(ip)
                if not (address.is_loopback or address.is_link_local) and ip not in found:
                    found.append(ip)
        except Exception as e:
            self.logger.debug(f"Could not detect network IPs: {e}")
        return found

    def _reflector_url(self) -> str:
        """The Reflector's address, or "" when there is none or Indigo cannot say."""
        try:
            return indigo.server.getReflectorURL() or ""
        except Exception as e:
            self.logger.debug(f"Could not detect Indigo Reflector URL: {e}")
            return ""

    ########################################
    def _migrate_confirm_devices(self) -> None:
        """3.12.0 saved the confirm list as typed text; the dialog is now a
        device list, which shows nothing selected for a text value and would
        empty the list on the next save. Turn the text into a list once."""
        raw = self.pluginPrefs.get("confirm_devices")
        if not isinstance(raw, str):
            return
        ids = [w for w in raw.replace(";", ",").replace("\n", ",").replace(",", " ").split()
               if w.isdigit()]
        as_list = indigo.List()
        for did in ids:
            as_list.append(did)
        self.pluginPrefs["confirm_devices"] = as_list
        self.confirm_devices = confirm_ids_text(as_list)

    def startup(self) -> None:
        """
        Called after __init__ when the plugin is starting up.
        """
        for path, kind in _LOAD_FAILURES.items():
            # By type only: the file's text may hold a credential.
            self.logger.warning(f"{os.path.basename(path)} exists but could not be loaded "
                                f"({kind}), so none of its values are used. Fix the file "
                                f"and restart the plugin.")
        self._purge_orphan_prefs()
        self._migrate_confirm_devices()

        # Publish runtime config to the in-process store so downstream MCP
        # modules can read it without anything going through os.environ (see
        # mcp_server/runtime_config.py).
        runtime_config.configure(
            allow_destructive_delete = self.allow_destructive_delete,
            confirm_step_enabled     = getattr(self, "confirm_step_enabled", True),
            confirm_by_person        = getattr(self, "confirm_by_person", False),
            confirm_devices          = getattr(self, "confirm_devices", ""),
            contacts_on_when_shut    = getattr(self, "contacts_on_when_shut", ""),
            notification_sound       = getattr(self, "notification_sound", ""),
        )

        # Initialize data provider
        try:
            self.data_provider = IndigoDataProvider(logger=self.logger)
        except Exception as e:
            self.logger.error(f"\t❌ Data provider initialization failed: {e}")
            return

        # Initialize MCP handler (includes the entity index)
        try:
            scopes_file = self._scopes_path()
            self.mcp_handler = MCPHandler(
                data_provider=self.data_provider,
                logger=self.logger,
                plugin=self,
                rate_limit_per_minute=self.rate_limit_per_minute,
                rate_limit_per_day=self.rate_limit_per_day,
                cache_ttl_seconds=self.cache_ttl_seconds,
                scopes_file=scopes_file,
                change_log_dir=os.path.join(self._webhook_prefs_dir(), "change-log"),
                scopes_seen_before=self._remembered()[orphan_prefs.SCOPES_FILE_SEEN],
                note_scopes_seen=lambda seen: self._remember({orphan_prefs.SCOPES_FILE_SEEN: seen}),
            )

            self.mcp_handler.find_own_names()

            # The connection URLs are in the Plugins menu (Print MCP Client
            # Connection Information); at start they go to the debug log only,
            # so a healthy start stays short.
            for url_info in self._get_mcp_client_urls():
                self.logger.debug(f"MCP URL, {url_info['label']}: {url_info['url']}")

            # Auto-create device if none exists — removes the manual "New Device" step
            try:
                existing = [d for d in indigo.devices.iter("self") if d.deviceTypeId == "mcpServer"]
                if not existing:
                    name = self._free_device_name("Claude Bridge")
                    indigo.device.create(
                        protocol=indigo.kProtocol.Plugin,
                        name=name,
                        deviceTypeId="mcpServer",
                        pluginId=self.pluginId,
                        props={"serverName": "Claude Bridge"}
                    )
                    taken = ("" if name == "Claude Bridge" else
                             " (another device is already called 'Claude Bridge')")
                    self.logger.info(f"\t✅ Claude Bridge device created: '{name}'{taken}")
            except Exception as _dev_e:
                self.logger.warning(f"\t⚠️  Could not auto-create device: {_dev_e}")

            # Build the outbound webhook subsystem (ships dark — gated on the
            # 'Enable Event Webhooks' pref) before subscriptions go live.
            self._init_webhooks()

            # Subscribe to device, variable and action group changes: they feed
            # the webhooks, keep the tool cache honest (see _note_cache_change)
            # and tell the search index when it is out of date (see
            # _mark_index_dirty). Action groups change rarely, so that
            # subscription costs next to nothing.
            try:
                indigo.devices.subscribeToChanges()
                indigo.variables.subscribeToChanges()
                indigo.actionGroups.subscribeToChanges()
                self.logger.debug("Subscribed to device, variable and action group change events")
            except Exception as _sub_e:
                self.logger.warning(f"\t⚠️  Could not subscribe to changes: {_sub_e}")
            self._warn_missing_confirm_devices()

            # After subscribing, so a deletion in between is not missed.
            if getattr(self, "webhook_manager", None) is not None:
                self.webhook_manager.switch_off_orphans()

        except Exception as e:
            self.logger.error(f"\t❌ MCP handler initialization failed: {e}")
            self.logger.error("\t❌ MCP server unavailable - plugin restart required")
            # Stop whatever did start, or its threads (the entity index, the
            # webhook worker) run on for the life of the process with nothing
            # able to reach them.
            self._stop_started_components()
            self._set_server_status("Unavailable")
            return

        # Claude Code integration LAST and on its own: it edits files outside
        # Indigo (Scripts/, ~/.mcp.json, ~/.claude/settings.json), and a
        # permissions error there used to abort startup half-way — no webhooks,
        # no change subscriptions, and the handler thrown away.
        self._configure_claude_code()

        # One line once everything is up, rather than "ready" before anything was.
        tools = len(getattr(self.mcp_handler, "_tools", None) or {})
        self.logger.info(f"Claude Bridge v{self.pluginVersion} is serving {tools} tools at "
                         f"{self._get_mcp_client_urls()[0]['url']}")

    @staticmethod
    def _free_device_name(wanted: str) -> str:
        """`wanted`, or the first of "wanted 2", "wanted 3" that no device has."""
        taken = {d.name for d in indigo.devices}
        name, n = wanted, 1
        while name in taken:
            n += 1
            name = f"{wanted} {n}"
        return name

    def _warn_missing_confirm_devices(self) -> None:
        """Say so when a device on the confirm list is no longer in Indigo: one
        put in its place has a new id, and is not on the list."""
        try:
            gone = sorted(i for i in confirm_gate.listed_device_ids() if i not in indigo.devices)
        except Exception as exc:
            self.logger.debug(f"Could not check the confirm list: {exc}")
            return
        if gone:
            one = len(gone) == 1
            self.logger.warning(
                f"{'A device' if one else f'{len(gone)} devices'} on the list of devices to "
                f"confirm {'is' if one else 'are'} no longer in Indigo "
                f"({', '.join(str(i) for i in gone)}). If you have put another in its place, "
                f"choose it under Configure > Also confirm these devices, or commands to it are "
                f"not held.")

    def _configure_claude_code(self, prefs=None) -> None:
        """Deploy the proxy and register it with Claude Code, if the user has
        not turned that off. A failure is a WARNING: the MCP server itself is
        up and every other client still works. `prefs` is the dialog's values
        when called from closedPrefsConfigUi, else the stored prefs."""
        prefs = self.pluginPrefs if prefs is None else prefs
        # What this call applies, so closedPrefsConfigUi can tell a change
        # without relying on whether Indigo has already saved the dialog into
        # pluginPrefs when it calls that method (undocumented).
        before = getattr(self, "_applied_claude_code", None)
        self._applied_claude_code = self._claude_code_setting(prefs)
        # Ticked again after being off: the owner is asking for the entries.
        start_afresh = (before is not None and not before[0] and self._applied_claude_code[0])
        # as_bool, not raw truthiness: a saved dialog stores this as the string
        # "false", which is truthy — so a user who unticked it would still get
        # their ~/.mcp.json / settings.json rewritten on every startup.
        if not as_bool(prefs.get("auto_configure_claude_code"), True):
            self.logger.debug("Claude Code auto-configure is off: ~/.mcp.json and "
                              "~/.claude/settings.json are left alone")
            try:
                client_setup.warn_of_example_keys(indigo.server.getInstallFolderPath(),
                                                  self.logger)
            except Exception as exc:
                self.logger.debug(f"Could not look for example keys: {exc}")
            return
        try:
            client_setup.setup_claude_code_integration(
                self.logger,
                bundle_dir     = os.getcwd(),
                install_folder = indigo.server.getInstallFolderPath(),
                home           = os.path.expanduser("~"),
                fallback_token = CLAUDEBRIDGE_BEARER_TOKEN,
                web_server_url = self._web_server_url(),
                reflector_url  = self._reflector_url(),
                transport      = client_setup.normalise_transport(
                    prefs.get("claude_code_transport")),
                plugin_version = self.pluginVersion,
                mcp_json_once  = client_setup.Once(
                    self._remembered()[orphan_prefs.MCP_JSON_ENTRY_ADDED],
                    lambda done, told: self._remember({
                        orphan_prefs.MCP_JSON_ENTRY_ADDED: done,
                        orphan_prefs.MCP_JSON_GONE_TOLD: told}),
                    told=self._remembered()[orphan_prefs.MCP_JSON_GONE_TOLD]),
                start_afresh   = start_afresh,
            )
        except Exception as exc:
            self.logger.warning(f"\t⚠️  Claude Code auto-configure failed ({type(exc).__name__}: "
                                f"{exc}). The MCP server is running; set Claude Code up by hand "
                                f"or fix the permissions and restart the plugin.")

    def writes_go_between(self) -> bool:
        """Whether the plugin puts the go-between script on this Mac itself."""
        applied = getattr(self, "_applied_claude_code", None)
        return (applied or self._claude_code_setting(self.pluginPrefs))[0]

    @staticmethod
    def _claude_code_setting(prefs) -> tuple:
        """(auto-configure on, transport), the two settings that decide what
        is written for Claude Code."""
        return (as_bool(prefs.get("auto_configure_claude_code"), True),
                client_setup.normalise_transport(prefs.get("claude_code_transport")))

    @staticmethod
    def _web_server_url() -> str:
        """The address of Indigo's web server on this Mac (see web_address)."""
        return web_address.local_web_server_url()

    def _stop_started_components(self) -> None:
        """Undo a half-finished startup: stop the webhook worker and the
        handler (its entity-index threads) if they were built."""
        for label, stop in (("webhook dwell timers", lambda: self.webhook_manager and self.webhook_manager.shutdown()),
                            ("webhook dispatcher", lambda: self.webhook_dispatcher and self.webhook_dispatcher.stop()),
                            ("MCP handler", lambda: self.mcp_handler and self.mcp_handler.stop())):
            try:
                stop()
            except Exception as exc:
                self.logger.warning(f"\t⚠️  Could not stop the {label}: {exc}")
        self.mcp_handler = None

    # ────────────────────────────────────────────────────────────────────────
    # Outbound webhook subsystem (event subscriptions). Ships dark — gated on the
    # 'Enable Event Webhooks' pref AND a default-deny egress allow-list.
    # ────────────────────────────────────────────────────────────────────────
    def _webhook_prefs_dir(self) -> str:
        return os.path.join(
            indigo.server.getInstallFolderPath(),
            "Preferences/Plugins/com.clives.indigoplugin.claudebridge",
        )

    def _read_webhook_config(self) -> None:
        """(Re)read the enabled flag + static allow-list from prefs and
        IndigoSecrets.WEBHOOK_ALLOWLIST. After a config-dialog save Indigo returns
        these as STRINGS, so coerce defensively (the standing pref-type gotcha)."""
        # as_bool, not bool(): after a config-dialog save Indigo re-serialises the
        # checkbox as the string "false", and bool("false") is True — which would
        # silently turn this dark-by-default egress feature ON.
        self.webhooks_enabled = as_bool(self.pluginPrefs.get("webhooks_enabled"), False)
        static = (list(WEBHOOK_ALLOWLIST) if isinstance(WEBHOOK_ALLOWLIST, (list, tuple))
                  else _entries(WEBHOOK_ALLOWLIST))
        self._webhook_static_hosts = static + _entries(self.pluginPrefs.get("webhook_allowlist"))
        self._webhook_static_http_hosts = _entries(self.pluginPrefs.get("webhook_http_allowlist"))
        self._webhook_allowlist_path = os.path.join(self._webhook_prefs_dir(), "webhook_allowlist.json")

    def _webhook_allowlist_provider(self):
        """Build a fresh Allowlist on every call (re-reads the live JSON file so a
        target can be added without a plugin restart)."""
        return load_allowlist(self._webhook_static_hosts,
                              self._webhook_static_http_hosts,
                              self._webhook_allowlist_path)

    def _init_webhooks(self) -> None:
        try:
            self._read_webhook_config()
            store_path = os.path.join(self._webhook_prefs_dir(), "webhooks.json")
            self.webhook_store = SubscriptionStore(store_path, logger=self.logger)
            # Construct manager first (no dispatch callback yet), then the
            # dispatcher (which needs the manager for on_expired/persist), then
            # wire the dwell dispatch callback back — avoids a construction cycle.
            self.webhook_manager = SubscriptionManager(
                logger=self.logger, store=self.webhook_store,
                entity_reader=self._webhook_entity, entity_gone=self._webhook_entity_gone,
                every_device=self._webhook_every_device)
            self.webhook_dispatcher = WebhookDispatcher(
                allowlist_provider=self._webhook_allowlist_provider,
                logger=self.logger,
                on_expired=lambda s: self.webhook_manager.delete(s.subscription_id),
                persist=self.webhook_manager.save,
                on_quarantined=self.webhook_manager.note_quarantined,
                redact=self._webhook_redact,
            )
            self.webhook_manager.set_dispatch_callback(self.webhook_dispatcher.dispatch)
            self.webhook_handler = WebhookHandler(
                self.webhook_manager,
                self._webhook_allowlist_provider,
                enabled_provider=lambda: self.webhooks_enabled,
                logger=self.logger,
                entity_reader=self._webhook_entity,
                every_device=self._webhook_every_device,
            )
            loaded = self.webhook_manager.load_from_store()
            usable = self._report_allowlist()
            if self.webhooks_enabled:
                self.webhook_dispatcher.start()
                self.logger.debug(
                    f"\t✅ Event Webhooks ENABLED ({loaded} subscription(s), "
                    f"{usable} usable allow-list entr{'y' if usable == 1 else 'ies'})")
            else:
                self.logger.debug("Event Webhooks disabled (enable in plugin config to use)")
        except Exception as e:
            self.logger.error(f"\t❌ Webhook subsystem init failed: {e}")
            self.webhook_handler = None

    @staticmethod
    def _webhook_entity(entity_type: str, entity_id) -> Optional[dict]:
        """The device or variable as a dict now, or None if there is none."""
        collection = indigo.devices if entity_type == "device" else indigo.variables
        entity_id = whole_id(entity_id)
        if entity_id is None or entity_id not in collection:
            return None
        return dict(collection[entity_id])

    @staticmethod
    def _webhook_entity_gone(entity_type: str, entity_id) -> bool:
        """True only when Indigo answers and does not have it. A collection
        that is empty may be one that is not ready, so that is not an answer."""
        collection = indigo.devices if entity_type == "device" else indigo.variables
        return len(collection) > 0 and entity_id not in collection

    def _webhook_every_device(self):
        """Every device a webhook could be sent about, as a dict, and None for
        one that could not be read."""
        for dev in indigo.devices:
            try:
                device = None if dev.pluginId == self.pluginId else dict(dev)
            except Exception:
                yield None
                continue
            if device is not None:
                yield device

    def _report_allowlist(self) -> int:
        """Name in the log each allow-list entry that cannot be used, and say
        how many can. The settings dialog refuses a bad one, but never sees
        those in IndigoSecrets.py and webhook_allowlist.json."""
        allowlist = self._webhook_allowlist_provider()
        if self.webhooks_enabled:
            for why in allowlist.rejected:
                self.logger.warning(f"Event Webhooks: an allow-list entry is not used: {why}")
        return allowlist.usable()

    def _webhook_redact(self, payload):
        """A webhook body with every known secret value blanked, as a tool
        reply would be. Raises when the values cannot be read, so the
        dispatcher holds the event back rather than send it unchecked."""
        if self.mcp_handler is None:
            raise RuntimeError("secret values not available")
        values = self.mcp_handler._get_secret_redactor().load()
        return SecretRedactor.redact_obj(payload, values)

    def _reconfigure_webhooks(self) -> None:
        """On a config save: re-read enabled + allow-list, start/stop the worker."""
        if self.webhook_dispatcher is None:
            self._init_webhooks()
            return
        was_enabled = self.webhooks_enabled
        self._read_webhook_config()
        if self.webhooks_enabled and not was_enabled:
            self.webhook_dispatcher.start()
            self._report_allowlist()
            self.logger.info("\t✅ Event Webhooks enabled")
        elif was_enabled and not self.webhooks_enabled:
            # Cancel pending dwell timers too, or a disable->re-enable within the
            # dwell window could fire a stale event whose condition no longer holds.
            self.webhook_manager.shutdown()
            # wait=False: this runs on Indigo's dispatch thread (a Configure
            # save), which a join of up to 17 s would freeze. The worker is
            # signalled now and joined on a helper thread.
            self.webhook_dispatcher.stop(wait=False)
            self.logger.info("\tEvent Webhooks disabled")

    def _webhook_on_device_change(self, origDev, newDev) -> None:
        if not (self.webhooks_enabled and self.webhook_manager and self.webhook_dispatcher):
            return
        try:
            # dict(indigo.Device) copies every state and prop, and this runs on
            # every sensor event on the estate. Only pay for it when some
            # subscription watches this device (or all devices).
            if not self.webhook_manager.watches("device", newDev.id):
                return
            for sub, event in self.webhook_manager.evaluate_device_change(dict(origDev), dict(newDev)):
                self.webhook_dispatcher.dispatch(sub, event)
        except Exception:
            self.logger.exception("webhook device-change eval failed (contained)")

    def _webhook_on_variable_change(self, origVar, newVar) -> None:
        if not (self.webhooks_enabled and self.webhook_manager and self.webhook_dispatcher):
            return
        try:
            if not self.webhook_manager.watches("variable", newVar.id):
                return
            for sub, event in self.webhook_manager.evaluate_variable_change(dict(origVar), dict(newVar)):
                self.webhook_dispatcher.dispatch(sub, event)
        except Exception:
            self.logger.exception("webhook variable-change eval failed (contained)")

    def _webhook_entity_deleted(self, kind: str, entity) -> None:
        """Switch off the webhooks that watched a deleted device or variable
        and cancel its pending dwell timers."""
        manager = getattr(self, "webhook_manager", None)
        if manager is None:
            return
        try:
            manager.entity_deleted(kind, entity.id)
        except Exception:
            self.logger.exception("webhook clean-up after a delete failed (contained)")

    def list_webhooks_menu(self) -> None:
        """Plugins menu: print the current webhook subscriptions (no secrets)."""
        if not self.webhook_manager:
            server_log("Webhook subsystem not initialised")
            return
        subs = self.webhook_manager.list_all()
        server_log(f"Event Webhook subscriptions: {len(subs)} (feature enabled={self.webhooks_enabled})")
        for s in subs:
            d = self.webhook_manager.describe(s)
            tail = "" if d["entity_id"] is None else f":{d['entity_id']}"
            server_log(
                f"  {d['subscription_id']}  {d['entity_type']}{tail} -> {d['webhook_url']}  "
                f"{d['stats']['fires']} message(s) so far")
            server_log(f"      {d['state']}")
            if d.get("conditions_problem"):
                server_log(f"      {d['conditions_problem']}")

    def reenable_webhooks_menu(self) -> None:
        """Plugins menu: switch back on every subscription the failure count
        quarantined, and send what is held for it at once. One switched off for
        another reason (a corrupt stored entity id) stays off."""
        if not self.webhook_manager:
            server_log("Webhook subsystem not initialised")
            return
        lifted = self.webhook_manager.reenable_quarantined()
        if lifted:
            server_log(f"Re-enabled {len(lifted)} quarantined webhook subscription(s): "
                       f"{', '.join(lifted)}")
        else:
            server_log("No webhook subscription is quarantined")

    def clear_webhooks_menu(self, valuesDict=None, typeId=None) -> bool:
        """The Delete button of Clear All Event Webhook Subscriptions: delete
        them all, naming each in the log, since nothing can bring one back.
        True closes the dialog."""
        if not self.webhook_manager:
            server_log("Webhook subsystem not initialised")
            return True
        gone, unsaved = 0, False
        for sub in self.webhook_manager.list_all():
            found, saved = self.webhook_manager.remove(sub.subscription_id)
            if not found:
                continue
            gone += 1
            unsaved = not saved                 # a later save finishes an earlier one
            which = f"every {sub.entity_type}" if sub.entity_id is None \
                else f"{sub.entity_type} {sub.entity_id}"
            server_log(f"Deleted webhook {sub.subscription_id}, which watched {which}")
        server_log(f"Cleared {gone} webhook subscription(s)")
        if unsaved:
            self.logger.error("Not all of that could be saved, so some of these webhooks may come "
                              "back after a restart. Put right what the error above names, then "
                              "restart the plugin and choose the menu item again.")
        return True

    def shutdown(self) -> None:
        """
        Called when the plugin is being shut down.
        """
        self.logger.info("Stopping plugin...")

        # Stop the webhook subsystem first: cancel dwell timers, flush stats to
        # disk, then stop the delivery worker. The in-progress delivery finishes
        # (bounded by the socket timeouts); any still-queued events are dropped.
        if self.webhook_manager:
            try:
                self.webhook_manager.shutdown()
                self.webhook_manager.save()
            except Exception as e:
                self.logger.error(f"\t❌ Error saving webhook subscriptions: {e}")
        if self.webhook_dispatcher:
            try:
                self.webhook_dispatcher.stop()
            except Exception as e:
                self.logger.error(f"\t❌ Error stopping webhook dispatcher: {e}")

        # Clean up MCP handler
        if self.mcp_handler:
            try:
                self.mcp_handler.stop()
                self.logger.info("\t✅ MCP handler stopped")
            except Exception as e:
                self.logger.error(f"\t❌ Error stopping MCP handler: {e}")
            finally:
                self.mcp_handler = None

    # ────────────────────────────────────────────────────────────────────────
    # Mac sleep / wake — lightweight observability hooks.
    #
    # ClaudeBridge is request/response over IWS, with no persistent client
    # connections to manage (each MCP request opens its own HTTP transaction
    # via Indigo's web server). Sleep/wake therefore needs no operational
    # cleanup — IWS itself goes dark on sleep and comes back on wake. The
    # value here is purely diagnostic: a clear log marker so future
    # "claude-code couldn't reach the server between X and Y" investigations
    # can correlate the gap with the Mac sleeping rather than hunting for
    # a fault. The entity index is left running (it is in memory and holds
    # no external resources).
    # ────────────────────────────────────────────────────────────────────────
    def prepare_to_sleep(self) -> None:
        self.logger.info("Mac going to sleep — MCP endpoint will be unreachable until wake")
        super().prepare_to_sleep()
    prepareToSleep = prepare_to_sleep

    def wake_up(self) -> None:
        super().wake_up()
        self.logger.info("Mac woke — MCP endpoint reachable again")
    wakeUp = wake_up

    ########################################
    # MCP Endpoint Handler for IWS
    ########################################
    
    def handle_mcp_endpoint(self, action, dev=None, callerWaitingForResult=True):
        """
        Handle MCP requests through Indigo IWS.
        This method is called when the /message/<plugin_id>/mcp/ endpoint is accessed.

        Args:
            action: Indigo action containing request details
            dev: Optional device reference
            callerWaitingForResult: Whether caller is waiting for result

        Returns:
            Dict with status, headers, and content for IWS response
        """
        # Extract request details
        method = (action.props.get("incoming_request_method") or "").upper()
        headers = dict(action.props.get("headers", {}))
        body = action.props.get("request_body") or ""

        # Validate MCP handler is available
        if not self.mcp_handler:
            self.logger.error("❌ MCP handler not initialized")
            return self._jsonrpc_http_error(
                503, body, "MCP server unavailable - plugin initialization failed; "
                           "see the Indigo event log and reload the plugin")

        # Delegate to MCP handler (it will handle logging)
        try:
            response = self.mcp_handler.handle_request(method, headers, body)
        except Exception as e:
            # The detail stays in the event log; the caller gets a fixed
            # message and a reference to find it by, never the exception text
            # (an internal path, or anything the exception echoed).
            ref = self._error_ref()
            self.logger.error(f"❌ MCP endpoint error [{ref}]: {e}")
            return self._jsonrpc_http_error(
                500, body, f"Claude Bridge internal error; see the event log, reference {ref}")
        self._note_activity()
        return response

    @staticmethod
    def _error_ref() -> str:
        """A short reference that ties an error reply to its event-log line."""
        return f"{int(time.time() * 1000) & 0xFFFFFF:06x}"

    def _side_endpoint_refusal(self, action, html: bool):
        """The checks /health and /explorer share with /mcp: a web page from
        another site is refused (the MCP endpoint's Origin guard), and for
        the explorer, a Bearer key scopes.json gives no scopes is shown
        nothing. A request with no Bearer (a browser) is served.
        Returns an IWS reply to send, or None to carry on."""
        headers = {str(k).lower(): v for k, v in dict(action.props.get("headers", {}) or {}).items()}
        origin = headers.get("origin")
        if not self.mcp_handler._origin_allowed(origin):
            self.logger.warning(f"⛔ Refused a request from a web page at {origin!r}: "
                                f"not this Mac or the Indigo server")
            message = "Forbidden: requests from this Origin are not accepted"
            if html:
                return {"status": 403, "headers": {"Content-Type": "text/html; charset=utf-8"},
                        "content": f"<h1>Forbidden</h1><p>{message}</p>"}
            return {"status": 403, "headers": {"Content-Type": "application/json; charset=utf-8"},
                    "content": json.dumps({"status": "forbidden", "error": message})}
        if html:
            # A browser never sends a Bearer on a page load: IWS admitted it
            # by user and password or the local secret, and it is served as
            # before 3.12.3. Only a Bearer that scopes.json gives no scopes is
            # refused here.
            bearer = self.mcp_handler._extract_bearer(headers)
            if bearer and not self.mcp_handler.scope_manager.has_any_scope(bearer):
                from mcp_server.mcp_handler import NO_SCOPES_MESSAGE
                return {"status": 403, "headers": {"Content-Type": "text/html; charset=utf-8"},
                        "content": f"<h1>Forbidden</h1><p>{_html.escape(NO_SCOPES_MESSAGE)}</p>"}
        return None

    @staticmethod
    def _jsonrpc_http_error(status: int, body: str, message: str) -> dict:
        """An HTTP error whose body is still a JSON-RPC error for the request's
        id, so any client — the bundled proxy or another — can match it to the
        request it is waiting on. A bare {"error": ...} matched nothing."""
        try:
            request = json.loads(body) if body else None
        except (TypeError, ValueError):
            request = None
        request_id = request.get("id") if isinstance(request, dict) else None
        return {
            "status": status,
            "headers": {"Content-Type": "application/json; charset=utf-8"},
            "content": json.dumps({"jsonrpc": "2.0", "id": request_id,
                                   "error": {"code": -32603, "message": message}}),
        }

    def _note_activity(self) -> None:
        """Stamp lastActivity on the Claude Bridge device, at most once a
        minute. Never raises: it runs after every MCP request."""
        now = time.monotonic()
        if now - self._last_activity_write < 60:
            return
        self._last_activity_write = now
        try:
            dev = self.mcp_server_device
            if dev is not None:
                dev.updateStateOnServer(key="lastActivity", value=str(indigo.server.getTime()))
        except Exception as exc:
            self.logger.debug(f"Could not update lastActivity: {exc}")

    def _set_server_status(self, value: str) -> None:
        """Set serverStatus on the Claude Bridge device if it differs."""
        try:
            dev = self.mcp_server_device
            if dev is not None and dev.states.get("serverStatus") != value:
                dev.updateStateOnServer(key="serverStatus", value=value)
        except Exception as exc:
            self.logger.debug(f"Could not update serverStatus: {exc}")

    ########################################
    # Health / Diagnostics IWS endpoint
    ########################################

    def handle_health_endpoint(self, action, dev=None, callerWaitingForResult=True):
        """
        GET /message/com.clives.indigoplugin.claudebridge/health/
        Returns plugin uptime, session count, tool inventory and recent
        tool-call latencies as JSON. Cheap to call — safe for monitors.

        Auth: IWS bearer auth first (like every /message/ endpoint), then the
        plugin's scopes: the full snapshot names the configured keys and their
        scopes and lists recent tool calls, so only an admin key gets it. Any
        other key gets the basic status and its own rate limits (see
        MCPHandler.health_for_caller). Rate-limiter keys (bearer tokens) are
        masked to a non-reversible digest before they reach this payload —
        see RateLimiter.snapshot() — so no token strings are exposed.
        """
        if not self.mcp_handler:
            return {
                "status": 503,
                "headers": {"Content-Type": "application/json"},
                "content": json.dumps({
                    "status": "unavailable",
                    "error":  "MCP handler not initialized",
                }),
            }
        refused = self._side_endpoint_refusal(action, html=False)
        if refused:
            return refused
        try:
            headers = dict(action.props.get("headers", {}) or {})
            data = self.mcp_handler.health_for_caller(headers, plugin_start_time=self._start_time)
            return {
                "status":  200,
                "headers": {"Content-Type": "application/json; charset=utf-8"},
                "content": json.dumps(data, default=str, indent=2),
            }
        except Exception as e:
            ref = self._error_ref()
            self.logger.error(f"❌ Health endpoint error [{ref}]: {e}")
            return {
                "status":  500,
                "headers": {"Content-Type": "application/json"},
                "content": json.dumps({"status": "error",
                                       "error": f"see the event log, reference {ref}"}),
            }

    ########################################
    # Tool Explorer IWS endpoint (HTML)
    ########################################

    def handle_explorer_endpoint(self, action, dev=None, callerWaitingForResult=True):
        """
        GET /message/com.clives.indigoplugin.claudebridge/explorer/
        Returns an interactive HTML page documenting every registered MCP tool
        — its description, arguments, and required fields. Useful for users,
        plugin testers, and debugging during development.

        Auth: IWS auth, then the MCP endpoint's Origin guard, and a Bearer key
        that scopes.json gives no scopes at all is refused, as it is for
        tools/list. Any key with a scope sees the whole page: it is read-only
        tool documentation, with no token strings or live data.
        """
        if not self.mcp_handler:
            return {
                "status":  503,
                "headers": {"Content-Type": "text/html"},
                "content": "<h1>Claude Bridge unavailable</h1><p>MCP handler not initialized.</p>",
            }
        refused = self._side_endpoint_refusal(action, html=True)
        if refused:
            return refused
        try:
            mcp_endpoint = "/message/com.clives.indigoplugin.claudebridge/mcp/"
            html = self.mcp_handler.get_tool_explorer_html(endpoint_url=mcp_endpoint)
            return {
                "status":  200,
                "headers": {"Content-Type": "text/html; charset=utf-8"},
                "content": html,
            }
        except Exception as e:
            ref = self._error_ref()
            self.logger.error(f"❌ Explorer endpoint error [{ref}]: {e}")
            return {
                "status":  500,
                "headers": {"Content-Type": "text/html"},
                "content": (f"<h1>Internal error</h1><p>See the Claude Bridge event log, "
                            f"reference {_html.escape(ref)}.</p>"),
            }

    ########################################
    # Menu Actions
    ########################################

    def scaffold_scopes_menu(self) -> None:
        """Create a starter scopes.json next to the plugin Preferences. Idempotent."""
        from pathlib import Path as _Path
        scopes_path = _Path(indigo.server.getInstallFolderPath()) / (
            "Preferences/Plugins/com.clives.indigoplugin.claudebridge/scopes.json"
        )
        if scopes_path.exists():
            server_log(f"Claude Bridge: scopes.json already exists at: {scopes_path}")
            return
        # default_scopes is READ for a new file: a token nobody listed gets
        # read-only access, not everything. Only a NEW file gets this — an
        # existing scopes.json is never rewritten. The two keys are published
        # placeholders (REPLACE_WITH_...): the loader refuses any entry still
        # holding one, with an ERROR, so an unedited starter admits nothing
        # through them.
        starter = {
            "default_scopes": ["read"],
            "tokens": {
                "REPLACE_WITH_FULL_BEARER_TOKEN_FOR_CLAUDE_CODE": {
                    "name":   "claude-code",
                    "scopes": ["read", "write", "admin"]
                },
                "REPLACE_WITH_BEARER_FOR_PHONE_OR_OTHER_CLIENT": {
                    "name":   "phone-readonly",
                    "scopes": ["read"]
                }
            }
        }
        try:
            scopes_path.parent.mkdir(parents=True, exist_ok=True)
            scopes_path.write_text(json.dumps(starter, indent=2) + "\n", encoding="utf-8")
            # This file is KEYED BY FULL BEARER TOKENS once the user fills it in,
            # so it must not inherit a group/world-readable umask — same reasoning
            # as webhooks.json and the deployed proxy. ScopeManager re-asserts this
            # on every load in case the file is restored from a backup.
            try:
                _os.chmod(scopes_path, 0o600)
            except Exception as _e:
                server_log(f"Claude Bridge: could not chmod scopes.json to 0600: {_e}",
                           isError=True)
            server_log(f"Claude Bridge: Wrote starter scopes.json to: {scopes_path}")
            server_log("Claude Bridge: Nothing changes until you choose Reload scopes.json or "
                       "the plugin restarts. From then on any key that is not in the file can "
                       "only read, so put your real keys in it first. If you do not want it "
                       "after all, delete the file before then.")
        except Exception as e:
            server_log(f"Claude Bridge: Could not create scopes.json: {e}", isError=True)

    def reload_scopes_menu(self) -> None:
        """Reload scopes.json without restarting the plugin."""
        if not self.mcp_handler:
            server_log("Claude Bridge: MCP handler not initialized", isError=True)
            return
        manager = self.mcp_handler.scope_manager
        # When it cannot be loaded, reload() itself logs what access now
        # applies: no file at all is every key admin (WARNING); a vanished or
        # broken file keeps what was in force, or falls to read-only (ERROR).
        if manager.reload():
            summary = manager.summary()
            server_log(
                f"Claude Bridge: scopes.json reloaded — {summary['tokens_configured']} token(s), "
                f"default={summary['default_scopes']}"
            )

    def stop_using_scopes_menu(self) -> None:
        """Go back to having no scopes.json, on purpose."""
        if not self.mcp_handler:
            server_log("Claude Bridge: MCP handler not initialized", isError=True)
            return
        manager = self.mcp_handler.scope_manager
        if not manager.stop_using_file():
            server_log(f"Claude Bridge: Nothing has changed, because the file is still there. "
                       f"Move it away first, then choose this again: {manager.scopes_file}",
                       isError=True)
            return
        # What access that leaves has been logged by the manager.
        server_log("Claude Bridge no longer uses scopes.json.")

    # ── Plugin-provided MCP tools (v2.26.0) ─────────────────────────────

    def subscribe_to_provider_broadcasts(self, provider_ids) -> None:
        """Subscribe once per provider to its "mcp_tools_updated" broadcast, so
        a provider that starts or updates re-registers its tools without a
        Claude Bridge restart. A provider is only known after discovery, which
        is why every rescan calls this rather than startup doing it once."""
        for pid in provider_ids or ():
            if pid in self._provider_broadcasts_subscribed:
                continue
            try:
                indigo.server.subscribeToBroadcast(pid, "mcp_tools_updated", "on_mcp_tools_updated")
                self._provider_broadcasts_subscribed.add(pid)
            except Exception as exc:
                self.logger.warning(f"\t⚠️  Could not subscribe to {pid} broadcasts: {exc}")

    def on_mcp_tools_updated(self, arg=None) -> None:
        """A provider says its tool set changed — usually it has just started."""
        if not self.mcp_handler:
            return
        try:
            result = self.mcp_handler.refresh_external_tools()
            self.logger.debug(f"Plugin-provided tools refreshed on broadcast: {result}")
        except Exception as exc:
            self.logger.error(f"\t❌ Plugin-provided tool refresh failed: {exc}")

    def print_external_tools_menu(self) -> None:
        """Menu action: every provider, its tools and the write gate, to the log."""
        if not self.mcp_handler:
            server_log("Claude Bridge: MCP handler not initialized", isError=True)
            return
        lines = self.mcp_handler.external_tools.summary()
        if not lines:
            server_log("Claude Bridge: no plugin-provided MCP tools — no installed plugin "
                       "ships Contents/Resources/mcp-manifest.json")
            return
        gate = ("allowed" if self.external_tools_allow_writes
                else "REFUSED — tick 'Allow plugin-provided tools to make changes' under Configure to allow them")
        server_log(f"Claude Bridge — plugin-provided MCP tools (writes {gate}):\n"
                   + "\n".join(lines))

    def rescan_external_tools_menu(self) -> None:
        """Menu action: re-read every provider manifest now."""
        if not self.mcp_handler:
            server_log("Claude Bridge: MCP handler not initialized", isError=True)
            return
        try:
            result = self.mcp_handler.refresh_external_tools()
            msg = (f"Claude Bridge: rescanned plugin-provided tools — {len(result['tools'])} "
                   f"tool(s) from {len(result['providers'])} provider(s)")
            if result["removed"]:
                msg += f", removed {', '.join(result['removed'])}"
            server_log(msg + ". A connected client sees a new tool only from its next session.")
        except Exception as e:
            server_log(f"Claude Bridge: plugin-provided tool rescan failed: {e}", isError=True)

    def clear_cache_menu(self) -> None:
        """Drop every cached read-tool result."""
        if not self.mcp_handler:
            server_log("Claude Bridge: MCP handler not initialized", isError=True)
            return
        n = self.mcp_handler.tool_cache.clear()
        server_log(f"Claude Bridge: Cleared {n} cached tool result(s)")

    def show_health_menu(self) -> None:
        """Menu action: print health snapshot to the Indigo log."""
        if not self.mcp_handler:
            server_log("Claude Bridge: MCP handler not initialized", isError=True)
            return
        try:
            data = self.mcp_handler.get_health_data(plugin_start_time=self._start_time)
            server_log("Claude Bridge — Health Snapshot:\n" +
                       json.dumps(data, default=str, indent=2))
        except Exception as e:
            server_log(f"Claude Bridge: Health snapshot failed: {e}", isError=True)

    def show_changes_menu(self) -> None:
        """Menu action: print the last 20 changes, newest first, and say where
        the whole change log is kept (3.4.0)."""
        log = getattr(self.mcp_handler, "change_log", None) if self.mcp_handler else None
        if log is None:
            server_log("Claude Bridge: the change log is not running", isError=True)
            return
        try:
            from mcp_server.security.change_log import describe
            found = log.read(limit=20)
            lines = [f"Claude Bridge - the last {len(found['entries'])} change(s), newest first:"]
            lines += [f"   {describe(e)}" for e in found["entries"]] or ["   (none recorded yet)"]
            if found.get("files_not_read"):
                lines.append("   Not read, as they are not this log's monthly files: "
                             + ", ".join(found["files_not_read"]))
            lines += ["", f"The whole log, one file a month: {log.folder}",
                      "Claude can read it with the change_log tool."]
            server_log("\n".join(lines))
        except Exception as e:
            server_log(f"Claude Bridge: could not read the change log: {e}", isError=True)

    def show_explorer_url_menu(self) -> None:
        """Menu action: print the tool explorer URL(s) to the Indigo log."""
        urls = self._get_mcp_client_urls()
        explorer_path = "/message/com.clives.indigoplugin.claudebridge/explorer/"
        lines = ["Claude Bridge — Tool Explorer URLs:", ""]
        for u in urls:
            base = u["url"].rsplit("/message/", 1)[0]
            lines.append(f"   {u['label']}: {base}{explorer_path}")
        lines += [
            "",
            "Open in any browser. IWS authentication required (your IWS credentials or local secret).",
        ]
        server_log("\n".join(lines))

    def show_mcp_client_info_menu(self) -> None:
        """Menu action to show Claude Desktop MCP client connection information."""
        # Get all available connection URLs
        urls = self._get_mcp_client_urls()

        # The docs link and the secrets.json path follow the running server,
        # never a typed version number.
        try:
            install_folder = indigo.server.getInstallFolderPath()
            docs_version = ".".join(str(indigo.server.version).split(".")[:2])
        except Exception:
            install_folder = "/Library/Application Support/Perceptive Automation/Indigo <version>"
            docs_version = "2025.2"
        secrets_json = os.path.join(install_folder, "Preferences", "secrets.json")
        docs_url = (f"https://docs.indigodomo.com/{docs_version}/user/remote-access/"
                    f"web-server/#authentication")

        try:
            proxy_path = str(client_setup.scripts_dir_for(install_folder) / client_setup.PROXY_NAME)
        except Exception:
            proxy_path = client_setup.PROXY_NAME
        script_is_there = os.path.exists(proxy_path)
        local_url, source = web_address.local_web_server()

        def entry(command, args, **extra):
            return json.dumps({"mcpServers": {client_setup.SERVER_KEY: {
                "command": command, "args": args, **extra}}}, indent=2)

        rule = "=" * 80
        lines = [
            "🌐 HOW TO CONNECT TO CLAUDE BRIDGE",
            "",
            rule,
            "",
            "🔧 THE CLAUDE DESKTOP APP ON THIS MAC: the simplest way",
            "   Put this in the app's claude_desktop_config.json and restart the app. The script it",
            "   runs is the plugin's own and already holds your access key." if script_is_there else
            "   runs is not there yet: tick 'Auto-configure Claude Code' under Configure and save.",
            "",
            entry("python3", [proxy_path]),
            "",
            rule,
            "",
            "📍 THE ADDRESSES THE PLUGIN ANSWERS AT",
            "",
        ]
        for u in urls:
            lines += [f"   {u['url']}", f"      {u['when']}"]
        if not any(u["label"].startswith(("Remote", "Private")) for u in urls):
            lines += ["",
                      "   Away from home none of these work by themselves. Set up an Indigo Reflector, or join",
                      "   both machines to a private network such as Tailscale and use this Mac's address there."]
        if source == web_address.ASSUMED:
            lines += ["",
                      f"   Indigo could not say which port its web server uses, so {local_url} is",
                      "   Indigo's usual one. Change the port if you have changed yours."]
        lines += [
            "",
            "   Every address needs an access key. At home that is a local secret, from",
            f"   {secrets_json}",
            f"   Indigo's guide to it: {docs_url}",
            "",
        ]

        network = next((u for u in urls if u["label"].startswith("Network")), None)
        if network:
            args = ["-y", "mcp-remote", network["url"]]
            extra = {}
            if network["url"].startswith("https://"):
                # Trust the one certificate rather than switching verification
                # off: NODE_TLS_REJECT_UNAUTHORIZED=0 turns off certificate
                # checks for every connection that Node process makes.
                extra = {"env": {"NODE_EXTRA_CA_CERTS": "/path/to/your-indigo-certificate.pem"}}
            else:
                args.append("--allow-http")
            args += ["--header", "Authorization:Bearer YOUR_LOCAL_SECRET_KEY"]
            lines += [
                rule,
                "",
                "🔧 THE CLAUDE DESKTOP APP ON ANOTHER MACHINE AT HOME (needs Node.js there)",
                "",
                entry("npx", args, **extra),
                "",
                "   Replace YOUR_LOCAL_SECRET_KEY with your local secret.",
            ]
            if extra:
                lines += [
                    "   If your certificate is self-signed, export it as a .pem file and point",
                    "   NODE_EXTRA_CA_CERTS at it; otherwise take the env part out. Do NOT set",
                    "   NODE_TLS_REJECT_UNAUTHORIZED=0, which turns off certificate checks altogether.",
                ]
            lines.append("")
        reflector = next((u for u in urls if u["label"] == "Remote (Reflector)"), None)
        if reflector:
            lines += [
                rule,
                "",
                "🔧 THE CLAUDE DESKTOP APP AWAY FROM HOME, THROUGH YOUR REFLECTOR (needs Node.js there)",
                "",
                entry("npx", ["-y", "mcp-remote", reflector["url"],
                              "--header", "Authorization:Bearer YOUR_REFLECTOR_API_KEY"]),
                "",
                "   Replace YOUR_REFLECTOR_API_KEY with an API key from your Indigo account.",
                "",
            ]
        lines += self._claude_code_connection_lines()

        server_log("\n".join(lines))

    def _claude_code_connection_lines(self) -> list:
        """How Claude Code on this Mac reaches the plugin, and the Terminal
        line that sets the user-level entry to match (3.8.0). The user-level
        entry lives in ~/.claude.json, Claude Code's own file, so the plugin
        prints the command rather than editing it."""
        transport = client_setup.normalise_transport(self.pluginPrefs.get("claude_code_transport"))
        try:
            proxy_path = (client_setup.scripts_dir_for(indigo.server.getInstallFolderPath())
                          / client_setup.PROXY_NAME)
        except Exception:
            proxy_path = client_setup.PROXY_NAME
        entry = client_setup.mcp_entry(proxy_path, transport, self._web_server_url())
        how = ("straight to Indigo's web server over HTTP (MCP 2026-07-28)"
               if transport == client_setup.TRANSPORT_HTTP
               else "through the go-between script (MCP 2025-06-18)")
        return [
            "=" * 80,
            "",
            f"💻 CLAUDE CODE ON THIS MAC: set to connect {how}.",
            "   Change it under Plugins > Claude Bridge > Configure > Connect Claude Code.",
            "   The plugin keeps ~/.mcp.json to match. Claude Code reads that in your home folder and",
            "   any folder inside it. For a folder anywhere else, use its own list: in Terminal, type",
            "",
            f"   claude mcp remove -s user {client_setup.SERVER_KEY}",
            f"   {client_setup.user_scope_command(entry)}",
            "",
            "   Neither line contains your access key. Then start a new Claude Code session.",
            "",
        ]

    ########################################
    # Configuration UI Validation
    ########################################

    def validatePrefsConfigUi(self, values_dict: indigo.Dict) -> tuple:
        """
        Validate plugin configuration.

        :param values_dict: the values dictionary to validate
        :return: (True/False, values_dict, errors_dict)
        """
        errors_dict = indigo.Dict()

        # Validate log level
        try:
            log_level = int(values_dict.get("log_level", 20))
            if log_level not in [5, 10, 20, 30, 40, 50]:
                errors_dict["log_level"] = "Invalid log level"
        except (ValueError, TypeError):
            errors_dict["log_level"] = "Log level must be a valid number"

        # Phase 2 — rate limit / cache TTL bounds
        for fld, lo, hi, default in (
            ("rate_limit_per_minute", 1,    100_000, 120),
            ("rate_limit_per_day",    1, 10_000_000, 5_000),
            ("cache_ttl_seconds",     0,        300, 60),
        ):
            try:
                v = int(values_dict.get(fld, default))
                if v < lo or v > hi:
                    errors_dict[fld] = f"Must be between {lo} and {hi}"
            except (ValueError, TypeError):
                errors_dict[fld] = "Must be a whole number"

        # Confirm list: device ids only, each one a real device. A typo would
        # otherwise leave the device it meant unprotected without a word.
        bad = []
        for word in confirm_ids_text(values_dict.get("confirm_devices")).replace(",", " ").split():
            if not word.isdigit() or int(word) not in indigo.devices:
                bad.append(word)
        if bad:
            errors_dict["confirm_devices"] = ("No longer a device: " + ", ".join(bad[:5])
                                              + ". Pick the devices again.")

        # Where webhooks may send. An entry nothing can match was dropped without
        # a word, and the list then looked empty to whoever created a webhook.
        # Only while they are switched on, so that an old mistake in a feature
        # that is off does not stop another setting being saved.
        if as_bool(values_dict.get("webhooks_enabled"), False):
            for field in ("webhook_allowlist", "webhook_http_allowlist"):
                unused = Allowlist.from_entries(_entries(values_dict.get(field))).rejected
                if unused:
                    errors_dict[field] = ". ".join(unused[:5]) + "."

        # Sensors that read "on" when shut: a wrong id here would leave a door
        # reported the wrong way round.
        problem = reversed_contacts_problem(values_dict.get("contacts_on_when_shut"),
                                            indigo.devices)
        if problem:
            errors_dict["contacts_on_when_shut"] = problem

        return (len(errors_dict) == 0, values_dict, errors_dict)

    ########################################
    # Plugin Event System (claudeEvent triggers)
    ########################################

    def triggerStartProcessing(self, trigger):
        """Indigo lifecycle: a trigger configured against this plugin was enabled.

        Store the trigger object so fire_claude_event() can fire it via
        indigo.trigger.execute() — that API requires a trigger OBJECT, not a
        string event ID.  Neither indigo.server.fireEvent() nor
        self.triggerEvent() exist on PluginBase; both raise AttributeError.
        """
        super().triggerStartProcessing(trigger)
        self.event_triggers[trigger.id] = trigger

    def triggerStopProcessing(self, trigger):
        """Indigo lifecycle: trigger disabled or deleted."""
        super().triggerStopProcessing(trigger)
        self.event_triggers.pop(trigger.id, None)

    def fire_claude_event(self, event_name: str, data=None, source: str = "claude") -> dict:
        """
        Fire all claudeEvent triggers via the standard PluginBase lifecycle:
        iterate self.event_triggers (populated by triggerStartProcessing) and
        execute every trigger whose pluginTypeId matches the Events.xml event ID.

        Inside the user's Trigger actions, the payload is accessible as
        (Indigo's event-data substitution, as Events.xml documents):
            %%e:"name"%%   %%e:"data"%%   %%e:"source"%%
        Per-trigger filtering is done via Trigger Conditions checking those
        substitutions (Indigo's standard mechanism — no custom code needed).

        Indigo passes the payload from API 3.7 (Indigo 2025.1). Before that the
        trigger is fired without it, and the reply says so. With more than one
        trigger none is fired: they could not tell whose event it was.

        Returns a small dict the MCP tool serialises back to Claude. Indigo does
        not say whether a trigger's conditions let its actions run, so a trigger
        is "asked", never "ran".
        """
        # data: serialise dicts/lists; preserve falsy non-None scalars (0, False)
        if isinstance(data, (dict, list)):
            data_str = json.dumps(finite_only(data))
        elif data is None:
            data_str = ""
        else:
            data_str = str(data)

        payload = {
            "name":   event_name or "",
            "data":   data_str,
            "source": source or "claude",
        }

        with_data = _takes_trigger_data()
        # trigger_data reaches condition and embedded scripts (event_data) and
        # the %%e:"name"%% substitutions.
        extra = {"trigger_data": payload} if with_data else {}
        ours = [t for t in list(self.event_triggers.values()) if t.pluginTypeId == "claudeEvent"]
        if len(ours) > 1 and not with_data:
            names = ", ".join(f"'{getattr(t, 'name', '')}' ({t.id})" for t in ours[:5])
            return {"success": False, "event": event_name, "payload": payload,
                    "triggers_matched": len(ours), "triggers_asked": 0, "triggers_failed": 0,
                    "triggers": [],
                    "error": (f"Nothing was run. Before Indigo 2025.1 a trigger cannot be told which "
                              f"event was sent, so all {len(ours)} Claude Event triggers that are "
                              f"switched on would run: {names}. Use fire_trigger with the one you "
                              f"mean, or leave only one switched on.")}
        triggers = []
        for trigger in ours:
            entry = {"id": trigger.id, "name": str(getattr(trigger, "name", "")), "asked": True}
            try:
                indigo.trigger.execute(trigger, **extra)
            except Exception as e:
                entry.update(asked=False, error=str(e) or type(e).__name__)
                self.logger.error(f"[Trigger] execute failed for claudeEvent (id={trigger.id}): {e}")
            triggers.append(entry)

        failed = [t for t in triggers if not t["asked"]]
        asked = len(triggers) - len(failed)
        reply = {"success": not failed, "event": event_name, "payload": payload,
                 "triggers_matched": len(triggers), "triggers_asked": asked,
                 "triggers_failed": len(failed), "triggers": triggers}
        if failed:
            reply["error"] = (f"{len(failed)} of {len(triggers)} Claude Event trigger(s) could not "
                              f"be run: " + "; ".join(f"'{t['name']}' ({t['id']}): {t['error']}"
                                                     for t in failed[:5])
                              + (f". The other {asked} were asked, so do not simply send it again"
                                 if asked else ""))
        elif asked:
            reply["note"] = ("Each trigger was asked to run. One with conditions ran its actions "
                             "only if they passed, which Indigo does not report.")
        else:
            reply["note"] = "No enabled trigger of type Claude Event exists, so nothing was run."
        if triggers and not with_data:
            reply["data_passed"] = False
            reply["warning"] = ("This Indigo is older than 2025.1 and cannot pass the name and "
                                "data to a trigger, so the trigger was run without them.")

        shown = short_label(event_name)
        if triggers:
            self.logger.info(f"fire_claude_event '{shown}' asked {asked} trigger(s) to run"
                             f"{f', {len(failed)} failed' if failed else ''} "
                             f"(source={short_label(source)})")
        else:
            self.logger.info(f"fire_claude_event '{shown}' — no Indigo triggers configured for claudeEvent")
        return reply

    ########################################
    # Device Management
    ########################################

    def deviceStartComm(self, device: indigo.Device) -> None:
        """
        Called when a device should start communication.
        """
        if device.deviceTypeId == "mcpServer":
            self.logger.debug(f"MCP Server device started: {device.name}")
            # Store reference to device
            self.mcp_server_device = device

            # Update device states only if changed — avoids Event Log spam and DB churn.
            # "Running" only when the MCP handler actually started: a device
            # that said Running over a plugin answering every request with 503
            # sent people looking everywhere but the startup error.
            status = "Running" if self.mcp_handler is not None else "Unavailable"
            updates = []
            if device.states.get("serverStatus") != status:
                updates.append({"key": "serverStatus", "value": status})
            if device.states.get("accessMode") != "IWS":
                updates.append({"key": "accessMode", "value": "IWS"})
            # lastActivity is left alone: only a client's request is activity.
            if updates:
                device.updateStatesOnServer(updates)

    def deviceStopComm(self, device: indigo.Device) -> None:
        """
        Called when a device should stop communication.
        """
        if device.deviceTypeId == "mcpServer":
            self.logger.debug(f"MCP Server device stopped: {device.name}")
            # Update device state only if changed
            if device.states.get("serverStatus") != "Stopped":
                device.updateStateOnServer(key="serverStatus", value="Stopped")

            # Clear device reference
            if self.mcp_server_device and self.mcp_server_device.id == device.id:
                self.mcp_server_device = None

    @staticmethod
    def didDeviceCommPropertyChange(oldDevice, newDevice):
        """Restart comm only when the MCP server identity changes.

        serverName is the only user-editable prop on the mcpServer device
        type; nothing else justifies a stop/start cycle.
        """
        return oldDevice.pluginProps.get("serverName") != newDevice.pluginProps.get("serverName")

    def _note_cache_change(self, domain: str) -> None:
        """Mark a tool-cache domain dirty after a real-world change.

        Wrapped because it runs on the hottest callback path in the plugin: it
        must never raise (a cache bookkeeping failure must not break device
        event handling) and must never be expensive.
        """
        try:
            handler = self.mcp_handler
            if handler is not None and getattr(handler, "tool_cache", None) is not None:
                handler.tool_cache.note_external_change(domain)
        except Exception:
            pass   # deliberately silent: worst case is a stale read, not a fault

    def _mark_index_dirty(self) -> None:
        """Tell the search index it no longer matches Indigo; the next search
        rebuilds it. Same rules as _note_cache_change: never raises, never
        expensive. This replaced a full rebuild after every
        execute_indigo_python and run_script call (about 1,600 in ten weeks),
        almost none of which had changed a name."""
        try:
            handler = self.mcp_handler
            manager = getattr(handler, "entity_index_manager", None) if handler is not None else None
            if manager is not None:
                manager.mark_dirty()
        except Exception:
            pass   # deliberately silent: the hourly rebuild is the safety net

    def deviceCreated(self, dev: indigo.Device) -> None:
        super().deviceCreated(dev)
        self._mark_index_dirty()
        self._note_cache_change("device")

    def deviceDeleted(self, dev: indigo.Device) -> None:
        super().deviceDeleted(dev)
        self._mark_index_dirty()
        self._note_cache_change("device")
        self._webhook_entity_deleted("device", dev)
        if dev.id in confirm_gate.listed_device_ids():
            self.logger.warning(
                f"'{dev.name}' ({dev.id}) has been deleted, and it was on the list of devices to "
                f"confirm. If you put another in its place, choose it under Configure > Also "
                f"confirm these devices, or commands to it are not held.")

    def variableCreated(self, var: indigo.Variable) -> None:
        super().variableCreated(var)
        self._mark_index_dirty()
        self._note_cache_change("variable")

    def variableDeleted(self, var: indigo.Variable) -> None:
        super().variableDeleted(var)
        self._mark_index_dirty()
        self._note_cache_change("variable")
        self._webhook_entity_deleted("variable", var)

    def actionGroupCreated(self, group) -> None:
        super().actionGroupCreated(group)
        self._mark_index_dirty()
        self._note_cache_change("action_group")

    def actionGroupDeleted(self, group) -> None:
        super().actionGroupDeleted(group)
        self._mark_index_dirty()
        self._note_cache_change("action_group")

    def actionGroupUpdated(self, origGroup, newGroup) -> None:
        super().actionGroupUpdated(origGroup, newGroup)
        if index_fields_changed("action_group", origGroup, newGroup):
            self._mark_index_dirty()
        self._note_cache_change("action_group")

    def variableUpdated(self, origVar: indigo.Variable, newVar: indigo.Variable) -> None:
        """
        Called when an Indigo variable changes. Marks the tool cache stale,
        marks the search index stale on a rename or move, and hands the change
        to the outbound webhooks.
        """
        super().variableUpdated(origVar, newVar)
        renamed_or_moved = index_fields_changed("variable", origVar, newVar)
        if renamed_or_moved:
            self._mark_index_dirty()
        if renamed_or_moved or origVar.value != newVar.value:
            # Tell the tool cache the world moved. Without this, list_variables /
            # get_variable_by_id kept serving the pre-change value for a full TTL
            # even though we had the change in hand right here — and until
            # 3.0.2 a rename or a move to another folder was not noted at all.
            # O(1) — a counter bump, not a store walk — because this fires
            # constantly.
            self._note_cache_change("variable")

        # Outbound webhooks (own try/except inside; gated on the enabled flag)
        self._webhook_on_variable_change(origVar, newVar)

    def deviceUpdated(self, origDev: indigo.Device, newDev: indigo.Device) -> None:
        """
        Called when a device state or configuration is updated. Marks the
        tool cache stale and hands the change to the outbound webhooks;
        changes to the plugin's own mcpServer device are only logged.

        Loop-guard: this plugin both subscribeToChanges() AND writes to its own
        mcpServer device states (via deviceStartComm). Without this guard, a
        state write inside the mcpServer branch would fire deviceUpdated again
        and loop. Per-device self-checks aren't sufficient if the plugin ever
        has more than one device — block the whole pluginId at the top.
        """
        super().deviceUpdated(origDev, newDev)
        if newDev.pluginId == self.pluginId:
            # Our own device: config tracking only, never the webhooks. This is
            # the ONLY place an mcpServer device reaches.
            if newDev.deviceTypeId == "mcpServer":
                self._handle_mcp_server_device_update(origDev, newDev)
            # Safe inside the guard: neither of these writes to Indigo.
            self._note_cache_change("device")
            if index_fields_changed("device", origDev, newDev):
                self._mark_index_dirty()
            return

        # A rename, move, enable/disable or type change makes the search index
        # stale. A state change does not, and is most of what arrives here.
        if index_fields_changed("device", origDev, newDev):
            self._mark_index_dirty()

        # Tell the tool cache the world moved — a light switched at the wall, by
        # a Z-Wave association, by a trigger, or by another plugin. Nothing else
        # invalidates on real-world change, so without this home_status /
        # get_device_by_id / list_devices served the pre-change value for up to
        # the full TTL and presented it as current. O(1), because this callback
        # fires on every sensor event on the estate.
        self._note_cache_change("device")

        # Outbound webhooks (all non-plugin devices; own try/except; gated)
        self._webhook_on_device_change(origDev, newDev)

    def _handle_mcp_server_device_update(self, origDev, newDev):
        """Track config changes on the plugin's own mcpServer device.

        Pulled out of deviceUpdated() so it can be called from the loop-guard
        early-return path too — see deviceUpdated() docstring.
        """
        from mcp_server.common.device_props import redact_props, redact_states
        changes = []
        # Compared as they are, shown with credentials hidden.
        old_props, new_props = (redact_props(dict(d.pluginProps), self.pluginId)
                                for d in (origDev, newDev))
        old_states, new_states = (redact_states(d.states) for d in (origDev, newDev))

        # Check property changes (actual configuration)
        for key in newDev.pluginProps:
            old_val = origDev.pluginProps.get(key)
            new_val = newDev.pluginProps.get(key)
            if old_val != new_val:
                changes.append(f"property '{key}': '{old_props.get(key)}' -> "
                               f"'{new_props.get(key)}'")

        # Check state changes (runtime status)
        for key in newDev.states:
            if key in origDev.states:
                old_val = origDev.states[key]
                new_val = newDev.states[key]
                if old_val != new_val:
                    changes.append(f"state '{key}': '{old_states[key]}' -> "
                                   f"'{new_states[key]}'")

        # Check device name change
        if origDev.name != newDev.name:
            changes.append(f"device name: '{origDev.name}' -> '{newDev.name}'")

        if changes:
            self.logger.debug(f"MCP Server device '{newDev.name}' updated: {', '.join(changes)}")

    def validateDeviceConfigUi(
        self, valuesDict: indigo.Dict, typeId: str, devId: int
    ) -> tuple:
        """
        Validate device configuration.
        """
        errors_dict = indigo.Dict()

        if typeId == "mcpServer":
            # Enforce single MCP Server device
            if self._count_mcp_server_devices(exclude_id=devId) > 0:
                errors_dict["serverName"] = (
                    "Only one MCP Server device is allowed per plugin"
                )

            # Validate server name
            server_name = valuesDict.get("serverName", "").strip()
            if not server_name:
                errors_dict["serverName"] = "Server name is required"

        return (len(errors_dict) == 0, valuesDict, errors_dict)

    def _count_mcp_server_devices(self, exclude_id: int = None) -> int:
        """
        Count the number of MCP Server devices, optionally excluding one by ID.
        """
        count = 0
        for device in indigo.devices.iter(filter="self"):
            if device.deviceTypeId == "mcpServer" and device.id != exclude_id:
                count += 1
        return count

    # Server management methods removed - MCP is always available via IWS
    

    def closedPrefsConfigUi(
        self, values_dict: indigo.Dict, user_cancelled: bool
    ) -> None:
        """
        Called when the plugin configuration dialog is closed.

        :param values_dict: the values dictionary
        :param user_cancelled: True if the user cancelled the dialog
        """
        if not user_cancelled:
            # Count the warnings this save raises, so the closing line says
            # "successfully" only when there were none.
            warnings = _WarningCounter()
            self.logger.addHandler(warnings)
            try:
                self._apply_prefs(values_dict)
            finally:
                self.logger.removeHandler(warnings)
            if warnings.count:
                self.logger.warning(
                    f"Configuration saved, with {warnings.count} warning(s) above to read.")
            else:
                self.logger.info(
                    "✅ Configuration updated successfully. Changes will take effect on next "
                    "MCP request.")

    def _log_confirm_list_change(self, old_text: str, new_text: str) -> None:
        """Name the devices a Configure save added to or took off the confirm
        list. One plain click in the list replaces the whole selection, so a
        protected device can drop off unseen; this line makes it seen."""
        def ids(text):
            return {w for w in str(text or "").replace(",", " ").split() if w.isdigit()}

        def names(id_set):
            out = []
            for did in sorted(id_set, key=int):
                try:
                    out.append(f"'{indigo.devices[int(did)].name}' ({did})")
                except Exception:
                    out.append(f"device {did}")
            return ", ".join(out)

        before, after = ids(old_text), ids(new_text)
        if before == after:
            return
        if after - before:
            self.logger.info(f"Confirm step: added {names(after - before)}")
        if before - after:
            self.logger.warning(f"Confirm step: {names(before - after)} no longer need(s) "
                                f"confirming. If that was a slip, Command-click to pick "
                                f"several devices in the list.")

    def _apply_prefs(self, values_dict) -> None:
        """The body of a Configure save (closedPrefsConfigUi)."""
        self.logger.info("Applying configuration changes...")

        # Update ALL configuration values from the dialog
        try:
            self.log_level = int(values_dict.get("log_level", 20))
        except (TypeError, ValueError):
            self.log_level = logging.INFO
        self.indigo_log_handler.setLevel(self.log_level)
        self.plugin_file_handler.setLevel(self.log_level)
        logging.getLogger("Plugin").setLevel(self.log_level)

        # Coerce the checkboxes via as_bool: a saved dialog can hand back
        # the string 'false', and bool('false') is True.
        self.allow_destructive_delete = as_bool(
            values_dict.get("allow_destructive_delete"), False)
        self.confirm_step_enabled = as_bool(values_dict.get("confirm_step_enabled"), True)
        self.confirm_by_person    = as_bool(values_dict.get("confirm_by_person"), False)
        new_confirm = confirm_ids_text(values_dict.get("confirm_devices"))
        self._log_confirm_list_change(getattr(self, "confirm_devices", ""), new_confirm)
        self.confirm_devices = new_confirm
        self.contacts_on_when_shut = str(values_dict.get("contacts_on_when_shut") or "")
        self.notification_sound = str(values_dict.get("notification_sound") or "").strip()
        self.external_tools_allow_writes = as_bool(
            values_dict.get("external_tools_allow_writes"), True)

        # Phase 2 — apply rate-limit / cache changes live (no restart needed).
        # Coerce ALL three before assigning any: a single try around both the
        # coercions and the live push meant a bad cache_ttl_seconds left the
        # two rate-limit fields already reassigned while the running limiter
        # kept the old values — plugin state and behaviour diverged silently
        # until the next restart.
        try:
            _per_minute = max(1, int(values_dict.get("rate_limit_per_minute", 120)))
            _per_day    = max(1, int(values_dict.get("rate_limit_per_day", 5000)))
            _cache_ttl  = max(0, min(300, int(values_dict.get("cache_ttl_seconds", 60))))
        except (TypeError, ValueError) as _e:
            self.logger.warning(f"\t⚠️  Could not parse Phase 2 settings, keeping "
                                f"the current values: {_e}")
        else:
            self.rate_limit_per_minute = _per_minute
            self.rate_limit_per_day    = _per_day
            self.cache_ttl_seconds     = _cache_ttl
        try:
            if self.mcp_handler:
                limiter = self.mcp_handler.rate_limiter
                limiter.per_minute = self.rate_limit_per_minute
                limiter.per_day    = self.rate_limit_per_day
                self.mcp_handler.tool_cache.set_ttl(self.cache_ttl_seconds)
                admin = limiter.effective_limits()["admin"]
                self.logger.info(
                    f"\t✅ Rate limits updated: {self.rate_limit_per_minute}/min, "
                    f"{self.rate_limit_per_day}/day per access key (an admin key gets "
                    f"{admin['per_minute']}/min, {admin['per_day']}/day); "
                    f"cache TTL {self.cache_ttl_seconds}s"
                )
        except Exception as _e:
            self.logger.warning(f"\t⚠️  Could not apply Phase 2 settings to the "
                                f"running handler: {_e}")

        self._store_remembered()

        # Claude Code's connection (3.8.0): rewrite ~/.mcp.json at once when
        # the transport or the auto-configure box changed, rather than at
        # the next plugin start.
        if (self._claude_code_setting(values_dict)
                != getattr(self, "_applied_claude_code", None)):
            self._configure_claude_code(values_dict)

        # Apply webhook config live (enable/disable + allow-list) — no restart needed
        try:
            self._reconfigure_webhooks()
        except Exception as _we:
            self.logger.warning(f"\t⚠️  Could not apply webhook settings: {_we}")

        # Republish runtime config (same as startup — see runtime_config.py
        # for why this does not go through os.environ).
        runtime_config.configure(
            allow_destructive_delete = self.allow_destructive_delete,
            confirm_step_enabled     = getattr(self, "confirm_step_enabled", True),
            confirm_by_person        = getattr(self, "confirm_by_person", False),
            confirm_devices          = getattr(self, "confirm_devices", ""),
            contacts_on_when_shut    = getattr(self, "contacts_on_when_shut", ""),
            notification_sound       = getattr(self, "notification_sound", ""),
        )
        # A cached home_status may hold a door judged by the old list.
        if getattr(self, "mcp_handler", None):
            self.mcp_handler.tool_cache.clear()

    ########################################
    # Menu callbacks
    ########################################

    def showPluginInfo(self, valuesDict=None, typeId=None):
        """Re-run the startup banner on demand from the Plugins menu."""
        if log_startup_banner:
            extras = []
            try:
                urls = self._get_mcp_client_urls() if hasattr(self, "_get_mcp_client_urls") else []
                if urls:
                    extras.append(("MCP Local URL:", urls[0].get("url", "")))
            except Exception:
                pass
            _tool_count = (len(self.mcp_handler._tools)
                           if getattr(self, "mcp_handler", None) is not None
                           and getattr(self.mcp_handler, "_tools", None) is not None
                           else "?")
            extras.append(("Tools:", str(_tool_count)))
            try:
                extras.append(("scopes.json:", self._scopes_path()))
            except Exception:
                pass
            extras.append(("Timestamps in Log:", "ON" if self.timestamp_enabled else "OFF"))
            log_startup_banner(self.pluginId, self.pluginDisplayName, self.pluginVersion, extras=extras)
        else:
            server_log(f"{self.pluginDisplayName} v{self.pluginVersion}")
            try:
                server_log(f"scopes.json: {self._scopes_path()}")
            except Exception:
                pass

    def _scopes_path(self) -> str:
        """Where scopes.json lives (Configure and Show Plugin Info name it)."""
        return os.path.join(indigo.server.getInstallFolderPath(),
                            "Preferences/Plugins/com.clives.indigoplugin.claudebridge/scopes.json")

    def menuToggleTimestamps(self):
        self.timestamp_enabled = not self.timestamp_enabled
        self.pluginPrefs["timestampEnabled"] = self.timestamp_enabled
        # Saved now: pluginPrefs reach disk only on a clean shutdown, so a crash
        # or a forced quit used to undo the toggle.
        try:
            self.savePluginPrefs()
        except Exception as exc:
            self.logger.warning(f"\t⚠️  Could not save the timestamp setting: {exc}")
        if self._ts_filter:
            self._ts_filter.enabled = self.timestamp_enabled
        state = "ON" if self.timestamp_enabled else "OFF"
        server_log(f"[{self.pluginDisplayName}] Timestamps in Log -> {state}")
