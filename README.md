# Claude Bridge for Indigo

**Ask Claude about your Indigo house in plain English, and have it check, switch and fix things for you.**

**Version:** 3.16.0
| **Author:** CliveS & Claude | **Needs:** Indigo 2023.2 or later, Claude Code and a paid Claude account

**[Read the full guide](https://highsteads.github.io/ClaudeBridge/)** — setting up, what everything means, and what to do when something goes wrong.

---

## What it does

This plugin lets [Claude](https://www.anthropic.com/claude), Anthropic's AI assistant, see and control your [Indigo](https://www.indigodomo.com) system from an ordinary conversation. You ask "which lights are on?", "turn the fan on for ten minutes" or "why didn't the bathroom light go off last night?", and Claude looks at the real state of your house, does what you asked, and reads the result back to check it worked. It gives Claude **74 tools** to do that with.

- **Answers questions about your house** from the live state of every device, variable, trigger, schedule and action group, and from the event log, including entries older than the Indigo window shows.
- **Controls your devices** — on, off, brightness, colour, thermostats, fans, sprinklers and locks — by name, and can switch something on for a set time and off again.
- **Writes and fixes scripts and plugins with you**, saving a backup of a script before every change, then running it and reading the event log to see whether it worked.
- **Finds what depends on what**, so you know which triggers, schedules and action groups use a device or variable before you change or delete it.
- **Tells you what switches a device and when**, and, for each time it changed in the last fortnight, what most likely did it, or that it cannot tell.
- **Checks the health of the system** — devices in error, low batteries, devices that have gone quiet, plugins with an update waiting.
- **Keeps a record of every change** made through it, which you can print from the Plugins menu.
- **Keeps each client to what you allow.** Every tool is marked read, write or admin, deleting needs a setting you switch on, and you can give a phone a read-only key.

Everything goes through Indigo's own web server, behind the access key Indigo already uses, so nothing new is opened on your network. The plugin needs no API key and no extra Python packages.

## What it works with

| You need | Notes |
|---|---|
| **Indigo 2023.2 or later** | I develop and test it on Indigo 2025.2. |
| **[Claude Code](https://claude.ai/download)** | Anthropic's app for working with Claude on a Mac, on the Mac that runs Indigo. The plugin sets it up for you. The Mac needs the `python3` command too, and macOS offers to install it if it is missing. The Claude desktop app can connect too — the guide shows how. |
| **A paid Claude account** | Claude Code needs one, usually a Claude Pro or Max subscription from [claude.ai](https://claude.ai). If you already have one, there is nothing more to pay. |

Other plugins can add tools of their own to Claude Bridge — my [Dashboards](https://github.com/Highsteads/Dashboards) plugin does, for example.

## Installing

1. Go to the [Releases page](https://github.com/Highsteads/ClaudeBridge/releases/latest) and download `Claude.Bridge.indigoPlugin.zip`
2. Unzip the downloaded file — you will get `Claude Bridge.indigoPlugin`
3. Double-click `Claude Bridge.indigoPlugin` — Indigo will install it automatically

## Setting it up

1. When Indigo asks whether to enable the plugin, say yes. The plugin creates a **Claude Bridge** device, and sets Claude Code up to use it.
2. Check the Indigo Event Log says **Claude Code integration configured**. If it says **No bearer token available** instead, Indigo has no access key yet, and the [Getting started](https://highsteads.github.io/ClaudeBridge/getting-started.html) page shows how to make one.
3. Quit Claude Code and start it again, in your home folder or any folder inside it. For a folder anywhere else, such as Indigo's own, the guide has [one more line to type](https://highsteads.github.io/ClaudeBridge/getting-started.html#setting-claude-code-up-by-hand). Type `/mcp`, and check **indigo-mcp** is listed as connected. Then ask it "which lights are on?"

The [full guide](https://highsteads.github.io/ClaudeBridge/) goes through each step, explains every setting and menu item, and covers what to do if something does not work.

## What's new

The three most recent releases, word for word. Every release before these is in
**[the version history](https://highsteads.github.io/ClaudeBridge/changelog.html)**.

### 3.16.0 (2026-12-22)

The last part of the error check: the answer to "what switched it?" now reaches through scripts, webhooks tell you when they can never fire, setting up looks after itself, and every page of the guide has been read against the plugin.

**What switched it?**
- **The automation behind a script.** Many houses switch lights from Python scripts, and the log then names only the script. Claude Bridge now works out which trigger, schedule or button ran it, from when each was due and from the lines the script writes. In a week of one real house it named the right one in 451 of 661 changes, against 124 before. Where several run the same script and nothing tells them apart it lists them and says so.
- **What another plugin says it did.** A plugin that writes "turned off Porch Lamp" or "Porch Lamp -> 30%" in the log is now named as the cause. One that only passes on the news, such as a notification, is not. A plugin that runs your scripts is named together with the script that wrote the line.
- **Only looking is not a cause.** A script, or a piece of code Claude Bridge ran, that reads a device and never switches it is no longer blamed.
- **`who_controls` sees more.** All Off and All Lights steps, tiles on control pages and buttons that work through a script are listed, and one automation is never counted twice.
- **`find_automation_references`** says when an id does not exist at all, and now searches the settings of other devices and plugins, and the text on control pages.
- **Schedules in words.** `list_schedules` and `get_automation` say "at sunset, on weekdays" with the days and dates, and a condition shows what its device or variable holds now.

**Webhooks**
- **One that can never fire is refused**, and the reply names the states the device does have. Those you have already saved are checked as well: `webhook_list`, the menu item that prints them and the start of the plugin say which cannot fire as things are, and why.
- **A name that turns private is waited for.** While the internet is down a router may answer for every name with its own address. The message is now held until the name is right again, also when the plugin has restarted since the webhook was made.
- **The allow-list is checked as you save it.** An entry with `https://`, a port or a path in it never matched anything, and Configure now says what to write.
- **A webhook on any change** is now sent for a rename and for a device's error state as well.
- **Clear All Event Webhook Subscriptions asks first.**
- **The example receiver** answers only when it has dealt with a message, so nothing is lost while Pushover cannot be reached. If you run a copy of it, take the new one.
- **Claude Events.** `fire_indigo_event` names each trigger it asked to run and any that failed (`triggers_matched`, `triggers_asked` and `triggers_failed`, in place of `triggers_fired`). Before Indigo 2025.1 a trigger cannot be told which event was sent, so with more than one Claude Event trigger switched on nothing is run, and the reply says so.

**Setting up**
- **Restart each Claude client once after this update.** `indigo_mcp_proxy.py`, the small program that joins Claude to Indigo, now carries a version, and `server_info` and the health page name any client still running an old copy, with the step that cures it. A copy you put on another Mac has to be copied again.
- **`scopes.json` that goes missing** no longer gives every key full access at the next start. Keys can only read until the file is back, or until you choose the new menu item, Stop Using scopes.json.
- **The example key from the guide is an error in the Event Log.** If your `secrets.json` still holds it, anyone who has read the guide knows it. A Claude that signs in with it already goes on working, and no new one is set up with it. Step 3 of Getting started shows how to make your own.
- **Your own `.mcp.json` is left as you had it.** Take Claude Bridge's entry out and it stays out. If the whole file has gone, as on a new Mac, the entry is put in again. If you had taken it out before this update it comes back once, at the first start.
- **A quieter start.** Fewer lines in the Event Log when all is well.

**Smaller things**
- **A delete says whether it was seen to happen.** `confirmed` is false when Indigo still lists the thing a second later, or when Claude Bridge could not look. The first used to be reported as a failure, though Indigo may only be slow.
- **Unused variables.** `audit` no longer lists one that a message, another variable's value, or a device's or plugin's settings names.
- **`control_pages`** gives a button's level as `brightness_percent`, as `get_automation` does.
- **The guide** was read against the plugin page by page, and says what each Mac needs before Claude can reach Indigo.

**Plugins that give Claude tools**
- A tool whose arguments hold a rule that nothing could meet is left out, and the Event Log names it and says why. Before, it was offered and every call to it failed. The plugin's other tools are offered as usual.

There are 74 tools: 33 read, 20 write, 21 admin.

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

## Acknowledgements

Claude Bridge started from the code and ideas in [Indigo MCP Server](https://github.com/mlamoure/indigo-mcp-server) by **mlamoure**, and I would not have got going without it, so thank you. Nearly all of it has been rebuilt since and a lot more added, but some of the original code is still here. That part is © 2025-2026 Michael Lamoureux, under the [MIT licence](https://github.com/mlamoure/indigo-mcp-server/blob/main/LICENSE).

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
