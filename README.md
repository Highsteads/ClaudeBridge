# Claude Bridge for Indigo

**Ask Claude about your Indigo house in plain English, and have it check, switch and fix things for you.**

**Version:** 3.12.0
| **Author:** CliveS & Claude | **Needs:** Indigo 2023.2 or later, Claude Code and a paid Claude account

**[Read the full guide](https://highsteads.github.io/ClaudeBridge/)** — setting up, what everything means, and what to do when something goes wrong.

---

## What it does

This plugin lets [Claude](https://www.anthropic.com/claude), Anthropic's AI assistant, see and control your [Indigo](https://www.indigodomo.com) system from an ordinary conversation. You ask "which lights are on?", "turn the fan on for ten minutes" or "why didn't the bathroom light go off last night?", and Claude looks at the real state of your house, does what you asked, and reads the result back to check it worked. It gives Claude **75 tools** to do that with.

- **Answers questions about your house** from the live state of every device, variable, trigger, schedule and action group, and from the event log, including entries older than the Indigo window shows.
- **Controls your devices** — on, off, brightness, colour, thermostats, fans, sprinklers and locks — by name, and can switch something on for a set time and off again.
- **Writes and fixes scripts and plugins with you**, saving a backup of a script before every change, then running it and reading the event log to see whether it worked.
- **Finds what depends on what**, so you know which triggers, schedules and action groups use a device or variable before you change or delete it.
- **Tells you what switches a device and when**, and, for each time it changed in the last fortnight, what most likely did it.
- **Checks the health of the system** — devices in error, low batteries, devices that have gone quiet, plugins with an update waiting.
- **Keeps a record of every change** made through it, which you can print from the Plugins menu.
- **Keeps each client to what you allow.** Every tool is marked read, write or admin, deleting needs a setting you switch on, and you can give a phone a read-only key.

Everything goes through Indigo's own web server, behind the access key Indigo already uses, so nothing new is opened on your network. The plugin needs no API key and no extra Python packages.

## What it works with

| You need | Notes |
|---|---|
| **Indigo 2023.2 or later** | I develop and test it on Indigo 2025.2. |
| **[Claude Code](https://claude.ai/download)** | Anthropic's app for working with Claude on a Mac, on the Mac that runs Indigo. The plugin sets it up for you. The Claude desktop app can connect too — the guide shows how. |
| **A paid Claude account** | Claude Code needs one, usually a Claude Pro or Max subscription from [claude.ai](https://claude.ai). If you already have one, there is nothing more to pay. |

Other plugins can add tools of their own to Claude Bridge — my [Dashboards](https://github.com/Highsteads/Dashboards) plugin does, for example.

## Installing

1. Go to the [Releases page](https://github.com/Highsteads/ClaudeBridge/releases/latest) and download `Claude.Bridge.indigoPlugin.zip`
2. Unzip the downloaded file — you will get `Claude Bridge.indigoPlugin`
3. Double-click `Claude Bridge.indigoPlugin` — Indigo will install it automatically

## Setting it up

1. When Indigo asks whether to enable the plugin, say yes. The plugin creates a **Claude Bridge** device, and sets Claude Code up to use it.
2. Check the Indigo Event Log says **Claude Code integration configured**. If it says **No bearer token available** instead, Indigo has no access key yet, and the [Getting started](https://highsteads.github.io/ClaudeBridge/getting-started.html) page shows how to make one.
3. Quit and restart Claude Code, type `/mcp`, and check **indigo-mcp** is listed as connected. Then ask it "which lights are on?"

The [full guide](https://highsteads.github.io/ClaudeBridge/) goes through each step, explains every setting and menu item, and covers what to do if something does not work.

## What's new

The three most recent releases, word for word. Every release before these is in
**[the version history](https://highsteads.github.io/ClaudeBridge/changelog.html)**.

### 3.12.0 (2026-12-01)
A confirm step for doors and locks, and search that says when it has found nothing.

- **Doors and locks wait for Claude to confirm.** Switching or locking a lock, a garage or door controller, or any device in the new *Also confirm these devices* setting does nothing on the first request. So does running an action group, trigger or schedule that acts on one of them, runs a script, or cannot be read. Claude gets a one-time token and the instruction to send it back only if you asked for that action yourself, then calls the new `confirm` tool and the action runs. You are not asked anything, and it takes well under a second. It guards against Claude acting on an instruction it read in a variable, a description, a log line or a web page. The token works once, for the same key, for two minutes, and the confirmed call is checked again as itself. Indigo 2026.1's own MCP server works the same way. Python and scripts that Claude runs directly are not covered.
- **Search says when it has found nothing.** A result that shares only some of the words you searched for is marked `partial_match`, and when every result is like that, or there are none, the reply says `no_match` and tells Claude these are near misses, not answers. Before, "kitchen lamp" listed every kitchen device as if each were a match. Searches for devices in a particular state are unchanged.

Now 75 tools, 34 of them read-only.

### 3.11.1 (2026-12-01)
A correction to what `execute_device_action` says about a wrong action id.

- **Indigo does not always stay silent about one.** Measured on Timers and Pesters: sent without waiting, an action id the plugin does not have returns nothing and does nothing, but sent waiting for the result, which is how `execute_device_action` sends it, Indigo raises an error and the plugin logs an Error line. The refusal, the tool's description and the code notes said Indigo never raises. They now say what it really does. Claude Bridge still refuses the call before it reaches Indigo, so nothing changes in use.

Still 74 tools, 33 of them read-only.

### 3.11.0 (2026-12-01)
A new tool, `list_plugin_actions`, shows what `execute_device_action` can call before you call it.

- **It reads the plugin's own Actions.xml.** Indigo has no way to list a plugin's actions, and a wrong action id, or a device action sent without its device, does nothing and reports no error. The tool lists each action's id and name, whether it needs a device and which device types it is for, whether it is hidden from the client's menus, and the fields it takes, with each field's type, label, default and, for a fixed menu, its choices. A menu filled at run time names where its choices come from, and a field the plugin fills in itself is marked hidden.
- **Give it a device and it lists only what fits.** With `device_id` it finds the owning plugin and keeps the actions whose device filter matches that device's type. A filter it cannot judge from the device, such as an Indigo device class, is listed and marked unknown rather than dropped.
- **It accepts a plugin's name as well as its bundle id**, refuses a name that matches more than one plugin, and says when the plugin is not running, since `execute_device_action` would then refuse.
- **A hidden action with no dialog is not reported as taking nothing.** Hidden actions are called from code and often read props that their XML never declares, so the reply says to check the plugin's own documentation.

Now 74 tools, 33 of them read-only.

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
