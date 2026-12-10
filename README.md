# Claude Bridge for Indigo

**Ask Claude about your Indigo house in plain English, and have it check, switch and fix things for you.**

**Version:** 3.13.0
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

### 3.13.0 (2026-12-10)
Five things that other Indigo AI tools offered and Claude Bridge did not.

- **Copy a trigger.** `duplicate` now copies triggers as well as devices, schedules and action groups. A copied trigger or schedule is switched off the moment it is made, and the reply reads that back, so the copy does not run alongside its original. If the server will not switch it off, the reply says so and gives the copy's id. A trigger copy watches the same event until `update_automation` points it somewhere else.
- **A copy that reaches a door asks first.** `duplicate` now goes through the confirm step. Copying a trigger, schedule or action group that would be held if it ran (because it reaches a lock, a door or a device on your list) is held, and so is copying a held device, because the copy has a new id that is not on your list. It was listed as not covered before.
- **File schedules and action groups.** `move_to_folder` now moves schedules and action groups too, refuses a folder of another kind, and reads the folder back. Triggers, schedules and action groups can be named by their exact name in `duplicate` and `move_to_folder`; a name two of them share is refused with both ids.
- **Search triggers, schedules and control pages.** `search_entities` takes `trigger`, `schedule` and `control_page` in `entity_types` and finds them by name and description, read from Indigo for each search and never cached, so a rename shows at once. A search that does not ask for them works as before.
- **Device history by the hour or the day.** `device_history` takes `bucket_minutes` (5 minutes up to a day, lined up with the clock; at most 500 buckets and 1,500 figures a reply) and gives, for up to six columns, the average, lowest, highest and last value in each bucket, and how many times it was written. The average is weighted by how long each value was held, and for an on/off column it is the share of the time it was on. Time before a column's first known value, or under a value that is not a number, counts as unknown, not guessed. A text state whose every value is a number is read as a number. `list_columns` (or `columns="?"`) lists a device's columns and their kind without reading any rows. Both work the same way on SQLite and PostgreSQL, and read only by row number, as the other history reads do.

Still 75 tools: 34 read, 20 write, 21 admin. A client must reconnect to see the new arguments.

### 3.12.13 (2026-12-07)
Found by driving another plugin, Simon's Majordomo, through Claude Bridge on a real Indigo 2025.2 server.

- **A list in a plugin's answer comes back as a list.** `execute_device_action` turned every list inside a plugin's reply into Indigo's printed text (`automations : (list)`, `Item : (dict)` and so on), because Indigo's own list type is not a Python list. Claude now gets a proper list, at any depth, as `raw_server_request` already did.
- **A long value is not sent back in full.** A value of more than 200 characters given to an action, such as a 250 KB automation, came back whole in the reply and went into the Event Log whole, as one line. Both now show its start and its length. The plugin still gets all of it.
- **The reply points at the plugin's answer.** When a plugin returns something, the note now says its answer is in `plugin_returned`, instead of saying a plugin action reports success "not by returning a value".
- **A password inside a value stays out of the Event Log.** The log line for an action hid a value whose own name says password, key or PIN, but not one held inside it, such as a `password` inside a group of settings or an `apiKey` inside JSON text. Those are now hidden too, the same way the device and settings tools hide them.

Still 75 tools: 34 read, 20 write, 21 admin.

### 3.12.12 (2026-12-07)
- **A count of tokens is shown.** A device state or setting whose name says token was always hidden as `********`, so the Octopus Happy Hour token count on the Battery Manager (`happyHourTokens`, 4) and its `happyHourTokensRequired` setting could not be read. A token used as a password is a long string of letters and numbers, and a count is a number, so a value whose name says token and nothing else of a credential is now shown when it holds a number or text of one to four digits. `accessToken`, `apiToken`, a token named with another credential word (`pinToken`, `bearerToken`, `tokenSecret`), and any field the plugin marks `secure` stay hidden.

Still 75 tools: 34 read, 20 write, 21 admin.

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
