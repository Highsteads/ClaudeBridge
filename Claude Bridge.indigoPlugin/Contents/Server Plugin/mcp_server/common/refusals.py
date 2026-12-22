#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    refusals.py
# Description: What to answer, and how loudly to log it, when Indigo or Claude
#              Bridge could not do what was asked.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import logging
import re
import sqlite3
from typing import Any, Dict, Optional

from .text_safety import MAX_FAULT_CHARS, MAX_LINE_CHARS, MAX_WHERE_CHARS, short_label


class CallerError(ValueError):
    """A request that cannot be carried out as asked (an ambiguous name, an
    argument out of range). handle_exception reports it to the caller and logs
    a WARNING, not an ERROR: nothing is wrong with the plugin. `extra` holds
    keys for the reply beside its error."""

    def __init__(self, message: str = "", **extra: Any):
        super().__init__(message)
        self.extra = extra


# The whole message Indigo 2025.2 gave, and nothing wider (measured 19-11-2026).
_NOT_ENABLED = re.compile(r"interface (.+?) is not enabled\.?", re.I)

# DB-API 2.0 drivers name a class InterfaceError too: sqlite3.InterfaceError is
# one, and the SQL Logger's PostgreSQL driver has its own. A class from one of
# these modules is a database fault, never Indigo refusing a command.
_DB_MODULES = frozenset({"sqlite3", "_sqlite3", "postgresql", "psycopg", "psycopg2",
                         "pg8000", "asyncpg", "pymysql", "MySQLdb", "mysql"})


def _from_a_database(e: Exception) -> bool:
    if isinstance(e, sqlite3.Error):
        return True
    return any(set((cls.__module__ or "").split(".")) & _DB_MODULES
               for cls in type(e).__mro__)


def interface_refusal(e: Exception, sent_nothing: bool = False) -> Optional[dict]:
    """Plain words for Indigo refusing a command because an interface is
    turned off, or None for anything else.

    Measured on Indigo 2025.2 (19-11-2026): with Interfaces > Z-Wave turned
    off, sendRaw (device= form), sendConfigParm (nodeId= form),
    exitInclusionExclusionMode and stopNetworkOptimize each raised
    InterfaceError "interface Z-Wave is not enabled" within a millisecond, and
    sent and logged nothing. That is the house's state, not a fault in the
    plugin, so it is a refusal (a WARNING), never a red Error.

    Only that measured case is a refusal: the class must be named
    InterfaceError somewhere in its MRO (the record names the class only, and
    Indigo offers it as indigo.PluginBase.InterfaceError, which this module
    does not import), must not come from a database driver, and its message
    must be "interface <name> is not enabled" and nothing else. Every other
    InterfaceError stays an Error.

    sent_nothing: the caller's command is one of those measured to send
    nothing; only then does the reply say "Nothing was sent". For any other
    command (a ping, starting a heal, entering inclusion or exclusion) Indigo
    refusing it is fact, and whether it sent nothing is not measured."""
    if not any(cls.__name__ == "InterfaceError" for cls in type(e).__mro__):
        return None
    if _from_a_database(e):
        return None
    said = str(e).strip()
    match = _NOT_ENABLED.fullmatch(said)
    if not match:
        return None
    name = match.group(1).strip()
    what = (f"Nothing was sent: {name} is turned off in Indigo." if sent_nothing
            else f"{name} is turned off in Indigo.")
    return {
        "success": False,
        "refused": "interface_not_enabled",
        "interface": name,
        "indigo_error": f"InterfaceError: {said}",
        "error": (f"Indigo refused it ({said}). {what} Interfaces > {name} > Enable in "
                  f"the Indigo client turns it back on, but leave it off if it was turned "
                  f"off on purpose, for example while a controller backup runs."),
    }


# Indigo's own words for a request it cannot carry out as asked. Only these:
# any other KeyError or ValueError may be a fault of the plugin's own, and
# stays an Error in the log. Measured on Indigo 2026.1.0, but for _NO_ELEMENT
# (2025.2).
_NO_SUCH_KEY = re.compile(r"key (id|name) (.+) not found in database")
_NO_ELEMENT = re.compile(r"ElementNotFoundError -- could not find .*?(?:ID )?(\S+)")
_NO_METHOD = re.compile(r"plugin does not define method (\w+)")
FIND_IT = "search_entities finds the right one."


def no_such(noun: str, oid: Any) -> str:
    """What every tool and the confirm step say of an id that is nothing's."""
    return f"No {noun} has id {oid}. {FIND_IT}"


def caller_mistake(e: Exception) -> Optional[str]:
    """What to answer when a request was refused for what it asked: what is
    wrong and what to do next. None when the fault may be the plugin's own."""
    if isinstance(e, CallerError):
        return str(e)
    # str() of a KeyError is its text in quotes.
    said = str(e.args[0] if isinstance(e, KeyError) and e.args else e).strip()
    match = _NO_SUCH_KEY.fullmatch(said)
    if match:
        return f"Nothing in Indigo has the {match[1]} {match[2]}. {FIND_IT}"
    match = _NO_ELEMENT.fullmatch(said)
    if match:
        return f"Nothing in Indigo has the id or name {match[1]}. {FIND_IT}"
    if "NameNotUniqueError" in said:
        return "Something in Indigo already has that name, so nothing was changed. Choose another."
    match = _NO_METHOD.search(said)
    if match:
        return (f"This device's plugin has no such command (it does not define {match[1]}), so "
                f"nothing was done. list_plugin_actions shows what the plugin can do.")
    return None


def failure_reply(e: Exception, logger: logging.Logger, where: str,
                  sent_nothing: bool = False) -> Dict[str, Any]:
    """The reply for an exception, logged as what it is: a WARNING when the
    request or the house's own settings are the reason, else an ERROR. The
    reply says all of it; the log gets one line, cut short, because it may
    repeat what the caller sent."""
    where = short_label(where, MAX_WHERE_CHARS)
    refusal = interface_refusal(e, sent_nothing=sent_nothing)
    if refusal is not None:
        logger.warning(f"[{where}]: {refusal['error']}")
        return refusal
    mistake = caller_mistake(e)
    if mistake is None:
        logger.error(short_label(f"Error in {where}: {e}", MAX_FAULT_CHARS))
    else:
        logger.warning(short_label(f"Error in {where}: {mistake}", MAX_LINE_CHARS))
    return {"error": mistake or str(e), "success": False}
