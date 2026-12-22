#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    scripts.py
# Description: Script and code tools — the Python Scripts folders, running a
#              script or arbitrary Python as a job, and the client's menus.
# Author:      CliveS & Claude Opus 5.5
# Date:        23-09-2026
# Version:     1.0

from ..common import exec_lock
from ..registry import tool
from ..tools.scripting_shell.scripting_shell_handler import (MENU_WAIT_DEFAULT, MENU_WAIT_MAX,
                                                              menu_path)
from ._schema import boolean, code as code_text, coerce_bool, enum, integer, number, string

_WAIT = number(f"Seconds to wait for the run to finish before handing back a job_id "
               f"(default {exec_lock.DEFAULT_WAIT_SECONDS}, 0-{exec_lock.MAX_WAIT_SECONDS})")
_MENU_WAIT = integer(f"Seconds to wait (default {MENU_WAIT_DEFAULT}, max {MENU_WAIT_MAX})")
_JOB_ID = string("Collect a run that is still going: the job_id an earlier call returned")
_JOB_NOTE = (
    f" A run of more than wait_seconds (default {exec_lock.DEFAULT_WAIT_SECONDS}) goes on in the "
    "background and comes back as a job to collect: {status: 'running', job_id}. Call again with "
    "that job_id for the result. It is kept "
    f"{exec_lock.RESULT_TTL_SECONDS // 60} minutes after the run ends, for the access key that "
    "started it. Only one run of this tool or its sibling goes at a time; another is refused. "
    "Code that calls another plugin's action and waits for it holds the reply until that ends; "
    "waitUntilDone=False does not, but gives no return value or error. The first 1 MB printed "
    "is kept; the reply shows the start, with the full length. What the run changes in the "
    "plugin host (sys.path, streams, root logging, working folder, environment) is put back "
    "after it and named in put_back; modules it imports stay loaded.")
_LOOKED_IN = "Python Scripts is looked in first, then Scripts."
_FOLDER_NOTE = (". A folder is accepted only if it is 'Python Scripts' or 'Scripts', by name or "
                "full path; any other is refused.")


def _cannot_be_undone(args) -> bool:
    """Whether an execute_client_menu_item call clicks something the delete
    gate holds elsewhere: the command that puts the Z-Wave controller into
    exclusion mode (the zwave tool's enter_exclusion), or the Edit menu's
    Delete, which deletes whatever is selected in the client. Reading a menu
    does not, nor does the command that stops exclusion."""
    if args.get("list_only") is True:
        return False
    menu, *items = [name.casefold() for name in menu_path(args.get("path"))] or [""]
    return any("exclusion" in item and not item.startswith("stop") for item in items) \
        or (menu == "edit" and any(item.startswith("delete") for item in items))


# Neither script reader is cached. Scripts are edited outside Claude Bridge
# (an editor, the triage task, a git pull) and nothing tells the cache, so a
# cached read_script served the old source for the whole TTL. A file read is
# cheap; a stale one is not.
@tool("list_python_scripts", scope="read",
      description=("List the Python scripts (.py files) in the Indigo script folders with "
                   "name, size, last-modified date and full path. With backups_for, list the "
                   "automatic backups kept for that one script instead (the newest five, and all "
                   "from the last 30 days)."),
      properties={"backups_for": string("Optional script filename whose backups to list")})
def list_python_scripts(ctx, backups_for=None):
    if backups_for:
        return ctx.script_tools_handler.list_script_backups(backups_for)
    return ctx.system_tools_handler.list_python_scripts()


@tool("read_script", scope="read", redact_output=True,
      description=("Read a Python script, or one of its backups. " + _LOOKED_IN),
      properties={"name": string("Script filename (with or without .py)" + _FOLDER_NOTE
                                 + " For a backup, '_backups/<filename>'")},
      required=["name"])
def read_script(ctx, name):
    return ctx.script_tools_handler.read_script(name)


@tool("write_script", scope="admin", invalidates={"script"}, sensitive=True,
      description=("Write a Python script. By default it overwrites an EXISTING one ("
                   + _LOOKED_IN[:-1] + "), taking a backup first (the newest five are "
                   "kept, and all from the last 30 days), and refuses a missing one. "
                   "create=true makes a NEW one in Python Scripts and refuses one that exists. "
                   "Text the same as the file is not written. A syntax error is reported with "
                   "its line, and the text is still saved."),
      properties={
          "name": string("Script filename (with or without .py)" + _FOLDER_NOTE),
          "content": code_text("Full Python source code"),
          "create": boolean("true to create a new script (default false: overwrite an "
                            "existing one)"),
      },
      required=["name", "content"])
def write_script(ctx, name, content, create=False):
    handler = ctx.script_tools_handler
    if coerce_bool(create):
        return handler.create_script(name, content)
    return handler.write_script(name, content)


@tool("delete_script", scope="admin", invalidates={"script"},
      description=("Archive a Python script: move it to _backups/_archived/, where it can be "
                   "recovered by hand, so the 'Allow deletions' setting does not hold it. "
                   + _LOOKED_IN + " Claude Bridge's own proxy script is refused."),
      properties={"name": string("Script filename to archive" + _FOLDER_NOTE)},
      required=["name"])
def delete_script(ctx, name):
    return ctx.script_tools_handler.delete_script(name)


@tool("run_script", scope="admin", invalidates={"*"}, sensitive=True, redact=True,
      description=("Execute a Python script with full access to the indigo module. " + _LOOKED_IN
                   + " Returns stdout/stderr. It runs inside Claude Bridge's own plugin host, not "
                   "in a process of its own as Indigo runs a script file. So an edited "
                   "helper module may not be read again until Claude Bridge restarts."
                   + _JOB_NOTE),
      properties={"name": string("Script filename (with or without .py)" + _FOLDER_NOTE),
                  "wait_seconds": _WAIT, "job_id": _JOB_ID})
def run_script(ctx, name=None, wait_seconds=None, job_id=None):
    return ctx.script_tools_handler.run_script(name, wait_seconds=wait_seconds, job_id=job_id)


@tool("execute_indigo_python", scope="admin", invalidates={"*"}, sensitive=True, redact=True,
      description=("Run arbitrary Python in this plugin's Indigo context. Has full access to the "
                   "`indigo` module (devices, variables, triggers, thermostat.setHeatSetpoint, "
                   "etc). mode='exec' runs a statement block and returns captured stdout/stderr. "
                   "mode='eval' evaluates a single expression and returns its repr in 'value'. "
                   "ADMIN scope — treat as arbitrary code execution on the Indigo server."
                   + _JOB_NOTE),
      properties={
          "code": code_text("Python source. For 'exec' use print() to surface output."),
          "mode": enum(["exec", "eval"], "exec (default) for statements, eval for a single "
                                         "expression"),
          "wait_seconds": _WAIT,
          "job_id": _JOB_ID,
      })
def execute_indigo_python(ctx, code=None, mode="exec", wait_seconds=None, job_id=None):
    return ctx.scripting_shell_handler.execute_indigo_python(
        code, mode, wait_seconds=wait_seconds, job_id=job_id)


# A menu item can change anything, so every cached read is dropped after one.
@tool("execute_plugin_menu_item", scope="admin", invalidates={"*"},
      description=("Click a plugin's menu item under the Indigo client's Plugins menu (e.g. "
                   "plugin_name='Zigbee2MQTT Bridge', menu_item_name='Refresh Device "
                   "Capabilities'). Uses AppleScript GUI scripting — requires the Indigo GUI "
                   "client to be running and System Events permission. ADMIN scope."),
      properties={
          "plugin_name": string("The name shown under the Plugins menu"),
          "menu_item_name": string("The menu item label to click"),
          "timeout": _MENU_WAIT,
      },
      required=["plugin_name", "menu_item_name"])
def execute_plugin_menu_item(ctx, plugin_name, menu_item_name, timeout=MENU_WAIT_DEFAULT):
    return ctx.scripting_shell_handler.execute_plugin_menu_item(
        plugin_name, menu_item_name, timeout)


@tool("execute_client_menu_item", scope="admin", invalidates={"*"},
      destructive_when=("Z-Wave exclusion or Edit > Delete", _cannot_be_undone),
      description=(
          "Click any item in the Indigo client's own menu bar, given the full path (e.g. "
          "path=['Interfaces','Z-Wave','Disable']). For client commands that have no API: this "
          "is the only way to make Indigo release the Z-Wave stick for a backup. Pass list_only=true "
          "with a menu or submenu path (or [] for the menu-bar titles) to READ a menu instead "
          "of clicking, which is how you find an item's current label: several are toggles "
          "that rename themselves, and the Z-Wave one reads 'Disable' when on and 'Enable' when "
          "off. A click brings the client to the front. Refuses Claude "
          "Bridge's own submenu, Quit, the Apple menu, and the Indigo menu's items that stop or "
          "start the server or connect to another. Needs the client running and System Events "
          "permission. ADMIN scope."),
      properties={
          "path": {"type": "array", "items": {"type": "string"},
                   "description": ("Menu path, outermost first, e.g. ['Interfaces','Z-Wave',"
                                   "'Disable']. At least two levels to click. For list_only this "
                                   "names the menu to read, and [] returns the menu-bar titles.")},
          "list_only": boolean("Read the menu's item names instead of clicking (default false)"),
          "timeout": _MENU_WAIT,
      },
      required=["path"])
def execute_client_menu_item(ctx, path, list_only=False, timeout=MENU_WAIT_DEFAULT):
    return ctx.scripting_shell_handler.execute_client_menu_item(path, list_only, timeout)
