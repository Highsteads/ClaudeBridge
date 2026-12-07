# Claude Bridge for Indigo

**Ask Claude about your Indigo house in plain English, and have it check, switch and fix things for you.**

**Version:** 3.12.2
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

### 3.12.2 (2026-12-07)
The confirm step now holds what it said it held. A full review of 3.12.1 found ways round it, and this release closes them. If you rely on the step, update.

- **A loosely named lock no longer slips past.** The step looked a device up more strictly than the tool that then acted on it, and read "I cannot find that" as "nothing to confirm". So a lock asked for by part of its name ("front door" for *Front Door Lock*), or by an id written as `123.0`, was unlocked on the first request. The step and the tool now find the target the same way, once, and a target the step cannot find is refused before anything runs. The same fault let an action group, trigger or schedule through when its id was written oddly or its name differed in case.
- **More routes are held.** `fire_indigo_event` waits when a Claude Event trigger it would run acts on a protected device or runs a script. `all_devices` waits when it would switch one. `execute_device_action` waits when the values it sends carry the id of a protected device, where before only the device it was aimed at was checked.
- **`device_control` needs an admin key for a lock.** It could switch a lock on, off or over with a read-write key, although `lock_control` needs admin. It now needs admin for a lock too, whether or not the confirm step is switched on. A read-write key can still reach a lock through `all_devices` or an automation whose steps act on it, and those are held only while the confirm step is on.
- **When the step cannot tell, it waits.** An error while finding the target, an automation record it cannot make sense of, or a database file it cannot read now holds the call. Before, some of these let it through.
- **The reply shows what will run.** It names the exact device or automation and, for an automation, what its steps act on. The confirmed call then runs on that same object, where before a name was looked up a second time.
- **Tokens.** A refused confirm is written to the change log and the event log, without its token. A confirm stopped by the rate limit keeps its token. A token still expires after two minutes if the Mac sleeps in between. `change_log` can be filtered for calls that are waiting.
- **Other plugins' tools can ask for the step.** A tool another plugin supplies can set `"confirm": true` in its manifest and is then held whenever the step is switched on. One that does not ask is not held, and the security page now says so.
- **The security page says plainly what the step does not cover**: the three admin tools that run code, a change that makes one of your triggers fire, and a copy of a protected device. The step guards against a mistaken or planted request. It is not a lock on an admin key.

Still 75 tools, 34 of them read-only.

### 3.12.1 (2026-12-01)
*Also confirm these devices* is now a list of your devices to pick from, where 3.12.0 asked you to type device ids into a box too narrow to show more than two of them. A list typed into 3.12.0 is carried over at start-up, already selected. Nothing else changes.

Still 75 tools, 34 of them read-only.

### 3.12.0 (2026-12-01)
A confirm step for doors and locks, and search that says when it has found nothing.

- **Doors and locks wait for Claude to confirm.** Switching or locking a lock, a garage or door controller, or any device in the new *Also confirm these devices* setting does nothing on the first request. So does running an action group, trigger or schedule that acts on one of them, runs a script, or cannot be read. Claude gets a one-time token and the instruction to send it back only if you asked for that action yourself, then calls the new `confirm` tool and the action runs. You are not asked anything, and it takes well under a second. It guards against Claude acting on an instruction it read in a variable, a description, a log line or a web page. The token works once, for the same key, for two minutes, and the confirmed call is checked again as itself. Indigo 2026.1's own MCP server works the same way. Python and scripts that Claude runs directly are not covered.
- **Search says when it has found nothing.** A result that shares only some of the words you searched for is marked `partial_match`, and when every result is like that, or there are none, the reply says `no_match` and tells Claude these are near misses, not answers. Before, "kitchen lamp" listed every kitchen device as if each were a match. Searches for devices in a particular state are unchanged.

Now 75 tools, 34 of them read-only.

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
