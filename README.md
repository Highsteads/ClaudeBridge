# Claude Bridge for Indigo

**Ask Claude about your Indigo house in plain English, and have it check, switch and fix things for you.**

**Version:** 3.14.1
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

### 3.14.1 (2026-12-22)
The first part of a full error check: the faults that could do harm in a house, and the places where a password could still show.

**Switching things**
- **Half an emoji can no longer hang Indigo.** Text cut through the middle of an emoji stopped the plugin dead and left Indigo's web server hanging until it was restarted. The fault is Indigo's own (seen on 2026.1). Claude Bridge now refuses such text before Indigo sees any of it.
- **A name switches only the device it names.** Part of a word was enough, so "Socket 1 Pump" could switch Socket 12 Pump. Every word must now be a whole word of one device's name, with its number beside it, and no other device may come close. Anything less is refused, with the nearest names and their ids. A name that two things share is refused too.
- **"On for half a second" no longer leaves a device on.** Indigo works in whole seconds and took 0.5 as no limit at all. Part of a second is now refused. So is turning a trigger or schedule off for a while when it is already off, because Indigo would have switched it on at the end.
- **A command that would go nowhere is refused.** A change of level, colour, mode, speed or zone, or an action, sent to a disabled device or to one whose plugin is stopped was usually reported as done.
- **More changes are read back.** After a change of level, mode, speed, colour or sprinkler zone, or of whether a trigger or schedule is on, Claude Bridge looks again and the reply says whether the change was seen.
- **An earlier timer is mentioned.** If Claude Bridge set a timer that has yet to run out, a later command to that device says when it will act and how to cancel it.

**Deleting and copying**
- **Deleting a copy leaves the original alone.** On a real Indigo server, deleting a device also deletes the devices grouped with it, and a copy joins its original's group. `delete_device` now deletes only the device it is given, and `duplicate` takes the copy out of the group.
- **You see what goes with it first.** `delete_device`, `rename_device` and `enable_device` take an exact name as well as an id. Before you confirm a delete, the reply names the triggers, schedules and action groups that would go or lose a step. A device folder is not deleted with its devices when one of them is grouped with a device outside it. A delete that Indigo did not carry out is reported as a failure.

**The confirm step**
- **It looks behind virtual devices.** Switching one of Indigo's own virtual devices can run an action group or a script, or switch a group of devices. That now asks first when what is behind it would have.
- **It finds a device's id inside text.** One in a list, in JSON text or used as the name of a setting is now seen. Quoting a lock's state in a message holds nothing.

**Passwords**
- **One rule hides credentials everywhere.** Door codes in an automation's steps, HomeKit pairing codes, a login inside a web address and passwords under unusual names could still show in a reply, a device's history, the event log, the change log or a webhook. All of them now go through the same rule. Entries already in the change log are left as they were, so a code recorded before this version is still in that file.
- **A setting that cannot be read is named.** If `IndigoSecrets.py` works out a password when it runs, Claude Bridge cannot know the result, and the event log says once which setting that is.

**Webhooks**
- **A message survives an outage.** One that could not be delivered was dropped after a few seconds, and a receiver that was away for a while was switched off for good. It is now held and tried again for up to a day, and the webhook comes back by itself within a quarter of an hour, or at the next message. `webhook_list` says in words how each one is doing.

**Setting up**
- **Claude Code is given this Mac's own address.** With a Reflector set up, the connection was written with the Reflector's address, so Claude went out over the internet to reach the Mac it was running on. An entry you have pointed somewhere else yourself is left alone.
- **Print MCP Client Connection Information** shows only addresses that can work, and says when to use each.

**Scripts**
- **A folder in a script's name is obeyed.** Only *Python Scripts* and *Scripts* are taken.
- **Backups last longer.** Every backup from the last 30 days is kept, as well as the newest five of each script, and Claude can read them. Saving a script that has not changed makes no backup.
- **Printing has a limit.** About a million characters of what a script prints are kept, and the reply says how much there was.
- **Claude can no longer click Stop Server** or anything in the Apple menu.

Still 75 tools: 34 read, 20 write, 21 admin. A client must reconnect to see the new wording.

### 3.14.0 (2026-12-17)
- **Another plugin's tool can ask for an admin key.** A plugin that gives Claude its own tools could only ask for a read or a write key. With `"admin": true` in its manifest a tool is now offered to, and run for, an admin key alone, whether it reads or writes. Tools that do not ask are as they were. See [Letting your plugin add tools](https://highsteads.github.io/ClaudeBridge/providers.html).
- **A plugin's tools can only be run as tools.** `execute_device_action` could run the hidden action behind another plugin's tools directly, which went round the confirm step those tools ask for. It now refuses that action and names the tools to call instead.

### 3.13.2 (2026-12-13)
- **Webhooks no longer send infinity.** A device state holding infinity or "not a number" went into the webhook body as a word JSON does not have, so a receiver could refuse the whole event. Those values are now sent as empty (`null`).
- **A reading stuck at "not a number" no longer fires a webhook on every update.** It counted as changed each time, because such a value never equals itself.

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
