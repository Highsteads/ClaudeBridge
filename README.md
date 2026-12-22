# Claude Bridge for Indigo

**Ask Claude about your Indigo house in plain English, and have it check, switch and fix things for you.**

**Version:** 3.15.0
| **Author:** CliveS & Claude | **Needs:** Indigo 2023.2 or later, Claude Code and a paid Claude account

**[Read the full guide](https://highsteads.github.io/ClaudeBridge/)** — setting up, what everything means, and what to do when something goes wrong.

---

## What it does

This plugin lets [Claude](https://www.anthropic.com/claude), Anthropic's AI assistant, see and control your [Indigo](https://www.indigodomo.com) system from an ordinary conversation. You ask "which lights are on?", "turn the fan on for ten minutes" or "why didn't the bathroom light go off last night?", and Claude looks at the real state of your house, does what you asked, and reads the result back to check it worked. It gives Claude **74 tools** to do that with.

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

### 3.15.0 (2026-12-22)
The third part of the error check, and the first new features to come out of it. The rule for commands is now the same everywhere: the reply says what was asked, what the thing read before and after, and whether it was seen to change.

**Commands that tell the truth**
- **Every command is read back.** Devices, thermostats, blinds, fans, sprinklers, locks, triggers, schedules and variables all answer in the same shape. "Sent, but not seen to change" is said as that, never as done.
- **Editing an automation** fails plainly when Indigo kept the old values, and names the part that did not take. A blank name is refused. A trigger cannot be pointed at a state its device does not have, and the reply lists the states it does have.
- **Lamps and sprinklers.** A lamp's white level or colour temperature can be set by itself. Running a sprinkler without giving minutes repeats its last schedule, as Indigo does, and the reply says which zones that is. Pausing one that is not running says so.
- **Locks.** `lock_control` refuses a device that cannot be a lock, such as a dimmer or a sensor. It used to send the command and call that done.
- **Thermostats in Fahrenheit** that read cold, or have never reported, no longer refuse ordinary temperatures.
- **Pushover's sound is yours to choose.** Claude Bridge used to ask for "vibrate" every time. It now uses the sound set in Configure under Notifications, and the Pushover plugin's own when that is blank. **To keep what you had, type vibrate there.**

**What switched it?**
- **At the switch itself.** Indigo logs every command its Z-Wave, INSTEON and X10 interfaces send. So when a device reports a change and nothing was sent to it before, the answer now says that it was changed at the device: its own switch, its own timer, or a controller it listens to. In a week of one real house that was right every time, 134 changes in all.
- **One tool in place of two.** `explain_device_changes` lists every change, and now takes a single one in depth as well, picked by `around_time` or `occurrence`. `investigate_event` is gone, and a call to it says where it went.

**Finding things**
- **`list_devices` can be asked for just what you want**: a list of ids, part of a name, a folder by its name, a plugin by its name, and only the fields you need, one plugin setting included. A filter on a state that nothing has says so, and gives any names like it. A plugin that is not installed is refused, where it used to give an empty list.
- **Search results are shorter**, with `detail=full` for the rest, and a search for "door" no longer finds a contact sensor whose name has no door in it.
- **Blank is not a value.** A state that is blank no longer passes a filter such as "not on". The same goes for a webhook's condition, those you have already made included: "not equal" no longer fires when a state goes blank, and does when it comes back with another value.
- **Folders by name.** Moving things and creating variables take a folder's name as well as its id, and check it before anything is made.

**Longer jobs**
- **Python runs and scripts** answer after 3 seconds with a job to collect, and the result can be collected more than once. What a run changes in the plugin (its search path, its output, its working folder) is put back afterwards, and the reply says what.
- **A script saved with a mistake in it** is still saved, and the reply gives the line. One with nothing in it is refused, as is an email or a notification with no text.
- **Tasks.** A client that knows the newest MCP rules can follow a long run as a task.

**Clearer to the assistant**
- **A short guide on connecting.** Claude Bridge now tells an assistant how it is best used when it connects.
- **A wrong argument** is answered in words the assistant can act on, and nothing is run. An id with a fraction is refused, never rounded down to a different device.
- **Fresh answers.** A folder renamed or a trigger switched off in the Indigo client shows in the next answer. Something Indigo cannot read is named as that, in place of "does not exist".
- **Smaller replies.** The same answers take nearly a fifth less room.

**Keys and passwords**
- **A limited key sees only the tools it may call.** A read or write key no longer sees the value of a variable whose name reads as a password, nor a credential in an automation's reply.
- **Ask me each time.** A new setting, off by default, makes Claude Code put every held action in front of you and wait for your click, even one you have told it to always allow. Other clients take no notice of it yet.
- **Door, lock and alarm codes** that a plugin keeps in a device's states are hidden too, there and in the history. The number of a slot is not.
- **The change log keeps the old value** of a variable that was changed or deleted (never a password), so it can be made again.

**Seeing it**
- **The tool explorer page** (`/explorer` under Claude Bridge's address) has a search box, a mark for what each tool may do, and fits a phone.

There are 74 tools now: 33 read, 20 write, 21 admin. A client must reconnect to see the new wording.

### 3.14.2 (2026-12-22)
The second part of the error check: the answers that could mislead. The rule throughout is that a check which could not look says so, and never answers "none".

**What switched that light?**
- **The cause fits the change.** `explain_device_changes` and `investigate_event` now work the same way, and go by what an automation does and not by its name. One that only switches off is no longer blamed for an "on". On 63 made-up houses with a known answer it named the right cause 37 times, said it could not tell 26 times and was never wrong. The version before was wrong in 14 of them.
- **Scripts that open other scripts.** An automation whose own few lines open and run a script file is now tied to what that file does. A script that only mentions the device is blamed for ten seconds after it ran, and after that is given only as a possibility.
- **It finds the change in the first place.** A light or a door that changed only once was missed, and so were doors, locks, set points and modes. It now reads the event log and the stored history together, so a change that left no line in the log is found too, and it says how far back it looked.
- **A run that had nothing to do is not blamed.** If the lamp was already off when the bedtime automation ran, bedtime is not the cause of what happened a minute later. The same goes for one that sets 50% when the lamp went to 80%.
- **It says when it cannot tell.** Automations hidden from the event log are named as possible causes, in place of "likely manual". If Claude Bridge did it, the answer says that and when. Where a script's own line in the log is the only clue, it lists the automations that run a script naming the device.

**The house at a glance**
- **`home_status` says what it checked.** "All 6 door and window sensors read shut", not "all secure" from sensors that were off or out of reach. Alarms that are going off come first. A sensor called "... Water Sensor" now counts as a leak sensor, unless its name says it is for hot water, rain, a pool or a tank.
- **Lights that are switches.** `lights_on` held only dimmers. A switch with a word for a light in its name now counts as well, and the reply says how many other switches are on.
- **Doors that read backwards.** A garage or gate device that knows whether it is open wins over its own contacts. For a contact that reads "on" when shut there is a new setting, **Sensors that read "on" when shut**.
- **Heating, energy and size.** Heating is read from Indigo's own "is it calling for heat". A thermostat that does not say is judged by its set point against the room, and the reply says that is what was done. One that is disabled is named. Temperatures carry no guessed unit, and old energy figures say when they date from. The list of every device comes only when asked for, with `include_devices=true`.

**Looking back**
- **Any window you like.** `device_history`, `variable_history` and `energy_history` take `after` and `before`. When nothing changed in between, the reply gives the value beforehand and since when.
- **Right figures.** The highest and lowest of numbers stored as text are now right (100 is above 9.5), a blank reading no longer loses an average, and a switch that has been on for weeks shows as on.
- **Replies that fit.** Asking for named states gives a compact table. A long reply gives the newest part and what to ask for next, and following that reaches every row.

**The event log and the audits**
- **`query_event_log` is shorter and stricter.** Each entry is one line of text, "-10m" and "-2h" work as times, and a time in the future is refused. A log file that is missing or cannot be read is named. Anything of yours that read the old fields must change.
- **The audits find what they look for.** Unused variables always came back as none, and a battery at 0% was left out. Numbers in scripts that might be the id of something deleted are listed apart from the certain ones.
- **`system_health` and `server_info`** say a figure could not be read, where they used to say 0.

**Plugins**
- **`restart_plugin` tells you how it went.** One short line when all is well. If the plugin died, was still closing down or crashed and came back, it says so, with the plugin's own error.
- **Plugins by the name you use.** The plugin tools take a plugin's name as well as its id, and an unclear one is refused. `list_plugins` names those that are switched on and not running, and those that need a restart to load the version on disk.
- **`check_plugin_updates`** says which plugins it could not check, where it used to say there were no updates.
- **`plugin_check` is right more often.** It reads the code itself, allows an underscore in a state id, gives the line of a script fault in a page, and finds missing or half-gone libraries.
- **The event log names the settings** sent with a plugin's action and never their values.
- **Two leaks closed.** A plugin's own start-up error could show a read-only key a password it had printed, and a door code held in a lock's display text could show in what changed. Both are now hidden.
- **Two long reports are short.** The check for updates and the search for left-over plugin data each ran to 17,000 characters to say that all was well.

**Alerts by webhook**
- **The example Pushover relay passes a failure back.** It answered "delivered" even when Pushover could not be reached, so an alert sent during an outage was lost. It now says what became of each message, and Claude Bridge holds the ones that were not taken. If you run a copy of `examples/webhook_pushover_relay.py`, replace it. The security page has a new part on what a receiver of your own should answer.

Still 75 tools: 34 read, 20 write, 21 admin. A client must reconnect to see the new wording.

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

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
