# Claude Bridge for Indigo

**Ask Claude about your Indigo house in plain English, and have it check, switch and fix things for you.**

**Version:** 3.12.11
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

### 3.12.11 (2026-12-07)
Found by running 3.12.10 on a real Indigo 2025.2 server, where everything else tried passed.

- **Indigo's own sunrise and sunset schedules get a true answer.** `get_automation` on `_internal_sunrise_` or `_internal_sunset_` said the schedule was "not found in the database file (a very recent creation may not be flushed yet)". Indigo keeps those two in memory and never writes them to the file, so the reply now says that, and that they have no steps or conditions to read.

Still 75 tools: 34 read, 20 write, 21 admin.

### 3.12.10 (2026-12-07)
Wording only, from the audit of 3.12.9, and a mend to the tests. No filter is allowed or refused differently: 62,107 patterns were checked against 3.12.9 and every one got the same answer.

- **A refused filter names its real cause.** A pattern such as `^(\d+\.){3}\d+ .*kitchen.*light` was told its group was at fault when the row of `.*` after it was. A row of alternatives such as `(a|a|a)(a|a|a)...` was told it had too many repeats, and nine emoji written as `(a|b|c...)` were told about a class. Each now gets a message of its own.
- **The tests pass on GitHub again.** The run for 3.12.9 failed 14 tests there and none here, because GitHub had a newer pytest that undoes a patch on the stand-in `indigo` by deleting it. The stand-in now survives that, and a guard test does the same delete by hand. The plugin itself was not at fault.

Still 75 tools: 34 read, 20 write, 21 admin.

### 3.12.9 (2026-12-07)
One mend to the pattern check, from the audit of 3.12.8. This is the release that carries 3.12.4 to 3.12.8, none of which went out by itself.

- **The pattern check counts what each character test costs.** 3.12.8 counted every test as one step, but a class listing many characters beyond U+FFFF is tested one member at a time, and one such pattern took nearly a second. A class may now list at most 8 characters or ranges beyond U+FFFF, and a fixed repeat such as `[a-z]{66}` is charged for the characters it has to test. The slowest of 107,247 allowed patterns tried took 15.2 ms. That is a search and not a proof.
- **A refused number pattern says why.** `^\d+(\.\d+)?$` is still refused, because it puts a repeat of varying length inside an optional group. The message now says so and suggests `^-?[\d.]+$` or the `gt`, `gte`, `lt`, `lte` and `eq` operators.

Still 75 tools: 34 read, 20 write, 21 admin.

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
