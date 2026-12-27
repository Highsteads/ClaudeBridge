---
title: Version history
nav_order: 10
---

# Version history

Every release, newest first. The three most recent also appear under **What's new** in the
[README](https://github.com/Highsteads/ClaudeBridge#whats-new). This page is the whole record.

The entries name the tools each release changed. The [Tool reference](tools.md) says what each tool does, and [Upgrading to 3.0](upgrading-to-3.md) lists the tool names that 3.0 replaced.

### 3.16.1 (2026-12-27)

The licence is now inside the plugin you download, not only on the GitHub page. It carries the copyright line of Michael Lamoureux, whose Indigo MCP Server this plugin started from, as it should have from the beginning. Nothing else has changed, so there is no need to hurry over this one.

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
- **A message survives an outage.** One that could not be delivered was dropped after a few seconds, and a receiver that was away for a while was switched off for good. It is now held and tried again for up to a day, and the webhook comes back by itself within a quarter of an hour, or at the next message. A plugin restart loses what is waiting, and the Event Log says how many. `webhook_list` says in words how each one is doing.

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

### 3.13.1 (2026-12-12)
- **Every rule comparison has a name.** `get_automation` read a device-state rule's "is equal to" as `unknown (code 2)` and called "is less than" a `numeric comparison against value`. Device-state and variable rules now name all six comparisons: is true, is false, is equal to, is not equal to, is greater than and is less than. Only true, false and (for a device) less than have been seen in a real database, so the other names say "(unverified)". The code number is still given beside each name.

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

### 3.12.8 (2026-12-07)
The pattern check on `state_filter` rebuilt, with the mends the audit of 3.12.7 asked for. It was not released by itself and went out with 3.12.9.

- **The pattern check now allows only what it can cost.** Three audits running found a pattern that passed the check and then took seconds, each time through a construct the check did not know about. It now reads Python's own parse of the pattern, allows a short list of constructs and refuses everything else by name. A pattern may use plain characters, classes such as `[a-z]` and `\d`, the dot, anchors, groups, `|` and repeats, up to 100 characters. One `.*` in the middle is fine and two are not. Lookahead, lookbehind, back-references, conditionals, atomic groups and possessive repeats are refused, and so is a repeat of something that can match nothing.
- **More everyday patterns pass than in 3.12.7**: `^\w+ \w+ \w+$`, a MAC address and a dotted IP address among them.
- **`confirm` is no longer advertised as read-only**, so the proxy never sends it twice. In 3.12.7 a dropped connection could resend it, and the caller was told the token had been used for an action that had in fact run.
- **A reply cut off part way** to a call that changes something now says the call may or may not have run.
- **A webhook URL pasted with a space or newline on the end is trimmed**, where 3.12.7 refused it. A masked URL in the log keeps its host name readable.

Still 75 tools: 34 read, 20 write, 21 admin.

### 3.12.7 (2026-12-07)
The mends the audit of 3.12.6 asked for. It was not released by itself and went out with 3.12.9.

- **The pattern check on `state_filter` is tighter again.** 3.12.6 could still be beaten by a pattern under `(?i)` or inside a flag group such as `(?i:…)`, or one followed by a letter beyond Latin-1, and such a pattern could take seconds on one value. A repeat is now counted in full unless the check can prove that nothing matches both it and what follows. The cost is that a few harmless patterns are refused under `(?i)`, an IP address pattern among them. Everyday filters such as `(?i)motion`, `.*door.*` and `Bed(room)? \d` work as before.
- **The proxy no longer resends a tool call that changes something.** After a dropped connection it used to send the call again, which could send a device command twice. A call now goes out once, on a fresh connection, and if the connection drops afterwards the reply says the call may or may not have run. A read-only tool may still be asked again.
- **A dotfile that is a link stays a link.** Client set-up in 3.12.6 would have replaced a linked `~/.mcp.json` or `~/.claude/settings.json` with a plain file. It now follows the link and writes the real file.
- **A webhook URL can no longer reach the log through an error.** A URL with a space or control character is refused when the webhook is created, and every delivery error has the URL masked before it is logged or stored.
- **A webhook saved with a long dwell keeps working.** 3.12.6 would have skipped a stored webhook whose dwell was over the new seven-day limit. The limit now applies to new webhooks only, and `webhook_list` marks the old one.
- **The tests cannot read a live install by accident.** One test still read the house's database without the switch. A test that opens a file under the Indigo folder without `CLAUDEBRIDGE_LIVE_TESTS=1` now fails, as long as it does so in the test process itself.

Still 75 tools, 34 of them read-only.

### 3.12.6 (2026-12-07)
Last numbered batch from the December review: webhooks, other plugins' tools, the proxy, client set-up and start-up, with the mends the audit of 3.12.5 asked for. It was not released by itself and went out with 3.12.9.

- **An error in a thread a script starts comes back in the reply.** 3.12.5 returned what such a thread printed but lost its traceback. A thread pool kept between runs now sends each run's output to that run, and a pool task's output follows the run that handed it over.
- **The pattern check on `state_filter` is tighter.** 3.12.4 refused nested repeats, but a row of repeats could still take seconds on one value. A pattern may not chain repeats of varying length whose possible lengths multiply past 500, so one `.*` in the middle is fine and two are refused: `.*door.*` works, `.*kitchen.*light` does not. A saved webhook that uses a refused pattern is flagged when it loads.
- **Webhooks.** A webhook's URL is shown in full only in the reply that creates it, and by scheme and host everywhere else. What a webhook sends is checked for credentials first. A dwell condition looks at the device again before it sends. Deleting a device or variable switches off the webhooks that watched it. `webhook_create` says in plain words why it refused, and refuses conditions that can never fire.
- **Deleting a variable says what goes with it**, as deleting a device does since 3.12.5: the refusal names the triggers watching it and the reply lists what went.
- **Another plugin's tool that runs past its time limit** replies `status: "running"` with a `call_id`, and the change log records the late outcome, where the call used to be reported as failed while it carried on.
- **Names.** A device name that differs only by case, apostrophes or spacing switches the device again ("Janes Lamp" for "Jane's Lamp"). Anything looser is refused, and the refusal gives the nearest names with their ids.
- **On and off wait half a second for the device to confirm**, as before 3.12.5, not a full second. A plugin action that hangs no longer queues every later action to that plugin: after two seconds a later call is told the plugin is still busy.
- **Client set-up.** The Claude Code settings entry is added once, and if you remove it the plugin does not put it back. The dotfiles are replaced in one step and keep their permissions. A start that cannot read a key keeps the key the deployed proxy already has. An https entry keeps the certificate's host name, and an IPv6 address gets its brackets.
- **The proxy** waits through a 404 or 502 while the plugin restarts, so a plugin that really is disabled takes up to 45 seconds to be reported. It answers malformed input with a proper JSON-RPC error and reads the key again once after a 401. A 5xx reply to a call that changes something says the call may still have run.
- **Start-up and settings.** A healthy start ends with a line saying how many tools are served and where. A Configure save with warnings says how many, where it used to say "successfully", and names any device dropped from the confirm list. The clean-up of retired settings removes only the 18 keys it knows and logs their names.
- **`home_status` says "unit unknown"** for a power figure whose unit it cannot tell, where it guessed watts. `energy_history` leaves out today's figures when it cannot date them and says why.
- **The live tests are opt-in.** The suite no longer calls a running Claude Bridge unless `CLAUDEBRIDGE_LIVE_TESTS=1` is set.

Still 75 tools, 34 of them read-only.

### 3.12.5 (2026-12-07)
Fourth batch from the December review, with the mends the audit of 3.12.4 asked for. It was not released by itself and went out with 3.12.9.

- **What a script prints from a thread it starts reaches the reply again.** 3.12.4 captured only the run's own thread and lost the rest. A thread started by the run now inherits its capture, and another plugin thread's output still stays out.
- **Masking reaches Indigo's own containers.** A password nested inside a device's settings was skipped, because Indigo's dictionaries and lists are not Python's. A login inside a URL (`user:pass@`), a cookie, a one-time code and a value held as bytes are masked too.
- **Inputs 3.12.4 refused by mistake work again**: an empty string, `1.0` and `0.0` as a yes or no, the log levels "WARN" and "CRITICAL", a whole-number id sent as a float to `zwave`, and a pattern with a bounded repeat such as an IP address. A pattern Python cannot compile is refused plainly, where it could raise. A saved webhook whose pattern is now refused is named in the log and marked in `webhook_list`.
- **Callers that `scopes.json` does not list are capped at 32 sessions** and are the first to go when the plugin is full, so they cannot push out a listed key's sessions.
- **Deleting a device says what goes with it.** The refusal that asks for `confirm=true` names the triggers watching the device, and the reply after a delete lists every trigger, schedule and action group that went, read back from the server.
- **On and off replies say whether it happened**: `requested`, `confirmed` and a note. A device that is disabled, or whose plugin is stopped, is refused before anything is sent, where the call used to return as if it had worked.
- **Automations.** A name shared by several triggers, schedules or action groups is refused with their ids. `execute_schedule_now` takes a name. `fire_trigger` and `execute_schedule_now` say whether the automation has conditions.
- **`who_controls` and `explain_device_changes`** read more step types and no longer name a cause they cannot show.
- **Search and status are more honest.** A near miss is marked as one. `search_entities` refuses while its index is still loading, where it answered "nothing found". `home_status` reads the energy manager's power states, lists unread security devices and names its low-battery rule. A failed `query_event_log` read is an error, not an empty answer.
- **`move_to_folder` refuses a folder from another collection** and reads the folder back after the move.
- **The menu-click tools stop with an error if the Indigo client is not running**, where they used to launch it.
- **`list_plugin_actions`** judges an action whose device filter names another plugin, and no longer lists buttons as settings.

Still 75 tools, 34 of them read-only.

### 3.12.4 (2026-12-07)
Third batch from the December review, with what the audits of 3.12.2 and 3.12.3 turned up. It was not released by itself and went out with 3.12.9.

- **The tool explorer opens in a browser again.** 3.12.3 refused it on any install with a `scopes.json`, because a browser sends no key. It now refuses only a key that has no scopes.
- **A key may hold 200 sessions**, up from the 32 of 3.12.3, which was too few for a house that runs many assistants on one key. Past 200 the one unused for longest goes. Callers with no key share one rate-limit count, so opening a new session no longer brings a fresh allowance.
- **`scopes.json` warnings no longer repeat field names or scope values from the file.** They give a count and the entry's own name or place, so a slip that puts a key where a field name belongs cannot reach the log.
- **The confirm step holds more.** An action group, trigger or schedule with a step that switches every device or every light is held like `all_devices`, and so is one with a script condition or a step whose reach cannot be told. A call whose target cannot be worked out is refused outright, where its confirm could look the name up again and skip the check. A database file that has gone missing holds the call.
- **Credentials are masked in more places**: inside lists and nested settings, in settings stored as JSON text, on variables and action groups, and in a device state named like a credential. Ordinary settings such as a GPIO pin number are no longer masked by mistake. The output of a failed run is checked for credentials before it is cut to length.
- **Arguments are read one way everywhere.** "no", "off", "0" and "false" mean false and an unknown word is refused, so `plugin_refresh_deps` with `restart` set to "no" no longer restarts the plugin. Infinity, NaN and a fraction given for a whole number are refused by name.
- **`state_filter` refuses a pattern that could stall the web server**: nested repeats, group references and anything over 100 characters.
- **`send_notification` and `send_email` say "handed to Pushover" and "handed to Email+"**, which is all Claude Bridge can know, and refuse when that plugin is not running. A priority outside -2 to 1 is refused.
- **Running scripts.** What a run prints is captured for that run alone, so another thread's output cannot land in the reply. `run_script` puts back the search path, the working folder and the socket timeout when it ends, and its description now says that modules a script imports stay loaded between runs. Only the key that started a background run can collect its result.
- **Script files.** Content that is not text is refused before any backup is made, a failed write leaves no temporary file behind, a script's backups stay together whatever spelling the caller used, and an archived script never replaces an earlier archive. `log_message` refuses a level it does not know.
- **Smaller things**: the read cache holds at most 500 answers, the menu-item tools clear it, a folder whose name is all digits can be chosen by name, `zwave start_optimize` refuses a device id of false, and a `change_log` search with `since` reads only as far back as it needs.

Still 75 tools, 34 of them read-only.

### 3.12.3 (2026-12-07)
Access keys, the change log and the request handling, from the same review as 3.12.2.

- **A bad edit to `scopes.json` can no longer widen anyone's access.** A reload that failed part way kept the old list of keys but could take a new default from the broken file, and one slip there gave every unlisted key admin while the log said the old rules were kept. The file is now checked whole before anything changes, and a broken one changes nothing. If the file disappears while the plugin is running, the last good rules stay and the log says so.
- **A key listed without scopes gets none.** It used to fall through to the default, which on a file with no `default_scopes` meant admin. A placeholder left in the file (`REPLACE_WITH...`) is refused as a key.
- **A key with no scopes sees nothing**, where it could still read the tool list, the prompts and the explorer page.
- **A malformed entry no longer puts part of the key in the log.** It used to put the first eight characters of the key in the event log. Entries are now named by their name or their place in the file.
- **With no `scopes.json`, the log says what that means**: every key in Indigo's own list has admin. It says so as a warning at every start.
- **`change_log` no longer shows a read-only key what an admin call ran.** A key without admin still sees the time, the key name, the tool and the outcome of every entry, but not the arguments or error text of an admin call, which could hold a script or an email.
- **The change log records the refusals it said it did**: a write or admin call turned away for its arguments, by the delete setting or by the rate limit. An entry that could not be written is counted and reported in the next one, and in `/health` for an admin key. A search that matches nothing stops after 20,000 lines and says it stopped.
- **Requests.** A tool call sent without an id no longer runs. Reading a resource that does not exist is an error, where it came back as a success with an error inside. Resource reads and prompts count against the rate limit. Each key may hold 32 sessions, and a new one past that drops only that key's own least recently used.
- **`/health` and `/explorer` refuse a request from another web page**, as `/mcp` already did, and an internal error shows a reference in place of the error text.
- **Other plugins' tools can declare themselves destructive** with `"destructive": true` in the manifest. Such a tool then needs the delete setting and `confirm=true`, like a built-in delete.

Still 75 tools, 34 of them read-only.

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

### 3.10.1 (2026-11-21)
`explain_device_changes` now finds the trigger behind a change that left no line in the event log.

- **It looks at what the triggers watch.** When nothing logged near a change links to the device, it checks the SQL Logger history of each device that a trigger able to change it fires on: a device-state trigger's device, or a device named in a plugin event's settings, such as an activity group. If that device changed in the moments before, the trigger is named as the likely cause, with the time gap as evidence and marked heuristic. Where two triggers fire on the same device, the one whose name or action fits the change ("on" for a switch-on, "off" for a switch-off) wins, and an equal match is listed beside it.
- **Measured on a real kitchen light** whose triggers are hidden from the event log and whose switch-on script logs nothing: a 3:36am switch-on that had no evidence at all now names the presence trigger, which fired 0.2 seconds before. Over a week, 44 of the newest 50 changes are now explained, up from 26.

Still 73 tools, 32 of them read-only.

### 3.10.0 (2026-11-21)
Two new tools answer "what turns this on?" and "what did turn it on, and when?" in one call each.

- **`who_controls` lists everything that can change a device.** Every schedule, trigger and action group that acts on it, directly or through action groups that run other action groups, each with when it fires (a schedule's time and next run, a trigger's event), its conditions, whether it is enabled, and what it does to the device, such as "turn off after 120 seconds". It also looks where no lookup did before: control page buttons that act on the device, script files that mention it together with the schedules that run them as linked scripts, other devices whose settings hold its id (a group or a watchdog, say), and plugin settings files that hold it. What only watches the device, or checks it in a condition, is listed apart. Anything found by matching the id or name as text is marked heuristic.
- **`explain_device_changes` gives each change its likely cause.** It reads up to a fortnight of the event log for one device, lists each change with its day and what happened, names the trigger, schedule or action group most likely behind it, and sums them up by cause with the times. Only an automation linked to the device is named as a cause, never one that merely ran nearby. Where the automation is set to stay out of the event log, a script's own line naming the device counts as the evidence, and the reply names the hidden automations that could have run it. A change with neither is counted as manual or outside Indigo. `between` ("19:30-20:30", which may cross midnight) and `contains` ("on", "off") narrow it down, and the paired "sent" and "received" lines of one change count once.
- **Devices whose plugin never logs them by name still work.** When the event log has no change lines for a device, `explain_device_changes` reads its on/off and brightness from the SQL Logger history instead, and says so.
- **What neither can see is said in the reply**: a plugin that keeps the id in its own code, HomeKit, Alexa, Apple Shortcuts, apps and the switch on the wall.

Now 73 tools, 32 of them read-only.

### 3.9.2 (2026-11-20)
`zwave` now reads what Indigo really answers, and says plainly when Z-Wave is turned off.

- **A waited configuration set reports its acknowledgement.** With `wait_for_ack` on, `zwave(action="set_config_parameter")` looked for a `Success` flag, but Indigo answers a waited set with `cmdSuccess`, `endpoint`, `nodeId` and `queuedForNextWake` (measured against a real Z-Wave stick), so the tool reported "Indigo returned no acknowledgement flag". It now reads `cmdSuccess` and passes Indigo's own reply back in `detail`. If Indigo reports a set as queued for a sleeping device's next wake (`queuedForNextWake`, not yet seen on a real device), the tool says `queued`. A `Success` reply is still read, and that is what Indigo answers for a ping.
- **Z-Wave turned off is a refusal, not a red Error.** With Interfaces > Z-Wave turned off, Indigo refused each call we measured (a configuration set, a raw send, and the calls behind `stop_optimize` and `exit_inclusion_exclusion`) with an `InterfaceError` "interface Z-Wave is not enabled", and sent nothing. Claude Bridge logged that as an Error and passed back Indigo's bare words. Now any tool that meets exactly that error says the interface is turned off and where to turn it back on, carries `refused`, and logs a warning. Only `set_config_parameter`, `stop_optimize` and `exit_inclusion_exclusion` also say nothing was sent, as the others were not measured. Any other `InterfaceError`, a database one included, is still an Error.

Still 71 tools, 30 of them read-only.

### 3.9.1 (2026-10-19)
`device_history` and `variable_history` now read the SQLite file you chose.

- **A custom SQLite file is followed.** If you set the SQL Logger's **SQLite file** to another name, or to a full path, the tools still read `Logs/indigo_history.sqlite`. They now work out the file the way the logger does: a name is a file in the Logs folder, and a path that starts with `/` is used as it stands. Thanks to Jon for spotting it.

Still 71 tools, 30 of them read-only.

### 3.9.0 (2026-10-19)
`device_history` and `variable_history` now read a PostgreSQL SQL Logger.

- **PostgreSQL history works.** Before, the two tools read only the SQLite database, and 3.8.2 made a PostgreSQL logger give an error. Now they read the PostgreSQL database itself, with the same answers as for SQLite: rows, a summary, and for a variable the value before the window and how long each value held.
- **No extra package.** The tools use the PostgreSQL driver the SQL Logger plugin already carries, so Claude Bridge adds nothing to your Mac. The driver is the one the logger writes with, so a server the logger can log to is one the tools can read. It needs the SQL Logger plugin installed, which it must be for the history to exist.
- **The login comes from the SQL Logger's own settings.** If those are missing, or the server refuses them, Claude Bridge tries its own: the `CLAUDEBRIDGE_PG_` keys in `IndigoSecrets.py`, then four new **History database** fields in the plugin's settings. A reply says which one it used. The password is never shown, in a reply or in an error.
- **Times are right whatever zone the server runs in.** The logger's PostgreSQL table stores each time in the server's own zone with no zone label, where SQLite stores UTC. The tools convert in the database, then to your local time, and the tests check three different server zones.
- **Read-only, and bounded.** The connection refuses any write, a statement that runs past 15 seconds is cancelled, and a summary is cancelled after 5.
- **Tested on a real PostgreSQL 16**, not only a stand-in. `tests/test_history_postgres_live.py` repeats that test on any server you point it at.

Still 71 tools, 30 of them read-only.

### 3.8.2 (2026-10-19)
`device_history` and `variable_history` no longer give a wrong answer when the SQL Logger uses PostgreSQL.

- **A PostgreSQL SQL Logger now gets an error, not an empty answer.** The two tools read only the SQLite database. After a switch to PostgreSQL the old `indigo_history.sqlite` stays in the Logs folder, and the tools read that: they said "success" with no rows, so Claude took a device that had been changing for days to be still. The plugin now reads the SQL Logger's database type first, and when it is not SQLite it says so and reads nothing. The PostgreSQL password in those settings is never read or shown.
- **Every answer now says when the history file was last written** (`db_last_written`), and warns (`db_stale`) when that was more than an hour ago, so an empty window cannot pass for "nothing changed".

Still 71 tools, 30 of them read-only.

### 3.8.1 (2026-10-05)
Setting a thermostat's mode works again.

- **`thermostat_control` with `hvac_mode` never worked.** Every call failed, whatever mode you asked for, because the list of modes named `ProgramAuto`, which Indigo does not have. Indigo's mode for a programme that both heats and cools is `ProgramHeatCool`. Claude Bridge now sends that. You can ask for it as `programHeatCool`, and `programAuto` still works as another name for it.
- **A new check for this whole kind of slip.** A test now reads every `indigo.` name the plugin uses and fails if Indigo 2025.2 does not have it. It found this one, and nothing else.

Still 71 tools, 30 of them read-only.

### 3.8.0 (2026-09-29)
Claude Code can now connect straight to Indigo over HTTP, and so use the newest version of the protocol today.

- **A new setting, Connect Claude Code.** Through the go-between script, as before, or straight to Indigo over HTTP. Claude Code only uses the newest protocol over HTTP for now, so this is the way to have it. The script stays the default because it works with every Claude Code and waits for Indigo after the Mac restarts. Over HTTP, a Claude Code that starts first shows Indigo as failed until you reconnect it with `/mcp`.
- **Your access key stays out of Claude Code's settings.** Over HTTP, Claude Code runs the go-between script with `--headers` each time it connects, and the script hands it the key. The key stays in that one file, which only your account can read.
- **The setting applies when you click Save.** The plugin rewrites `.mcp.json` in your home folder at once, rather than at its next start. **Print MCP Client Connection Information** now ends with the two Terminal lines that change Claude Code's own list, which every other folder uses, to match.
- **The go-between script is version 1.10.**

Still 71 tools, 30 of them read-only.

### 3.7.0 (2026-09-29)
Claude Bridge now speaks the newest version of the protocol Claude uses to talk to it, as well as the one before.

- **MCP 2026-07-28.** The newest version has no opening handshake and no session: every request says which version it speaks and what the client can do. Claude Bridge answers those requests as the new version requires, and still answers the older kind exactly as before, so every existing setup carries on unchanged. A client asks first with `server/discover` and is told both versions, what Claude Bridge offers, and its name and version.
- **Tested with Claude Code itself.** Pointed at Claude Bridge over HTTP, Claude Code 2.1.284 chose the new version and used tools, prompts and resources with it. Through the go-between script it still chose the older one on the day, which is Claude Code's decision. The script is ready for the day that changes.
- **What a new-version client is told when something is wrong.** A version Claude Bridge does not speak comes back with the versions it does, a request missing what the new version requires says so, and a tool call refused by the rate limit, the access key or the delete gate comes back as a tool result marked as an error, so Claude can read why. The [technical notes](https://highsteads.github.io/ClaudeBridge/architecture.html#two-versions-of-the-protocol) list every case.
- **Plugin Health** now lists the protocol versions and, because new-version clients have no session to count, each one by the name it gives.
- **The go-between script is version 1.9.** It adds the headers the new version needs, sends no session with it, and hands Claude Code the real error codes rather than a general one.

Still 71 tools, 30 of them read-only.

### 3.6.1 (2026-09-29)
One fewer warning in the Indigo event log every time a Claude session starts.

- **Claude Code's new first question gets a plain answer.** Newer Claude Code asks every server `server/discover` before it does anything else, a question from the next version of the protocol that Claude Bridge does not speak yet. Claude Bridge turned it away as a request with no session, and Indigo's web server logged `HTTP 400 error for request /message/com.clives.indigoplugin.claudebridge/mcp/` for it, about a dozen times a day here. It now answers "Method not found", the reply that tells Claude Code to carry on the usual way. Nothing else changes: Claude connected fine before and connects the same way now.

Still 71 tools, 30 of them read-only.

### 3.6.0 (2026-09-27)
The descriptions Claude reads to learn each tool are written without semicolons now.

- **Plainer tool descriptions.** The descriptions of twenty-one tools, `device_history`, `device_control`, `thermostat_control`, `restart_plugin` and `zwave` among them, had twenty-six semicolons between them. They are now full stops, commas or "and". Nothing about what a tool does or needs has changed, and the [Tool reference](https://highsteads.github.io/ClaudeBridge/tools.html), which is built from the same descriptions, reads the same way.

Still 71 tools, 30 of them read-only.

### 3.5.0 (2026-09-25)
Long lists now come a page at a time, and a new tool reads a variable's history.

- **Paging.** `list_devices` with no filter used to send every device in full, 245 KB on a house of 210 devices. It now sends 50 at a time. `list_devices`, `list_variables`, `list_triggers`, `list_schedules` and `list_action_groups` all sort by name, take `limit` and `offset`, and say how many there are in total and where the next page starts (`next_offset`, empty on the last page). With a filter, and for the other four lists, a page is 200, so on most houses they still arrive in one go. `list_devices` now also accepts `limit` without a filter, where it used to refuse it.
- **`variable_history`.** A variable's history from the SQL Logger, by id or name. The logger writes a row only when the value changes, so the reply also says what the value was when the window opened. With `summary=true` it says how many times the value changed and how long each value held (the way to answer "how long was the heating on today"), with a time-weighted average for a number. A deleted variable's history can still be read by its old id. It reads the database the same careful way `device_history` does, by id range, never scanning a whole table.

71 tools now, 30 of them read-only.

### 3.4.0 (2026-09-25)
Claude Bridge now keeps a permanent record of every change made through it: each call that needs the write or admin scope, whether it worked, failed or was refused.

- **What each entry says.** When, which access key (by its name from `scopes.json`, never the key itself), the tool, its arguments including the full Python or script it ran, what happened, and how long it took. A background run that outlives its call gets a second entry when it finishes. The tool's reply is never kept.
- **Secrets are blanked first.** An argument named like a credential, such as a lock's `pin`, is replaced outright, and every credential value Claude Bridge knows about is blanked wherever it appears, inside Python too. If those values cannot be read, the entry leaves the arguments out rather than write them unredacted.
- **Where it lives.** One file a month in the plugin's folder under Indigo's `Preferences/Plugins`, readable only by the Mac user that runs Indigo. Nothing deletes it. Writing happens on a thread of its own, so it never slows a reply.
- **Reading it.** Plugins > Claude Bridge > Print Recent Changes puts the last 20 in the event log as plain lines. The new `change_log` tool lets Claude search it by time, tool, key or outcome. It is a read tool, and a key without admin sees it with credential values blanked.

The Security page describes it in full. 70 tools now, 29 of them read-only.

### 3.3.1 (2026-09-25)
Every new Claude session left an error in the Indigo log. Since 3.3.0 the plugin answers a notification with an empty 202 reply, as the MCP rules ask, but Indigo's web server refuses an empty reply from a plugin: it logged `internal server error` for `/mcp/` and sent the client a 500 instead. Nothing stopped working, because the go-between script ignores the answer to a notification. The reply now carries a single space, which the web server passes through and every MCP client ignores.

### 3.3.0 (2026-09-25)
A security review of 3.2, and every finding it confirmed is fixed. The first four change what a key may do.

- **A read-only key can no longer read the admin key.** The go-between script the plugin puts in Indigo's `Scripts` folder holds the web server's access key, and `read_script` could read it. No script tool will now read, list, change or run that file, whatever the key. For a key without admin, scripts, the scripts inside automations and the event log also come back with every known password and key blanked out.
- **Sending e-mail needs an admin key.** It can go to any address, so it counts as data leaving the house. Pushover notifications, which only reach your own devices, still need write.
- **Zeroing an energy total needs an admin key**, because the old figure cannot be put back. `device_control` itself is still a write tool.
- **Z-Wave exclusion is behind the delete switch.** `zwave` with `enter_exclusion` removes the next device whose button is pressed from the network, so it now needs `confirm=true` and *Allow Claude to delete devices, variables and automations* switched on, like a delete.
- **A plugin action cannot hold up the web server.** `execute_device_action` stops waiting after 20 seconds and says the action may still be running. It also refuses Claude Bridge's own actions.
- **The rate limits shown are the ones applied.** Limits count per access key, and an admin key gets ten times the figures. Without a `scopes.json` every key is admin, so a stock install allows 1,200 calls a minute and 50,000 a day, not the 120 and 5,000 on show. The limits themselves have not changed. Configure and `/health` now say what they are, and `/health` shows each key its own.
- **`/health` shows key names, scopes and recent calls to admin keys only.** Other keys get the basic status. Without a `scopes.json` every key is admin, so nothing changes there.
- **The connection follows the MCP rules.** An unknown session gets HTTP 404, a missing one 400, and a notification 202 with no body, where all three got 200 before. The go-between script (now 1.8) copes with each of these and starts a fresh session by itself, including after a plugin restart. A request from a web page on another site is refused with 403.
- **The go-between script finds the web server.** It used to assume `http://localhost:8176`. It now uses the address Indigo reports, so HTTPS and another port work.
- **Smaller fixes.** Trigger and schedule lists are no longer cached, so a change made in Indigo shows at once, and the home audit sees an automation enabled or disabled straight away. A webhook whose first address does not answer tries the next. Asking for a prompt without a detail it needs is refused by name instead of filled with a placeholder.
- **The documentation is honest about keys.** A write key can run any action group, trigger or schedule, including ones that unlock doors or run scripts, so give a phone a read key. The Security page lists everything a read key can see.

89 new tests, 1,520 in all.

### 3.2.1 (2026-09-24)
`restart_plugin` now waits up to 10 seconds by default, not 5.

A plugin that finishes its web requests before stopping, as Dashboards does, takes about six and a half seconds to come back, so every restart of it was reported as "not started yet" when it was fine. The wait still ends the moment the plugin starts, so a quick plugin answers as fast as before.

### 3.2.0 (2026-09-24)
Six tools learn the jobs Claude kept writing raw Python for. In past sessions about 60% of all calls went to `execute_indigo_python`, mostly for questions a tool should answer.

- **One plugin's devices, or one folder's, with only the fields you want.** `list_devices` takes `plugin_id` and `folder` (by id or name), and `fields` returns just the properties or states you name, for example `["address", "batteryLevel"]`. A field no device has is reported, so a misspelt state name is plain to see.
- **Search the event log.** `query_event_log` takes `source`, `contains` and `level` ("errors" or "warnings"). A filter reads the log files and returns the newest entries that match, not the newest lines. With no time range it searches the last 24 hours, and `contains` looks inside tracebacks too. `show_timestamp=false` now works there as well.
- **Restarts report back.** `restart_plugin` waits for the plugin to come back (5 seconds by default, `wait_seconds` up to 20, or 0 not to wait) and says whether it started, which version is now running, and what it logged on the way, errors counted. It stops waiting the moment the plugin is up, because the wait holds up Indigo's web server.
- **A shorter device reply.** `get_device_by_id` and `get_device_by_name` gave the owning plugin's settings three times over, plus a dozen empty properties. They now give them once, list any other plugin's settings separately, and name the device's group when it has one. `detail="full"` returns everything as before.
- **Read a plugin's settings.** `get_plugin_status` with `include_prefs=true` returns the plugin's saved Configure settings, with passwords, keys and tokens hidden, and any field the plugin marks secure.
- **History at a glance.** `device_history` with `summary=true` counts rows per day and, for each state, how often it was written and its lowest and highest value, busiest first. That shows straight away which state is filling the SQL Logger. It reads at most the newest 250,000 rows and gives up after 5 seconds rather than hold up the web server.
- **History reads are much faster on big tables.** Every `device_history` call began by asking SQLite for a table's first and last row id in one query, which made it read the whole table: 7.6 seconds on a 4-million-row freezer plug, with the web server waiting. It now asks for each separately, which SQLite answers at once.

48 new tests, 1,436 in all. Every new check was broken on purpose to prove a test catches it.

### 3.1.0 (2026-09-24)
A second full review of the plugin, this time of the new 3.0 code, and every problem it found is fixed.

- **Switching a device by name is safer.** A device whose name contained "one" or "single" could be mistaken for a longer name starting the same way, and a lone near-miss could be switched when you meant something else. Now only the exact name, or a name containing every word you gave, is acted on. Anything less is refused with the candidates listed.
- **Colour changes work.** The colour command was sending Indigo settings it does not recognise, on the wrong scale, so no colour change ever reached a bulb.
- **Thermostats in Fahrenheit are safe.** Nudging a setpoint used to squeeze the result into a Celsius range without saying so, which on a Fahrenheit thermostat meant a setpoint of 35. Values are now checked in the thermostat's own units and refused, never quietly changed.
- **Passwords stay hidden.** Looking a device up used to return its settings in full, SMTP and router passwords included, even to a read-only key. Those values are now masked.
- **The security summary tells the truth.** A locked front door, a garage door opener and a relay were all being reported as open doors, and every idle heating zone as heating. The summary now goes by what Indigo says each device is rather than by words in its name, and reports unlocked locks separately.
- **"What caused this?" looks further back.** `investigate_event` only ever saw the last day and a half of the log, whatever you asked for. It now searches the whole window, and it recognises a delayed action started by a trigger.
- **Scripts keep their permissions** when Claude edits them, and a script that ends with `sys.exit(1)` now counts as a failure.
- **Quieter log.** Routine reads no longer write to the event log, and a mistake in Claude's own code is no longer logged as a red error for the error watcher to chase. Only real faults are errors now.
- **Sturdier underneath.** A failure while setting up Claude Code no longer takes the whole server down with it. Error replies always reach the request that caused them. Webhooks keep working after being switched off and on, and a new menu item brings back a webhook that was paused after repeated failures. A plugin-provided tool can no longer hold up the web server for more than 20 seconds.

About 230 new tests, 1,388 in all. Every fix was broken on purpose to prove a test catches it.

### 3.0.1 (2026-09-24)
Sunrise and sunset now come from the same day.

`server_info` asked Indigo for sunrise without saying which day, and Indigo then answers with the next one, so any time after dawn "today" showed tomorrow's sunrise beside today's sunset. It now always names the day, today unless you give another.

### 3.0.0 (2026-09-24)
A spring clean: 69 tools where there were 169, nothing to install, and a long piece of Python no longer freezes the web server.

- **Far fewer tools, nothing you could do has gone.** Most of the old list was families of near-identical tools, one per verb: seven for sprinklers, eight for thermostats, four for enabling and disabling. Each family is now one tool that takes an `action` or `kind`. The *Upgrading to 3.0* page of the documentation lists every old name against its new one, for anything you have written down that names a tool.
- **Long Python runs go into the background.** A 10-second `execute_indigo_python` was measured holding up a dashboard request for 9.9 seconds, because Indigo's web server waits on it. A run that takes longer than `wait_seconds` (5 by default) now carries on by itself and hands back a `job_id` at once. Ask again with the `job_id` to collect the answer.
- **No API key, no extra packages.** The AI summaries in `analyze_historical_data` needed InfluxDB, an Anthropic key and four Python packages that made up 35 MB of a 39 MB plugin. That tool is gone and so are they. `device_history` reads the SQL Logger instead. Settings those features left behind, a stored API key included, are cleared the first time 3.0 starts.
- **Search shows how things are now.** It still finds matches in its own index, but the state of each device and the value of each variable in the answer come straight from Indigo, and the index is brought up to date the moment you add, delete or rename something.
- **Also gone:** the four `remember`/`recall` tools (Claude Code keeps its own memory) and the event queue, which no MCP client could read between messages. Outbound webhooks are unchanged.
- **Behind the scenes:** each tool is now written in one place, where it used to take changes in up to nine, and the plugin sets Claude Code up itself, so `install.py` is gone.

1,150 tests. Every new piece of logic was broken on purpose and a test caught it every time.

### 2.27.3 (2026-09-23)
A round of fixes from a full review of the plugin, most of them in the tools Claude uses every day.

- **Searching now finds everything that matches.** Asking for "kitchen" returned one device out of fourteen. Any name containing the search word scored as a perfect match, and a perfect match was taken to mean "this is the one", so the rest were thrown away. Only a name that is exactly what was asked for gets that treatment now.
- **Text you send is stored as you sent it.** Setting a variable to `21.50` stored `21.5`, and a value written as JSON came back as something JSON could not read, all while reporting success. The small program that carries Claude's requests to Indigo was guessing which words were numbers without knowing what each tool expected. Claude Bridge now does that itself, using each tool's own description of its arguments, and anything a tool expects as text arrives untouched.
- **"Turn on the hall lamp" will not guess.** If a name matches more than one device, nothing is switched and Claude gets the list to choose from.
- **Plugin status says whether a plugin is actually running**, not just whether it is enabled, so a plugin that falls over on start-up no longer looks healthy. A newly installed or updated plugin also shows up within half a minute rather than an hour, and restarting a mistyped plugin id now says "not found".
- **The daily energy summary and comparison work.** They were reading lines from SigenEnergyManager's logs that it has never written, so every total came back empty. They now read its own day-by-day record, and the summary adds today's running totals.
- **No paid API call when the plugin starts.** An Anthropic key in `IndigoSecrets.py` meant every start sent a message to Claude to check the key. The key is only used by the InfluxDB history tool, so it is now checked only when InfluxDB is switched on, or when you press Test Connections, and the check no longer spends anything.
- **Device history with no columns named is quicker**, and no longer lists columns that are empty in every row it returns.
- **Event log searches keep the first second of the window you ask for**, and are capped at 2,000 entries even when no count is given.
- **Shortened output says so**, and a failing script run with `run_script` reports the kind of error and its traceback, not just the message.

54 new tests. I broke each fix on purpose and watched a test fail every time.

### 2.27.2 (2026-09-23)
When Claude's own code fails inside Indigo, it now gets told why.

A failed `execute_indigo_python` or `run_script` used to hand back nothing but "see the Claude Bridge event log for details", and the event log held only the error's name, never the traceback or whatever the code had printed first. Claude then had to go and read the log, and over ten weeks that happened 85 times. The reply now keeps the traceback, the output and the error text, and any password, key or token that turns up in them is replaced with a marker such as `[redacted MQTT_PASSWORD]`. Claude Bridge knows which values to hide from the settings in `IndigoSecrets.py` whose names mark them as credentials, from Indigo's own API keys and from its own settings, and it reads the file afresh whenever it changes, so a new key is covered without a restart. If it cannot read those values it goes back to the old bare message rather than risk sending one. A very long traceback also used to be cut from the end, which threw away the one line that says what went wrong. It now keeps the end.

`search_entities` accepts `devices`, `variables` and `action_groups` as well as the singular names it always wanted, and its description now lists the valid values. One search in seven had been failing on exactly that.

34 new tests. I broke each of the six changes on purpose, and a test went red every time.

### 2.27.1 (2026-09-23)
Clicking a plugin's menu item no longer fails when the reply contains an accent or a dash.

Asking Claude to run *Scan Now* on Device Health Monitor came back with `'ascii' codec can't decode byte 0xe2`, which is the first byte of an em-dash. Inside an Indigo plugin host the text encoding defaults to plain ASCII, so any output from the Indigo client that was not plain ASCII broke the tool reading it, even though the click itself had worked. Every place Claude Bridge runs another program now reads its output as UTF-8: both menu tools, the `du` and `ps` readings behind `system_health` and `find_large_files`, and the `node` check behind `plugin_node_check_html`. A byte that still makes no sense is replaced rather than allowed to stop the tool.

Five new tests. Four run a real child process under the same ASCII default the plugin host uses, and were watched failing on the old code with the exact error from the log. The fifth reads the whole bundle and fails if anything ever again runs a program as text without saying which encoding.

### 2.27.0 (2026-09-14)
Claude can now use any of the Indigo client's own menus, not just a plugin's.

Claude Bridge could already click a plugin's menu item, because Indigo offers no other way to fire one from outside. That same gap turns out to run through a good deal of the client itself. `indigo.zwave` has an `isEnabled()` and nothing that sets it, so *Interfaces, Z-Wave, Disable* is the only way to make Indigo let go of the Z-Wave stick, and letting go of the stick is exactly what a controller backup needs before it can read it. The new `execute_client_menu_item` takes the whole path, so `['Interfaces', 'Z-Wave', 'Disable']` does what a person would do, and a backup, a verify and switching the interface back on afterwards now run with nobody at the keyboard.

It reads menus as well as clicking them. Passing `list_only` returns the item names under any menu or submenu, which matters more than it sounds: several of these labels are toggles that rename themselves, and the Z-Wave one reads *Disable* while the interface is on and *Enable* while it is off, so anything that clicks a fixed label will sooner or later click the wrong one. Listing leaves the client where it is. Clicking brings it to the front, because System Events needs it there.

Two things it will not do. It refuses any path through Claude Bridge's own submenu, however it is spelt, because reloading the bridge kills the session that asked for it. The plugin-menu tool already refused that by name, and a tool that takes a whole path reaches the identical item by another road, so the guard had to be built again here rather than inherited. It also refuses to quit the client, that being the one click nothing on this side could undo.

15 tests, each guard checked by breaking it first and watching the suite go red. The tool table is generated, and it now keeps the sentence above itself current too: adding this tool moved the table and the generated marker to 169 and left the headline reading 168, which is the same fault the 2.26.0 note records finding in seven places at once.

### 2.26.2 (2026-09-11)
The bundle now carries the standard GitHub record.

Indigo plugins can carry a small note inside the bundle saying where their source lives on GitHub, spelt the way the Indigo Domotics and community plugins spell it. This one now has it, pointing at this repository. Nothing else changed.

### 2.26.1 (2026-09-11)
The plugin's own About item pointed at the wrong page.

Indigo builds the *About Claude Bridge* menu item from the support address in the plugin bundle, and that address was the Highsteads organisation page rather than this plugin's repository. It now opens github.com/Highsteads/ClaudeBridge, where the documentation site, the releases and the issue tracker are one click away. Nothing else changed.

### 2.26.0 (2026-09-10)
Other plugins can now bring their own tools to Claude Bridge.

A plugin that ships a small JSON file in its bundle, `Contents/Resources/mcp-manifest.json`, has its tools listed to Claude under its own prefix and every call forwarded to it — no configuration here, no configuration there, and a plugin picked up the moment it starts. The format is the provider-manifest contract mlamoure published for his Indigo MCP Server, followed here from the published specification, so a plugin written for either server works with both. The first provider is the Dashboards plugin (from its 3.12.0), which offers eight `dashboards_` tools: its status, its setup check as data, the room folders read and set, the cameras listed, added and removed, and the last lines of its own log.

Tools a plugin marks as writes are governed by one new switch under Configure, *Allow plugin-provided tools to make changes*, on by default and honoured at once. Read tools always work. Each provider tool is classified read or write for the per-token scopes as it is registered, and never admin — the plugin decided what it does. Two new menu items print the providers found and rescan them on demand. A provider that appears, changes or vanishes is also noticed at the next tool listing. A plugin's own stopping is reported as exactly that, a hung one as a timeout rather than a hang, and a reply that breaks the contract as a protocol violation naming the plugin.

The README's tool count read 167 in seven places while the generated table and the repo description said 168. It says 168 now. 54 tests for the new module. The built-in tool table is unchanged, because a plugin's tools are not built in.

### 2.25.1 (2026-09-07)
The settings dialog was stretched wider than its own window, so the help text beside each setting was cut off mid-sentence.

The short help that can be attached to a setting is drawn on a single line and never wraps, so the longest one in the dialog decides how wide every row is — and the window cannot be widened past a fixed maximum. All four long ones have moved into ordinary description paragraphs, which do wrap.

Two new checks fail the build if any help text or setting label grows long enough to do it again, and the same file also checks every dialog parses, that field ids are unique within each dialog and that every visibility binding resolves. No setting or behaviour changed.

### 2.25.0 (2026-09-06)
Claude can now run a plugin's own actions — the ones under Device -> Actions.

Until now every plugin feature ended the same way: Claude could design it, build it, lint it and reason about it, and then a human had to sit at the Indigo client and click Device -> Actions to see whether it worked. Nothing in the bridge could reach a plugin's own `Actions.xml` actions. `execute_device_action` closes that, and it turns out Indigo has taken exactly the right arguments all along — `executeAction(actionTypeId, deviceId, props)` — so the wrapper is thin.

What is not thin is the guard, because the underlying call fails silently in three separate ways and every one of them looks like success. A misspelt action id reaches no callback and returns nothing. An action declared with `deviceFilter` — a device action — called without a device does nothing whatsoever, again returning nothing. And a plugin that is installed but stopped swallows the action entirely while the caller sees no exception at all. So the tool reads the plugin's own `Actions.xml` first, checks the call against it, and refuses with the reason and a list of what it could have called instead. Where the XML cannot be read it says so and dispatches anyway, rather than blocking a call that would have worked.

The middle one is the one that catches people out, so it is worth being exact about it. A `props` dict crosses the plugin boundary intact — measured against Timers and Pesters, `setTimerStartValue` with the device id moved the timer from 60 seconds to 43, with both props honoured. The identical call without the device id returned `None` and left it at 60. So when a plugin action seems to ignore what you sent it, the props are almost never the problem. The missing device is, and nothing raises to say so.

Admin scope, since these actuate whatever the target plugin exposes: valves, locks, garage doors, sprinkler zones. Every dispatch is written to the Indigo event log with the device and the resolved props, so an action fired by an AI caller leaves the same trail as one fired by hand.

### 2.24.4 (2026-09-02)
The plugin-development tools can find your source repos again.

`plugin_diff_source_vs_installed` and the other plugin-dev tools looked for the GitHub clones in one fixed place, `~/Documents/GitHub`. On this machine the clones moved to `~/GitHub` two weeks ago, and every drift check since has answered "no source repo matches" for every plugin — the tool built to catch drift could not see any repo to compare against. It now looks in `~/GitHub` first and falls back to `~/Documents/GitHub`, so either layout works.

### 2.24.3 (2026-08-30)
The plugin no longer claims it will tell your client when its tools change, because it never could.

Every connection was answered with a promise to send a notification whenever the list of tools, resources or prompts changed — and there is no way for this plugin to send one. Indigo's web server answers a request with a response and then the conversation is over. There is no open line to talk down.

That promise cost real time yesterday. A client that has been told it will hear about changes has no reason to go and look, so a session connected before the delete confirmation was added kept quietly dropping the new argument, and every delete was refused for missing something that had in fact been sent. The plugin was right each time and the caller had no way to know why.

It now declares only what it can do: the tools, resources and prompts it serves, and an honest note that resource subscription is unsupported. Clients decide for themselves when to re-read, which is what they were doing anyway. The `logging` claim went for the same reason — it needs the same missing channel, and the one method behind it was never implemented.

Seven tests hold the line, including one that fails if a capability is ever advertised without the methods to back it.


### 2.24.2 (2026-08-29)
If a delete is refused for a missing confirmation you did actually send, the message now tells you why.

An MCP client reads the list of tools once, when it connects, and quietly drops any argument that list does not mention. So a client that was already connected when you upgraded to 2.24.0 strips the new `confirm` argument on its way to the plugin, and the delete is refused for leaving out something you included. The old wording answered that with "pass confirm=true", which is advice you cannot act on — exactly the loop the gate's name-every-reason rule was written to avoid. It now says to reconnect the client so it re-reads the tools.

Worth knowing after any upgrade that adds or changes a tool: reconnect before the new arguments will reach the plugin.


### 2.24.1 (2026-08-29)
A scripted condition whose script has been emptied now says what it is instead of reporting an unknown code.

The condition type Indigo stores for a scripted condition is not written down anywhere first-party, so this plugin has always identified one by the presence of its source rather than by the number — which is right whatever the number happens to be, and stays right if it ever changes. That leaves one gap: a scripted condition with nothing in it has no source to go on, and read as "unknown".

The number has now been measured here rather than taken from a forum post, so that case is labelled properly. Detection still works from the source, not the code. Two tests, one for the empty case and one proving a scripted condition under an unexpected code is still decoded.


### 2.24.0 (2026-08-29)
Deleting something that cannot be brought back now takes two deliberate acts, not one.

Until now an admin token was the only thing standing between a request and a deleted trigger. That is the wrong shape of protection: a token is given admin rights so it can write scripts and restart plugins, and the same grant quietly carried the power to destroy a device, a variable or an automation in a single call. Scope can say whether a caller is trusted. It cannot say whether anyone meant to delete this particular thing.

So there is now a preference — off by default, and off is where it should stay unless you are actively tidying up — and on top of that every such call must pass `confirm=true`. Both, or the request is refused and the log says which one was missing. Refusing on only the first would send you round the loop twice. Admin scope stays as a third boundary rather than the only one. Deleting a script is deliberately not included, because that archives to `_backups/_archived/` and can be fetched back.

Triggers and schedules are now MCP resources in their own right — `indigo://triggers`, `indigo://triggers/{id}`, and the same pair for schedules. They were reachable only through tools, so a client had a stable read path for the objects it could not change and none for the ones it could. They go through the same handlers the tools use, because a resource that renders an automation its own way is just a second contract to keep in step.

Embedded script source is capped at 4,000 characters, and says so when it cuts. An action group can hold hundreds of lines and every step gets rendered, so an uncapped answer could be far larger than the question deserved. When you ask for details without the scripts you now get the opening line of each rather than a bare line count, which is usually enough to tell what it does.

Forty new tests, taking the suite to 586, and one of them now runs the tool-table generator in check mode so the published table cannot quietly fall behind the code. Ten deliberate sabotages, each one confirmed to turn the suite red before the code was trusted.

### 2.23.0 (2026-08-29)
`find_automation_references` now reads the Python hidden inside triggers, schedules and action groups, and `get_trigger_details` will show you a scripted condition instead of pretending there isn't one.

A condition written as Python on the Condition tab keeps its code inside the automation itself. Nothing here had ever read it, so a trigger with a perfectly good scripted condition reported having no condition at all, and a variable used only by that script came back with nothing against its name. That is the same shape of mistake as the last two releases, one layer further in, and it is the one that matters most, because "nothing references this" is the question you ask just before you delete something.

Embedded scripts are scanned in all three places they hide — scripted conditions, the script steps on a trigger or schedule, and the ones in an action group — by numeric ID and by quoted name, so `indigo.variables["holiday_mode"]` counts as a reference too. Every one of those hits says `confidence: heuristic` and names the token that matched, so you can tell a text match from something read straight out of the structure. It is a text scan and not a Python parser, so an ID built up with an f-string will still slip past. For a question about deleting things, matching too much is the safe way to be wrong.

Indigo IDs are only unique within a class, which Jay pointed out on the forum while this was being written. The reverse lookup used to keep one entity per ID and quietly throw the other away. It now reports both, and says so in the reply whenever a heuristic match is involved.

Where a condition is read both from the structure and from a script beside it, the decoded answer wins, whichever order they were found in.

Thirteen new tests, taking the suite to 546.

### 2.22.0 (2026-08-26)
`find_automation_references` now reads the script folders, which its own description had been claiming it did all along.

It answered from two places — the action steps in Indigo's database file, and the server's own dependency graph — and neither of those knows the first thing about the Python scripts sitting on disk. So a device driven entirely from a script came back with nothing against its name, which reads as "nothing touches this" rather than "I never looked there". That is the worst way for a tool people use for safe-delete checks to be wrong. The kitchen spot lights here reported one trigger and no scripts at all, while five scripts were driving them by ID, and `dependency_map` had been quietly finding all five the whole time.

Both script folders are scanned now, by numeric ID and by quoted name, and every hit carries its line numbers so you can go and look. No role is guessed for a script hit, because a script that mentions an ID might read it, write it, or only log it, and a confident wrong answer would be worse than none at all.

Plugins that hard-code a device ID in their own source are still not covered by any of this. The reply now says so on every call rather than leaving you to assume the list in front of you is the whole story.

The folder walk moved into one shared module, so `dependency_map` and `audit_variables` share a single copy instead of each carrying its own.

Fifteen new tests, taking the suite to 533.

### 2.21.0 (2026-08-20)
`find_orphaned_plugin_data` now finds the leftovers it always claimed to.

It looked at the subdirectories in Preferences/Plugins and nowhere else. Most plugins never create a subdirectory — everything they save goes in a single `.indiPref` file beside it — so the tool reported a clean sweep over a folder full of dead plugin data. A sweep here turned up thirteen orphan prefs files, two of which held a password in plain text, and the tool had never mentioned one of them. Prefs files are now scanned alongside the directories, and each entry says which kind it is.

Indigo's own built-ins — Z-Wave, the web server, the script executors — keep prefs without ever having a bundle in the Plugins folder, so they are listed separately instead of being called orphans.

It also reports stale launch agents. A plugin that runs a helper process installs one, and removing the plugin does not remove the agent: on this server a helper had been running for fifteen days with nothing left to talk to. An agent is only reported when a path it needs is genuinely missing, so a working one is never flagged.

One warning worth repeating, which is now in the tool's own output: read a prefs file before you delete it. Plugins have been found keeping API keys and passwords in there in plain text.

Seven new tests, taking the suite to 518.

### 2.20.2 (2026-08-09)
The smaller findings from the same review, taking the ones that touch your credentials or quietly tell you something untrue.

The diagnostic snapshot of the plugin's settings handed back your Anthropic key and your InfluxDB password in plain text. It now says whether each is set and nothing more. The InfluxDB on/off setting read the word "false" as on, which is how a checkbox comes back once the dialog has been saved, so switching it off and saving did not switch it off.

Battery reporting had two faults pulling in opposite directions. A sensor that reports a separate "battery low" flag as the word "False" was read as flat, because any non-empty word counts as true — so healthy sensors appeared in the low-battery list. Meanwhile a reading of 255, which is the usual way hardware says "I don't know", was passed along as 255%, sorting comfortably at the healthy end of the same list. Both now read as unknown, which is what they are.

Saved notes could collide. The id was the clock in milliseconds, so two notes written in the same millisecond shared one, and deleting either deleted both.

The house audit counted every variable sitting at "false" as an empty variable. Since roughly half the flags in a house are false at any moment, that number moved with the weather rather than with anything needing attention.

If you use the optional per-token permissions file, writing `"scopes": "admin"` rather than `["admin"]` used to give that token five permissions named a, d, m, i and n — which is to say none at all, silently. It now reads what you plainly meant and says so in the log.

Eight new tests, taking the suite to 511.

### 2.20.1 (2026-08-09)
The middle tier of the same review. Nothing here is dramatic on its own, but a few would have been baffling to run into.

If you use InfluxDB, the settings dialog was close to unusable. The port field did nothing at all — the value was read from your secrets file first, and that read fell back to 8086 rather than to nothing, so it always had an answer and never got as far as the dialog. Anyone running InfluxDB on another port was quietly connected to the wrong one. The host field, meanwhile, insisted on an `http://` prefix that its own description tells you to leave off and that the code strips again a moment later, so entering the example given on screen made the dialog refuse to save.

A stray `true` or `false` where an ID belonged was being accepted as ID 1 or 0 in three more places. That matters most for folders, where 0 is a real destination rather than an obvious mistake.

A mistyped comparison in a state filter — `gte_` for `gte`, say — used to match everything rather than nothing, because there was nothing left to fail. It now matches nothing and says so.

When a tool that handles credentials failed, the error text was replaced with a pointer to the log, but the traceback beside it carried the same text word for word. The reply is now built from a short list of safe fields rather than by painting over the original.

Also: the go-between script no longer writes an HTML error page into the stream Claude reads, and answers the request properly when Indigo returns a 401 or a 500. A deleted webhook stops delivering events that were already queued. Readings of zero — a flat battery, no sun, nothing crossing the meter — are reported as zero rather than as "unavailable". And if the search index fails to build at startup it now retries, where before it stayed empty and silent until the plugin was reloaded.

Fourteen new tests, taking the suite to 503.

### 2.20.0 (2026-08-09)
Three real faults, all turned up by a full review of every module rather than by anything going wrong in front of anyone.

The first will have affected anybody who installed this plugin and was not me. The Anthropic API key is optional — the field says so, the tooltip says so, the help text underneath says so, and the plugin only warns when it is absent — and yet the Configure dialog would not save without one. So to switch on webhooks, or change the log level, or adjust anything whatsoever, you first had to invent a key for a feature you were not using. The check simply predated the key becoming optional and nobody had been back to it since.

The second is the sort of fault that hides behind its own documentation. When a script sent to Indigo never finishes, the plugin abandons it and is meant to turn away later script calls until it ends, with a message naming the one that is stuck. It never turned away anything. The lock it leans on is reentrant, and because Indigo runs every plugin call on a single thread, the next caller was always the same thread that got stuck, so it sailed straight through, took the output stream out from under the runaway still writing to it, and the plugin's real output could be lost until a reload. It now checks whether the abandoned script is genuinely still going, which means it says no while it is, and lets go by itself the moment it ends rather than staying stuck for good.

The third only bites if you use the InfluxDB history tools, but there it bites hard. When the check that confirms your device names exist ran into trouble, it announced that every name was fine and passed them straight into the query. The fix for exactly that had been written months ago and applied to a near-identical function that nothing calls, which is a neat reminder that a fix is only a fix where the code actually runs.

Eight new tests, taking the suite to 489.

### 2.19.2 (2026-08-07)
A toggle was reporting `value: 0`, which reads as "toggle to nought" and is nothing of the sort. The control-pages skill tells authors to put a `DeviceActionValue` of zero on every device action, so every generated page carries one on its toggles, and yesterday's release dutifully reported it. Only the brightness-style actions actually use that field, so the value now appears solely for those. Presentation rather than correctness, but a number that means nothing is worse than no number at all, because the reader quite reasonably assumes it means something.

### 2.19.1 (2026-08-07)
Yesterday's release could tell you what was on a control page but not what any of it did, which is really only half the question. Every element came back reporting no action whatsoever, including a light that plainly toggles when you tap it.

The culprit was Indigo's own constant. `FULL_PAGE_FLAGS` sounds like it asks for everything, but the second argument behind it is `ignore_actions` and it is set to true, so the server politely withholds the lot. Asking with different flags returns them. Each element now reports what tapping it does — the action, the device it targets, and the level for a set-brightness step — decoded through the same code tables the automation tools use, which were checked against live runtime dumps a few weeks back, so there is no second copy here to drift out of step.

It also now reports the client-side action. `1014` is how a thermostat or dimmer gets its popup, and without it a setpoint control looked exactly like a read-only sensor tile.

Worth saying how this was found, since it says something about the limits of a green test suite: the tests passed throughout, because they checked that the code used a particular constant rather than checking what came back. It only surfaced by generating a page, importing it, and reading it back to find a light that insisted it did nothing. One of the new tests then promptly found a bug in the fix itself, where a malformed action list arriving as text was being read one character at a time into ten imaginary actions.

### 2.19.0 (2026-08-06)
If you have control pages, Claude can now tell you what is on them. It could not before, and worse, it had been quietly implying it could — `get_control_page` carried a hopeful little branch that went looking for a page's controls "if this version of Indigo exposes them", and no version of Indigo ever has. So it returned an empty list every single time, and an empty list looks exactly like a page with nothing on it. You would have been told your page was bare and had no way of knowing you had been told nothing at all.

The cause is not a missing accessor, it is that control pages are the one part of Indigo the object model never reached. Indigo's own scripting guide is refreshingly blunt about it, saying they "didn't make it into v1", and the page object has carried its name, size and background but nothing about its contents ever since. The layout only became reachable through the raw server request added in 2.18.0, which is exactly what Indigo's own code uses to draw a page in the first place.

So the tool now returns the real thing: every element on the page with its type, position, size, caption, image, the live value it is displaying, and the device or variable or action group it points at. Anything pointing at something that no longer exists is flagged and counted, which is the genuinely useful part. A control left behind by a deleted device carries on drawing quite happily and nothing in Indigo will ever mention it to you. Page width and height had gone missing from the tool as well, and are back.

This tool only *reads* pages, and no plugin can write one, because Indigo has no API for creating page contents. It does not follow that nothing can, and an earlier draft of this note said so rather too confidently. A control page is XML underneath, so a coding agent can generate that XML, save it as a `.textClipping`, and you drag it onto Control Pages in the Indigo Mac client, which takes it in perfectly happily. Simon has already built a Claude skill that does exactly this — [indigo-control-pages-skill](https://github.com/simons-plugins/indigo-control-pages-skill), also bundled in his [indigo-claude-plugin](https://github.com/simons-plugins/indigo-claude-plugin) — so if you want a page *built*, that is where to go. This is the other half: reading the ones you already have, so you can ask which devices a page uses and what on it is now pointing at nothing.

### 2.18.0 (2026-08-06)
There is a tool in here whose whole job is to notice when Indigo grows a bit of API we have not wrapped yet, and for months it has been reporting "nothing new, nothing missing" with total confidence. It was telling the truth about the places it looked. It simply never looked everywhere. Indigo keeps most of its commands inside namespaces, `indigo.device` and `indigo.server` and a couple of dozen more, and those are what the audit walked. Five functions sit outside all of them, right at the top, so they were never once counted. A clean report meant "nothing has changed in the namespaces", which is a far smaller claim than the one I had been cheerfully reading it as.

The audit now walks the top level too, and all seven of the callables living up there are written into the frozen baseline, so if a future Indigo adds another one it will actually show up. Classes and modules are left out, or the reader would drown in churn from `indigo.Dict` and a handful of stray standard-library imports.

Closing the gap was worth doing on its own, but measuring it answered a larger question. Of the 448 callables across the namespaces, this plugin already used 446 — everything bar `indigo.host.browserOpen` and the `indigo.utils` helpers. There is no harvest left in the documented API. Those five top-level functions are the entire remainder.

So there is a new tool, `raw_server_request`, which opens the read side of them. It reaches Indigo's own internal command set, which is how Perceptive Automation's own code fetches the layout of a control page. It is undocumented and unsupported, and it may well stop working on a future Indigo, so it is fenced in accordingly: only names beginning with "Get" are allowed through, the mutating half of that API is not reachable from the tool at all, and a name that is not a Get is refused outright rather than tried to see what happens. Guessing at undocumented command names on a live server is not a game worth playing. It needs admin scope even though it only reads, because the right way to judge a tool is by what it can reach rather than by what today's guard happens to permit.

### 2.17.1 (2026-08-04)
If you restart your Mac, there is a moment where Claude is running and Indigo is not, and until now Claude used that moment to decide the plugin was unreachable. It would knock on the door, find nobody in, and put up "Could not attach to MCP server indigo-mcp" — and there it stayed until you noticed and dismissed it, even though Indigo had come up perfectly well twenty seconds later. On this machine the gap was twenty-three seconds, which is a very small window in which to be permanently wrong about something.

The proxy now waits. When it finds nothing listening it holds the door open for up to forty-five seconds, checking every couple of seconds, and connects the moment Indigo's web server appears. It only waits for that one thing — if the token is wrong, or Indigo answers with an error, or the connection hangs, it fails straight away as it always did, and an ordinary request never waits at all. A note goes into the log while it waits, so if it ever does give up you can see what it was waiting for.

### 2.17.0 (2026-07-25)
Nothing was reported broken. This came out of a systematic sweep of the whole plugin, and it turned up rather more than expected, so it lands as one batch in three parts.

The first part is answers that were quietly wrong. `log_message` had never worked: Indigo wants the log level as a number, a word is ignored without complaint, and the plugin had been sending the word — so every warning and error raised through that tool had been going into the log as an ordinary Info line, while the reply cheerfully said it had logged a warning. Worse, the changelog has claimed since 2.10.1 that this was fixed. It wasn't. The fix went into a copy of the function that nothing calls, and the test that was meant to guard it only ever checked that dead copy, so the suite stayed green for six versions over a live bug. There is now one place where levels are mapped, the unused copy is gone, and the test checks what Indigo is actually handed — confirmed by running it against the old code and watching it fail. The same broken helper was being written into every script `scaffold_automation_script` generated, including in the catch-all error handler, so a scaffolded script logged its own crash as Info. `query_event_log` would answer "everything before last Tuesday" with an empty list and a cheerful success, because it started looking from today and never got as far as last Tuesday. Renaming a device, enabling one, or resetting an energy total all reported back the value you asked for rather than the value the server ended up with, which is not the same thing when another plugin owns the device. And asking to optimise a single Z-Wave node would, for most devices on a typical system, quietly optimise the entire mesh instead and tell you it had done the one node.

The second part is calls that could freeze the plugin. Everything Indigo hands a plugin arrives on one thread, so a slow tool doesn't hold up its own request — it holds up all of them, and every device update too. The unhappiest case was a runaway script: the old code left a lock held forever, so every later attempt to run anything waited out its full minute or two and then blamed the innocent script that came next. That now fails immediately and says which run is actually stuck, and the health page reports it. Several other tools that could run for minutes have been given budgets, and where a budget cuts a job short they now say so plainly rather than returning a short answer that looks complete.

The third part is staleness. The cache only ever noticed changes Claude Bridge made itself, so a lamp switched at the wall, or by a schedule, or by another plugin, went on reading as its old state for up to five minutes — even though the plugin had been told about the change and had it in hand at the time. It now notices.

My thanks to the sweep for finding the `log_message` business, which I had believed fixed for a month.

166 tools. 439 tests.

### 2.16.2 (2026-07-25)
A fix for the fix below. The new reading of the machine's installed memory never actually ran inside Indigo, because the plugin runs with a trimmed-down PATH that doesn't include the folder `sysctl` lives in — so the call failed, was quietly swallowed, and the figure fell back to the estimate. `system_health` still read 7.5 GB on an 8 GB Mac. The three system commands are now called by full path. The reason it slipped through is worth recording: the 2.16.1 check was run outside the plugin, where the PATH is normal, so it passed while the shipped code did not.

166 tools. 424 tests.

### 2.16.1 (2026-07-25)
A fix for `system_health`, which had been getting memory wrong. It worked out total RAM by adding up some of the buckets `vm_stat` prints, and that sum leaves out compressed memory, so an 8 GB Mac was reported as 4.7 GB — and the gap widened the busier the machine got, because macOS compresses more under pressure. Wrong at exactly the moment you want the number. Free memory was off in its own way, reporting the free list rather than what is actually available, which made a healthy Mac look like it had 0.1 GB left and nowhere to go.

Total now comes straight from the machine, and used memory follows the same formula Activity Monitor uses, so the two agree. There is a new `used_pct` to save you the division. All of this came to light while working out why the server had rebooted, with the tool understating the Mac by nearly half in the middle of a conversation about whether to buy a bigger one.

166 tools. 422 tests.

### 2.16.0 (2026-07-23)
A simplification of the capability awareness from 2.14.0/2.15.0. Indigo already tells us what a device can do as a live property of the device itself, so Claude Bridge now reads that directly instead of carrying a pre-built catalogue. Same helpful behaviour — a "warm white" command to a plain dimmer is still refused with a plain reason — but it now works on any server for any device, is always current, and needs no data to maintain. It's also more accurate: where one plugin uses a single device type for both colour and white bulbs, the live reading tells them apart per device, which a type-level catalogue couldn't. The `list_uncataloged_devices` tool is retired along with the catalogue it reported on.

166 tools. 408 tests.

### 2.15.0 (2026-07-23)
A new `list_uncataloged_devices` tool — the companion to v2.14.0's capability awareness. It reports the plugin-owned device *types* on your server that have no profile in the catalogue yet, collapsing duplicates (nineteen Shelly plugs of one type show as a single uncatalogued type with a count and an example), so it's a tidy to-do list for keeping the catalogue current. Built-in and interface devices are left out.

167 tools. 413 → 414 tests.

### 2.14.0 (2026-07-23)
Claude now knows what your devices can actually do.

Indigo's scripting API tells an assistant a device's type and states, but not its capabilities. Ask to set a plain on/off dimmer to "warm white" and the old behaviour was to fire the command and relay a cryptic failure. Now Claude Bridge carries a capability catalogue — generated from your own estate — and two things follow. Asking about a device includes what it supports (colour, white, white temperature, setpoints). And a command the catalogue says can't work is refused up front with a plain-English reason: ask for RGB on a Fibaro dimmer and you get back "it supports on/off, status requests" instead of a mystery error. The refusal only ever fires when the catalogue positively knows a device lacks a capability — an uncatalogued device is never blocked, so control is never taken away, only made more honest.

Nothing to install and nothing leaves your Mac — the catalogue rides along inside the plugin as plain data.

396 → 413 tests.

### 2.13.2 (2026-07-23)
Battery readings that were never percentages are no longer read as percentages. Ecowitt sensors and the Universal Z-Wave Sensor report battery as a simple OK/LOW flag, and USB-powered presence sensors report a bare zero — the low-battery tools took all of these at face value and cried wolf about five healthy devices while the genuinely dying ones queued behind them. The tools now honour the OK/LOW flag and ignore a bare zero, so a low-battery alert once again means what it says.

396 → 401 tests.

### 2.13.1 (2026-07-23)
A one-line kindness. The `device_history` tool now warns you up front that SQL Logger column names are stored lowercase (`batterysoc`, not `batterySoc`) and that rows are sparse, so the first query lands right instead of returning a wall of bare timestamps.

### 2.13.0 (2026-07-23)
Search that speaks human.

Search now understands everyday words: "telly" finds the TV plug, "lounge" finds Living Room devices, "rad" finds the radiator TRVs, "socket" finds the plugs. Around thirty word groups, matched locally with no cloud service and nothing extra installed, and a device literally matching what you typed always still comes top.

`device_history` grew up too. Asking for a column that doesn't exist is now a clear error listing the real column names, where before it silently dropped them and handed back rows of bare timestamps. Under the bonnet the queries now range on the table's primary key instead of scanning an un-indexed timestamp column — the old way held a read lock for the whole scan and could stall the SQL Logger on the big tables. And if any records in Indigo's database file fail to parse, the automation tools now say how many were skipped instead of quietly under-reporting.

380 → 396 tests.

### 2.12.4 (2026-07-23)
Corrections to the automation decoder, settled by dumping Indigo's own runtime enums.

The word shown for a compound condition was inverted — what Indigo stores as 1 means "all must match" and 0 means "any may match", and the tool had them the other way round. Lock and unlock codes were also swapped (a trigger named "Lock … Front Door Unlock Code" turns out to unlock, which in hindsight the name was trying to tell us). And thermostat setpoint steps and utility steps (beep, energy reset) now decode properly — before this they showed as "unknown" and a trigger whose only job was a setpoint change looked like it touched nothing at all.

### 2.12.3 (2026-07-21)
A subtle one with wide reach. Read from inside this plugin, `dev.pluginProps` comes back empty for devices owned by *other* plugins — 197 of the 221 devices in this house. Every tool that serialised a device inherited that hole, and an empty read looks identical to "no properties set". Device serialisation now reads through `globalProps` first and says where the answer came from, and `find_conflicts` is no longer blind to the 137 devices whose address lives in plugin properties rather than the native field.

352 → 377 tests.

### 2.12.2 (2026-07-21)
Housekeeping to the shared `plugin_utils.py` (v1.3), refreshed across the estate: calling the timestamp filter twice no longer double-stamps every log line, the module imports cleanly outside Indigo, and a new shared `as_bool()` stops the string `"false"` counting as true.

### 2.12.1 (2026-07-17)
A small fix with sharp teeth. If a client sent a tool an argument it didn't recognise, the plugin used to ignore it and carry on with the default. That bit here: `enable_device` called with `enable=false` quietly re-enabled the device. Unknown arguments are now refused outright, with an error naming the ones the tool does accept, and `enable_device` takes `enable` as an alias for `value`.

349 → 352 tests.

### 2.12.0 (2026-07-03)
The big one — Claude can now read your automations, not just your devices.

Until this release a Trigger was barely more than a name. Claude could see one existed and what it was called, and that was all. Three new tools — `get_trigger_details`, `get_schedule_details` and `get_action_group_details` — now return the whole thing: the event settings, the conditions, and every action step in order, embedded scripts included. Where a step runs a linked script file, the path comes back decoded as well.

Two more build on that. `find_automation_references` answers "what actually uses this device?" by cross-checking Indigo's own dependency list against a scan of the automations themselves, and labels where each answer came from. `investigate_event` takes a device that changed and ranks what probably caused it, weighing how close each candidate was in time against whether it genuinely acts on that device. It gives you evidence and an order of likelihood, never a verdict.

You can make limited changes too. `update_trigger` edits a trigger's name, description and device or variable event settings, and `update_schedule` and `update_action_group` cover name and description. Schedule timing turns out to be read-only on Indigo 2025.2, so the tool tells you that instead of failing quietly. Enabling or disabling a trigger or schedule now takes an optional delay and duration as well, so "silence the motion trigger for half an hour" is one call and Indigo reverts it on its own.

All of it reads Indigo's own database file directly, read-only, and never writes to it. Parsing this house — 73 triggers, 38 schedules and 48 action groups — takes 32ms.

158 → 166 tools. 309 → 349 tests.

### 2.11.1 (2026-07-03)
A tidy-up pass that cleared the lower-priority items parked from the big reviews. All under-the-hood, nothing you need to do.

The ones worth knowing: searching or filtering on a numeric value now matches even when Indigo stored that reading as text (it usually does), so "find me thermostats set to 21" behaves as you'd expect. A runaway snippet of code — an accidental infinite loop — now times out and frees the web server instead of tying up a thread until the next reload. The short-term cache can no longer briefly hand back a stale answer if something changed at the exact moment it was fetching. Search results now update straight away after you add, remove or rename a device rather than waiting for the next refresh. And a couple of quiet edge cases: script backups can't tread on a similarly-named script's backups, and asking for "all devices of type X" now caps its answer on a very large house.

304 → 309 tests.

### 2.11.0 (2026-07-03)
This one came from holding the plugin up against the *whole* of Indigo's own API and asking what Claude still couldn't reach. Eleven new tools and a couple of things the plugin had been promising but not delivering.

The headline is **Z-Wave management**. Claude can now set a device's configuration parameters directly — the fiddly numbered settings that normally mean digging through the Indigo GUI and a device manual — so "make that motion sensor less trigger-happy" is a conversation, not a chore. It can also heal the mesh network, and (carefully, because these physically pair hardware) put the controller into inclusion or exclusion mode to add or remove a device. All of these are admin-only.

The rest fill in gaps: nudging a cooling setpoint up or down (heating already had this), asking what depends on a **trigger** before you delete it (schedules and action groups already had it), the full reflector status, and a tool that just tells Claude where your logs and history database actually live so it stops guessing.

Two nice extras. Claude Bridge now ships **quick-start prompts** — pick "how's the house right now", "review today's energy", "sweep the batteries", "something's stuck, help me fix it", or "tune a Z-Wave sensor" and Claude knows exactly where to begin. And your recent event log is now readable as a resource, so Claude can glance at what the whole house has been logging without a special request.

166 tools now, 304 tests.

### 2.10.1 (2026-07-03)
A follow-up batch working through the medium-priority findings from the same review. Fourteen were real and are fixed (about half of what was flagged turned out to be already-handled or harmless, and was left alone).

The one you'd actually notice: **low-battery alerts now see your whole house.** They only ever looked at one of the three places Indigo can store a battery level, which happened to be the one your Zigbee sensors don't use — so 43 of the 55 battery devices here were invisible to the alert. All three places are checked now.

The rest are the quiet sort: two on/off settings that could switch themselves back on when saved (a blank-looking value reading as "yes"), the log tool honouring the level you ask for instead of always saying "info", writing an empty value instead of the word "None" when you clear a variable, a couple of tools that used to claim success on input Indigo can't actually do (delaying an action group, looking up a plugin that isn't installed) now saying so plainly, the plugin-restart tool no longer freezing the web server while it waits, a week-vs-week energy comparison refusing a silly date range, the "is this variable still used" check erring on the side of caution when it can't tell, and the cache noticing a few more changes so it doesn't hand back stale lists.

299 tests.

### 2.10.0 (2026-07-03)
A deep-review fix batch — a full multi-agent bug hunt of the plugin, with every finding verified against the live system before anything was touched. Nine genuine faults came out of it, several of them tools that had never actually worked.

The headline one is subtle but mattered. When a tool hit an error it handed the failure back as a tidy little result rather than raising it, and the plumbing behind the scenes took that at face value — so an error could sit in the read-cache and be served back as a fresh answer for a minute, the health counters cheerfully recorded it as a success, and the careful "don't echo a sensitive tool's raw error to the client" safeguard never fired because there was no exception for it to catch. All three now do the right thing — errors are spotted, never cached, counted honestly, and a mail or webhook failure no longer leaks its host and login into a reply that can travel out over the reflector.

The `/health` page had a related slip — it listed live usage keyed by the raw bearer token, so anyone who could read it could read everyone else's token. Those are now shown as a short one-way fingerprint instead.

Four tools that looked fine but never worked are now fixed or gone. Nudging a dimmer up or down by a few percent called an Indigo method that does not exist — it now uses the real one. Asking "what depends on this schedule or action group before I delete it" always came back empty, which is exactly the wrong answer for a safety check — it now lists the real dependants. The two "enable / disable an action group" tools have been removed altogether, because Indigo simply has no such thing for action groups and they failed every single time (147 tools now, down from 149). And the energy summary tools used to invent a tidy row of zeros when the figures they wanted were not in the logs at all — they now say so plainly and point you at the live figures instead.

A few more: firing a Claude Event now actually delivers its data to the trigger (and the setup notes give the correct way to read it), the "refresh dependencies" tool no longer offers to restart Claude Bridge from inside itself (which would cut its own line mid-sentence), running two bits of Python at once can no longer scramble the plugin's output, and the installer now finds your Indigo version on its own rather than assuming one, and refuses to run from a copy that would delete itself. 292 tests.

### 2.9.1 (2026-06-15)
- **History timestamps now come back in your own time.** Indigo's SQL Logger stores every history row in UTC, while everything else you see — a device's last-changed time, the server clock — is local. So through the summer a `device_history` row read an hour early, which is exactly the sort of quiet error that turns into a wrong answer about when something happened. The tool now converts each row's timestamp to local time on the way out (daylight saving included) and says so in the result with `"ts_timezone": "local"`. The time window you ask for is unaffected — that still filters on the stored column.

### 2.9.0 (2026-06-10)
Ten new tools, all surfacing Indigo capabilities found by walking the live API namespace by namespace — plus the walker itself is now a tool, so the question "has an Indigo upgrade added anything we haven't bridged?" answers itself from now on (`audit_api_coverage` diffs the running server against a frozen baseline of 362 callables).

The one you'll actually use daily: **timed device actions**. `device_turn_on` and `device_turn_off` now take optional `delay` and `duration` arguments, so "fan on for ten minutes" or "turn that off in half an hour" is a single call using Indigo's own delayed-action engine — no scripts, no timers. A companion `device_remove_delayed_actions` cancels a pending timed action on one device without touching anything else's.

The rest: `reset_energy_accumulator` zeroes the lifetime kWh count on an energy-metering plug, `beep_device` and `ping_device` give you physical identification and reachability checks, `all_lights_off` / `all_lights_on` / `all_devices_off` expose Indigo's native broadcast commands (clearly labelled as reaching Z-Wave/Insteon/X10 devices only — plugin-owned devices don't hear broadcasts), and `delete_device_folder` / `delete_variable_folder` complete the folder lifecycle, refusing to delete a non-empty folder unless you explicitly say otherwise.

Under the bonnet, the `/health` endpoint now reports average and maximum **response size per tool** alongside latency — because the real cost of a chatty tool is how much Claude has to read, not how fast the server answers. 283 tests.

### 2.8.6 (2026-06-10)
A housekeeping release off the back of a full repo audit — nothing about how the plugin behaves day-to-day changes, but quite a lot about how safely it can be changed in future does.

The thing users will actually notice: **installs are much lighter**. The plugin's `requirements.txt` had accumulated around twenty packages over its life, of which the code only ever imported four — the rest (pandas and numpy among them, tens of megabytes of compiled code) were downloaded onto every machine for nothing. The list is now exactly the four that are used: `anthropic`, `pydantic`, `influxdb` and `jinja2`. Fewer packages means faster installs, fewer ways for the pip step to go wrong, and less third-party code sitting inside your Indigo folder.

The rest is guard-rails for development. The repo now runs its full test suite (grown from 176 to 213 tests), an errors-only lint pass and a docs-staleness check automatically on every push via GitHub Actions — so a change that breaks a tool, leaves a new tool unclassified in the security scopes, forgets a cache-invalidation entry or lets the README drift out of date now fails loudly instead of shipping. There's a new `CONTRIBUTING.md` with the full recipe for adding a tool, a couple of genuinely dead stub modules have been removed, the documentation now consistently says 139 tools (the capability summary had been stuck on 136 since before the webhooks release), the tool cache no longer keeps expired entries around for keys that are never asked for again, the webhook store re-asserts its owner-only file permissions when loaded (in case it was ever restored from a backup with looser ones), and `setup.py` is now called `install.py` — it was always a one-shot installer, never a Python packaging file, and the old name invited a `pip install .` that could never work.

### 2.8.5 (2026-06-09)
The follow-on to the reliability fix in 2.8.3, closing the last two ways the bridge connection could drop out from under you. The first was a near-cousin of the one already dealt with. A connection that has gone stale while sitting idle does not always fail the moment a request is sent, it sometimes fails a fraction later when the reply is read back, and the earlier fix only caught the first of those. Now both are handled. When Indigo's web server has clearly closed an idle connection and sent nothing back at all, the request plainly never ran, so it is safe to reconnect and send it again whatever it was. On top of that the proxy now does the sensible thing pre-emptively and opens a fresh connection if the old one has been sitting unused for more than ten seconds, so most of these never get the chance to happen in the first place.

The second was a different beast. After Indigo's web server reloads, the bridge's session can be quietly invalidated, and every request after that would come back with a "missing or invalid session" error until the connection was restarted by hand. The proxy now spots that particular error, quietly re-introduces itself to get a fresh session, and replays your original request, so instead of a wall of session errors you simply get your answer.

As before, none of this ever blindly repeats an action that might already have gone through — a failure that happens *after* a request was genuinely sent is still left well alone, so a light is never toggled twice or an event fired twice. It rides along inside the plugin but it is really a change to the little stdio proxy, so it takes effect the next time the bridge connection is started up, not on a plugin reload.

176 tests now.

### 2.8.4 (2026-06-09)
A tidy-up release off the back of the deep review — the lower-priority findings that were worth doing, none of them urgent. The biggest single change is a clear-out: about 1,700 lines of dead code have gone, including three "vector store" modules that hadn't been wired into anything for a good while (the search has been plain keyword matching for ages), a token-validation helper that was created at startup and then never actually used, and a phantom "access mode" setting that was read from a config field that doesn't exist, so it could never be anything other than its default. None of it was doing anything, and carrying dormant code around just makes the place harder to read — it's all recoverable from git history if it's ever wanted again.

Alongside that, a handful of small correctness and safety fixes:

- **TLS verification can only be turned off deliberately.** When you register a webhook, switching off certificate checking now requires a genuine "off" — a stray empty or oddly-typed value can no longer quietly disable it.
- **Boolean values behave.** A device on/off-style flag passed as a real true/false is now handled properly rather than slipping through and being read as a device ID, the enable/disable-a-device tool no longer treats the word "false" as "on", and a variable set to a boolean is now stored Indigo's way (lowercase `true`/`false`) so your triggers and conditions compare it the way you'd expect.
- **The read-only "resources" view now respects scopes.** It exposes the same read-only data as the read tools, so it now needs the same `read` permission rather than being reachable by a token with none.
- **A couple of smaller niggles** — the cache now refreshes after a schedule is fired directly (a fired schedule can move devices), and a strong exact-match search no longer claims it "truncated" results when it didn't.
- **Secrets in variables are treated more carefully.** If you keep a token or password in an Indigo variable, its full value is no longer written into the event log (the log line is shortened) — though do note the read tools still return variable values in full, so a read-only token can see them. There's a short note about this under [what a read-only key can see](security.md#what-a-read-only-key-can-see). The proper home for a real secret is `IndigoSecrets.py`.

171 tests now.

### 2.8.3 (2026-06-09)
A reliability fix for the bridge connection itself. Every so often the very first request after a long quiet spell — or the first one straight after the plugin had been reloaded — would come back with a "Connection error … broken pipe" rather than doing the job, and you'd have to ask again. The cause was in the little stdio proxy that carries requests to Indigo: it keeps one connection open and reuses it, which is the right thing to do for speed, but Indigo's web server is entitled to quietly close that connection once it has been sitting idle for a while (and a plugin reload closes it outright). When that had happened, the next request hit a dead line. The proxy already knew to reconnect and try again for harmless read-only calls, but it deliberately would not replay an action that might change something, in case it had already half-happened. The fix is to tell the two situations apart: if the request never actually made it onto the wire — which is exactly the case when the connection has gone stale — then nothing happened at the other end, so it is completely safe to reconnect and send it again, whatever the request was. Only a failure *after* the request had already been sent is now left un-retried. The upshot is that those occasional first-call hiccups simply heal themselves. It rides along inside the plugin but it's really a proxy change, so it takes effect the next time the connection is started up.

### 2.8.2 (2026-06-09)
A deep multi-agent review, run fresh against the new Claude release, going right through the plugin one lens at a time and then having a second set of agents try to knock down every finding before anything was acted on. The reassuring headline first — the security-critical core was gone over hard and held up. The SSRF firewall on the new webhooks, the connection pinning, the per-token scope layer and the secret-handling all stood up to a determined look, which is exactly what you want to hear about a plugin that can be reached from the internet.

What the review did turn up was a genuine correctness bug in the housekeeping tools, plus a cluster of smaller fixes worth having. The honest improvements this release:

- **The audit tools now tell the truth.** `audit_variables` used to flag very nearly every variable as "unreferenced", which made it worse than useless — act on it and you could delete a variable that was quietly running half the house. The cause was twofold: it only ever looked in one of the two Indigo script folders (so everything in your main "Python Scripts" folder was invisible to it), and it only matched variables used by their numeric ID, never by name. It now reads both folders, matches by name as well as ID, and cross-checks Indigo's own dependency list, so a variable used by a trigger, a schedule or by name in a script is no longer wrongly called unused. It is also now clearly labelled a *candidate* list and not a "safe to delete" list — a plugin that hard-codes an ID in its own source still can't be seen, so it tells you to double-check before deleting. The same both-folders fix flows through `find_conflicts` and `dependency_map`.
- **`write_script` won't lose your work.** If it can't write the safety backup first — a full disk, a permissions snag — it now refuses to overwrite the existing script and tells you, rather than ploughing on and leaving you with nothing. The write itself is now atomic too, so an interrupted save can't leave a half-written file.
- **The self-sufficiency figure is honest about gaps.** The energy summary used to treat a missing reading on a partial day as a zero, which could quietly inflate the self-sufficiency percentage, and it had no floor so an odd day could even show a negative. It now works the figure out only from days where it actually has both numbers, tells you how many days it used, and is clamped to a sensible range.
- **Searches return what you asked for.** A "minimal" device search was accidentally stripping out the device's own sensor readings, so a temperature sensor could come back with no temperature. And filtering a search by device type could come up short because the filter ran after the results had already been trimmed. Both fixed.
- **A few tidies on the new webhooks and config.** A busy webhook target can no longer cause a healthy one to be switched off, a corrupt saved entry can't turn a single-device watch into a firehose, the feature now defaults to off in every code path, and the InfluxDB toggle behaves itself when you open and save the config.

Two findings were deliberately left for a later release rather than rushed — a re-check on duration-gated webhooks at the moment they fire, and a tightening of the no-token case — both written up so they're not forgotten. 165 tests now.

### 2.8.1 (2026-06-09)
Hardening pass on the new Event Webhooks, off the back of a multi-agent adversarial review that tried hard to break it. The good news first — the egress firewall itself held: no way was found to make it POST to the LAN, loopback, the cloud-metadata address or the Indigo box itself, across sixteen different attack angles, and the signing and secret-handling stood up too. What the review did turn up was a handful of robustness foot-guns, all now fixed: `any_change` can no longer be quietly combined with a state condition (it would have ignored the condition). `max_fires` now counts only successful deliveries, so a flapping receiver can't make a subscription delete itself. The delivery queue is bounded so a storm of changes against a slow receiver can't grow memory without limit. The store is no longer rewritten on every dropped event. Shutting down or disabling the feature now cleans up its timers properly (no orphaned worker on reload, no stale event after a disable/re-enable). And turning off TLS verification now logs a clear warning about the risk. None of these were security holes — the feature ships off by default and the tools are admin-only — but they're worth having right before anyone leans on it. 63 tests now, including the adversarial battery.

### 2.8.0 (2026-06-09)
The big one — **Event Webhooks**, the feature that lets the home call out rather than only ever answering when you ask. You register a subscription ("the next time the front door opens", "if the battery drops below 20%", "when the garage stays open for ten minutes") and the plugin POSTs a signed JSON event to a web address you run, the instant the condition is met. That turns Claude Bridge from something you consult into something that can be wired into the loop — point the events at a little listener and have it act, notify, or hand the moment to Claude with the full context.

It ships **switched off**, and it is deliberately careful about where it is allowed to send. Webhook targets are **default-deny**: nothing can be registered until you add an approved host to the allow-list (in the plugin config, or `IndigoSecrets.py` `WEBHOOK_ALLOWLIST`, which is read first). Anything pointing at the Indigo box itself, your router, the rest of the LAN, or a cloud metadata address is refused outright — a private or loopback address can only ever be reached if you knowingly opt its range in as a CIDR (e.g. `192.168.1.50/32`). Every delivery is checked again at send time (so a target can't quietly re-point itself at something internal after the fact), the connection is pinned to the address that was checked, redirects are never followed, and every event is signed with HMAC-SHA256 so your receiver can be sure it really came from your plugin. The three new tools (`webhook_create`, `webhook_list`, `webhook_delete`) are all admin-scope.

There's a small reference receiver in `examples/webhook_receiver.py` that verifies the signature and prints each event, so you can see the whole thing working in a couple of minutes. To turn it on: Plugins → Claude Bridge → Configure → tick **Enable Event Webhooks** and fill in an allow-list. (Concept inspired by mlamoure's indigo-mcp-server, but written from scratch — that project ships no licence, so nothing was copied from it.)

### 2.7.3 (2026-06-08)
A small but genuinely handy search improvement. Asking Claude to "find all the lights" now turns up your dimmers and bulbs even when they're named "Lamp" rather than "Light", "find the plugs" turns up your Shelly and Tasmota sockets, "motion" finds the occupancy sensors, and "radiator" or "trv" finds the heating zones — the search now understands the *kind* of device, not just the words in its name. It's a curated set of synonyms matched to the device types you actually have here, and it only ever *adds* matches, so a proper name match always still comes top. Worth a note for anyone reading the code — the folder is called `vector_store` but there are no embeddings and no OpenAI key involved, it has been plain in-memory keyword search for a while now, and this just makes it a bit cleverer.

### 2.7.2 (2026-06-08)
- **Colours by name.** `set_color` now takes a colour as a hex code (`#FF8000`) or a plain name (`dodgerblue`, `tomato`, and 146 others, British "grey" spellings included), so you no longer have to work out three 0–255 numbers. The individual red/green/blue channels still work exactly as before.
- **The tool list documents itself.** The table of all 136 tools further up this README is now generated straight from the plugin's own code and grouped by what each tool is allowed to do (read, write or admin), so it can't drift out of date.

### 2.7.1 (2026-06-08)
- **Plugin versions report correctly.** `get_plugin_status` and `list_plugins` were showing `1.0.0` for every plugin (they were reading the wrong field). They now show the real version.

### 2.7.0 (2026-06-06)
A thorough security and robustness pass off the back of a full multi-agent review. The headline is that the optional per-token scope layer now does what it says on the tin.

- **Per-token scopes are properly enforced now (deny-by-default).** If you hand out a `scopes.json` token marked read-only, it really is read-only. Before this, a good number of the device, variable, schedule and script tools weren't classified and quietly fell through to the read bucket, so a read-only token could still change things. Every one of the 136 tools is now sorted into read, write or admin, anything destructive (deleting, running scripts, unlocking a lock, restarting a plugin) needs admin, and a token with an empty scope list or one that isn't listed at all is denied rather than waved through. There is also a startup self-check that shouts in the log if a newly added tool ever slips through unclassified. If you don't use `scopes.json` at all then nothing changes for you — your single Indigo bearer token still has full access exactly as before, gated by Indigo's own web-server authentication.
- **The file-handling tools now stay where they belong.** The script tools, the plugin-dev helpers and `find_large_files` are confined to the Indigo and script folders, so a stray or mistyped name can't wander off elsewhere on the Mac.
- **The proxy is gentler with your arguments.** A value like `true`, `null` or a code with a leading zero is left exactly as you typed it rather than being turned into something else, the connection timeout is more generous for long-running tools, and a dropped connection no longer risks running the same action twice.
- **`restart_plugin` will no longer restart Claude Bridge itself** — that only ever pulled the rug out from under the live session. Use the Indigo Plugins menu for that.
- **A long tail of smaller robustness fixes** — guarded number handling throughout (a blank or odd config field can't crash startup any more), a couple of threading tidy-ups, a brightness request of 1 now means 1 per cent rather than full, and the historical-analysis property suggestion talks to Claude properly (it had been silently falling back).
- **New test suite** — 75 tests covering the scope model, the proxy coercion, the state filters and the script-path safety, so these don't quietly regress.

No action needed on your part — update the plugin and carry on as before.

### 2.6.7 (2026-06-05)
- **A malformed argument can no longer stop the go-between script.** The proxy turns numeric-looking arguments into real numbers before passing them on, and its check for "is this a number?" accepted a value like `--5`, which then failed on conversion and took the script down with it. Odd values now fall through and are passed on as they are.

### 2.6.6 (2026-05-29)
- **`check_plugin_updates` works again.** It was handing Indigo the wrong kind of thing when asking about each installed plugin, so the call failed and the plugin id came back empty. It now reads the plugin records Indigo actually gives it.

### 2.6.5 (2026-05-29)
- **Restarting the plugin is cleaner.** Stopping mid-warm-up used to leave the text-search index's background worker running on its own, because the stop check looked at a flag that is only set once warm-up has finished — and mid-warm-up is the usual moment a restart lands. The worker is now signalled and waited for whatever state it is in, and it gives up early if a stop has already been asked for.
- **The Claude connection test at startup is now bounded.** It was an unlimited network call on the startup path, and could sit there for minutes. It gets ten seconds and no retries.

### 2.6.4 (2026-05-28)
- **`plugin_node_check_html` finds `node` again.** The plugin host runs with a short search path that doesn't include the folder Node is usually installed in, so the check couldn't start.

### 2.6.3 (2026-05-28)
- **Sleep and wake are noted in the log.** Claude Bridge answers requests one at a time and holds nothing open, so there is nothing to tear down when the Mac sleeps. The lines are there so a future "the tools went quiet between four and seven" can be matched against a sleep rather than hunted as a fault.

### 2.6.2 (2026-05-27)
Tool count 86 → 136. Three batches of work and one security fix, released together.

- **43 new tools covering the gaps in what Indigo already offers.** You can now delete, duplicate, rename, enable and re-file a device, delete and re-file a variable, and do the same round of housekeeping on schedules, triggers and action groups — each with a dependency check, so you can see what would break before you break it. The full sprinkler set arrives too (run, stop, pause, resume, next zone, previous zone), along with thermostat fan mode and fan-speed control by index or by step. Then a run of server-level odds and ends: speak, sunrise and sunset times, your latitude and longitude, the web-server address, deprecated elements, and cancelling every pending delayed action at once. Control pages can now be listed and read, and other plugins can be checked for updates.
- **7 plugin-development helpers.** Compare a plugin's installed copy against its source to catch a half-finished sync, force its dependencies to reinstall, read the versions of the libraries it bundles, check its XML against Indigo's naming rules, run `node --check` over the scripts inside its HTML, sweep its `plugin.py` for convention slips, and query the SQL Logger history for one device.
- **Fewer false alarms from the convention sweep.** The missing-loop-guard rule read the parameter name literally, missed annotated signatures, and knew only one way of writing the guard. It now recognises three, and only complains when the callback actually writes something back — a read-only mirror can't loop, so it no longer gets flagged.
- **A credential could reach the log.** Fixed.

### 2.6.1 (2026-05-27)
Released as part of 2.6.2. The convention sweep's missing-loop-guard rule stopped reading the parameter name literally, learned three ways of writing the guard, and only complains when the callback writes something back.

### 2.6.0 (2026-05-27)
Released as part of 2.6.2. Seven plugin-development helpers: compare a plugin's installed copy with its source, force its dependencies to reinstall, read the versions of the libraries it bundles, check its XML, run `node --check` over the scripts in its HTML pages, sweep its `plugin.py` for convention slips, and query the SQL Logger history for one device. Tool count 129 → 136.

### 2.5.0 (2026-05-27)
Released as part of 2.6.2. 43 new tools covering the parts of Indigo no tool reached yet: device, variable, schedule, trigger and action group housekeeping, the sprinkler set, fan mode and fan speed, server odds and ends, control pages and a plugin update check. Tool count 86 → 129.

### 2.4.3 (2026-05-25)
- **The plugin's own device no longer restarts for nothing.** It was re-establishing communication on any edit to the device, when the server name is the only field you can actually change.

### 2.4.2 (2026-05-23)
- **Every log line is stamped to the millisecond.** `[HH:MM:SS.mmm]` now leads each line, matching the rest of the CliveS plugins, which makes lining two plugins' logs up against each other far easier. There's a **Toggle Timestamps in Log** menu item if you would rather not have them, and Show Plugin Info tells you which way it is set.

### 2.4.1 (2026-05-23)
- **Credentials no longer leaked to subprocesses (secrets-policy compliance).**
  Up to v2.4.0 the plugin wrote `ANTHROPIC_API_KEY` plus the full InfluxDB
  credential set (host / port / username / password / database) into
  `os.environ` so the MCP server modules could read them via `os.environ.get(...)`.
  Two tool handlers shell out without an explicit `env=` (`system_tools_handler.py`
  and `scripting_shell_handler.py`), inheriting those credentials into every
  child process — a real leak.
- New `mcp_server/runtime_config.py` in-process config store. `plugin.py`
  populates it at startup and on every PluginConfig save. Downstream modules
  (`influxdb/client.py`, `openai_client/main.py`, `tools/historical_analysis/main.py`,
  `mcp_handler.py`) read via `runtime_config.get(...)` instead of `os.environ`.
- No behaviour change for users — the plugin starts, MCP tools work, etc.
  exactly as before. Subprocess leak gone.

### 2.4.0 (2026-05-22)
- **Six new MCP tools** exposing recently-verified Indigo APIs:
  - `fire_trigger` — execute an Indigo trigger directly by ID/name
    (`indigo.trigger.execute`). Complements `fire_indigo_event` which fires
    custom Claude-Bridge plugin events via the `claudeEvent` channel.
  - `get_reflector_url` — return `indigo.server.getReflectorURL()`.
  - `create_device_folder` / `create_variable_folder` — idempotent folder
    creation via `indigo.devices.folder.create()` /
    `indigo.variables.folder.create()`.
  - `execute_indigo_python` — run arbitrary Python in the plugin's Indigo
    context via in-process `exec()` (same pattern as `run_script` but for
    ad-hoc code strings). `mode='exec'` returns captured stdout/stderr.
    `mode='eval'` returns the expression's repr in `value`. **ADMIN scope.**
  - `execute_plugin_menu_item` — click a plugin's menu item under the
    Indigo client's **Plugins** menu via AppleScript GUI scripting.
    The only known way to fire a third-party plugin's `<MenuItem>`
    callback from outside (the `indigo.server.getPlugin()` wrapper has
    no menu API). Requires the Indigo GUI running on the host.
    **ADMIN scope.**
- New tool package `mcp_server/tools/scripting_shell/`.
- `scope_manager`: `fire_trigger`, `create_device_folder`,
  `create_variable_folder` classified WRITE. `execute_indigo_python` and
  `execute_plugin_menu_item` classified ADMIN.

### 2.3.3 (2026-05-18)
- **`run_script` now pre-injects `indigo` into the exec globals**, matching
  Indigo's GUI action runner. Scripts run via this tool no longer need an
  explicit `import indigo` at the top — bare `indigo.devices.iter(...)` works.
  Discovered when an ad-hoc device-create script for MQTTExplorerBridge
  failed with `name 'indigo' is not defined`. Fix in
  `mcp_server/tools/script_tools/script_tools_handler.py:run_script`.

### 2.3.2 (2026-05-12)
- **`ServerApiVersion` lowered 3.6 → 3.4.** Plugin uses `requirements.txt`
  auto-install (introduced API 3.4) but does NOT use the API 3.6 feature
  (`dict(indigo.triggers[id])`-style iteration on Trigger/Schedule objects).
  It serialises those by reading attributes one-by-one. Lowering the API
  floor extends compatibility down to Indigo 2023.2 / Python 3.11
  (was Indigo 2024.2). Verified by grep — no `dict()` calls on
  trigger/schedule objects anywhere in the codebase.
- README "Platform" / "Requirements" lines corrected: was overstated as
  "Indigo 2025.2 / Python 3.13" (which is just the dev environment). Now
  honestly reflects the API floor of 3.4 → Indigo 2023.2 / Python 3.11+.

### 2.3.1 (2026-05-12)
- **Docs sync** — README and `CAPABILITY_SUMMARY.md` brought up to date with the
  current tool surface. Tool count corrected from the stale "64" reference to
  the real 80. Categories expanded to cover the heating, energy, triggers /
  schedules, notifications, audit, and reporting groups that had drifted out of
  the previous categorisation. All log strings and config-dialog labels
  updated from `secrets.py` → `IndigoSecrets.py` to match the May-2026 rename
  policy.

### 2.3.0 (2026-05-10)
- **Standards-compliance pass** following the audit applied to all CliveS plugins
- **Version is now read dynamically from Info.plist** via `self.pluginVersion` (no separate Python constant)
- **Startup banner** via bundled `plugin_utils.py` — shows plugin name, version, ID, Indigo version, API version, architecture, Python version, macOS version
- **Show Plugin Info** menu item — re-runs the banner on demand with extras (MCP URL, Anthropic key status, InfluxDB status, access mode)
- **Trigger lifecycle fixed** — implemented `triggerStartProcessing` / `triggerStopProcessing` and rewrote `fire_claude_event()`. Previously called the non-existent `self.triggerEvent()` method which raised `AttributeError` silently, so `claudeEvent` triggers never actually fired
- **`deviceUpdated` self-loop guard** — plugin both `subscribeToChanges()` and writes its own `mcpServer` device states. Without the guard a future state write inside the callback could loop
- **Bearer token rotated out of source** — `indigo_mcp_proxy.py` now ships with a deliberately invalid placeholder. Real value comes from Indigo's IWS `Preferences/secrets.json` first, with `CLAUDEBRIDGE_BEARER_TOKEN` in `IndigoSecrets.py` as a fallback. Plugin patches the deployed copy at install time
- **Secrets handling rebuilt** using `importlib` pattern with `clives_secrets` module name to avoid shadowing Python's stdlib `secrets` module (used by `mcp_handler` for `token_urlsafe()`). Also now correctly sources `INFLUXDB_*` from `IndigoSecrets.py` (was PluginConfig-only)
- **PluginConfig.xml policy banner** at the top — explicit explanation of IndigoSecrets.py vs PluginConfig precedence + the keys this plugin reads
- **Auto-configure Claude Code opt-out** — new checkbox so users can disable silent rewriting of `~/.mcp.json` and `~/.claude/settings.json`
- `fire_claude_event` data serialisation fixed (was collapsing `0` and `False` to `""`)
- Bare `except:` in `mcp_server/common/vector_store/validation.py` changed to `except Exception:`

### 2.2.0
- Prior release.

### 2.0.0 (2026-04-05)
- **64 MCP tools** (up from 23): added Scripts (5), Memory (4), Event Subscriptions (5), Audit (7), Home Intelligence (7), plus `find_conflicts` and `home_status_report`
- Script tools with auto-backup on write
- Persistent memory store (memory.json) — `remember` / `recall` / `forget`
- Push-model event subscriptions via ring-buffer fed by `deviceUpdated` / `variableUpdated` callbacks
- Audit tools: `audit_home`, `find_devices_in_error`, `find_low_battery`, `find_stale_devices`, `audit_variables`, `dependency_map`, `find_conflicts`
- Home intelligence: `home_status`, `energy_status`, `heating_status`, `security_status`, `home_status_report`
- Energy intelligence: reads SigenEnergyManager daily log files (`energy_log_days`, `energy_daily_summary`, `energy_compare`)
- `variableUpdated()` callback added. `deviceUpdated()` extended to queue all non-mcpServer state changes
- Fixed `Scripts` folder resolution — prefers `Scripts` over legacy `Python Scripts`

### 1.2.0 (2026-04-02)
- Zero-config install: plugin self-configures Claude Code on first enable
- `_setup_claude_code_integration()` in `startup()`: copies bundled proxy to `Scripts/`, patches Bearer token, updates `~/.mcp.json` and `~/.claude/settings.json`
- `setup.py` at repo root for CLI/advanced users
- Proxy (`indigo_mcp_proxy.py`) now lives inside bundle — single source of truth
- Auto-creates Claude Bridge device on first startup — no manual "New Device" step

### 1.1.1 (2026-03-24)
- Fixed `get_devices_by_state`: now searches full device data including top-level properties (e.g. `heatIsOn`, `onState`)
- Fixed `get_devices_by_state` crashing when proxy coerces `state_value` from string to bool
- `get_devices_by_state` schema changed to flat `state_key` + `state_value` string params (avoids object type validation issues)

### 1.1.0 (2026-03-24)
- Added `device_control` tool: find and control a device by name in a single MCP call (~1s vs ~5s)
- Search results now slim by default (id, name, state, score only). Use `detail="full"` for complete config
- Fixed `get_device_by_id`, `get_variable_by_id`, `get_action_group_by_id` rejecting numeric IDs
- Proxy: added `proxy_elapsed_ms` timing to all tool call responses
- Reduced vector store sync log verbosity

### 1.0.3 (2026-03-24)
- API key field can now be left blank if `IndigoSecrets.py` provides `ANTHROPIC_API_KEY`
- Fixed config save erroring when API key field is blank but IndigoSecrets.py has the key
- Added `indigo_mcp_proxy.py` to repository

### 1.0.2 (2026-03-24)
- Renamed from "MCP Server" to "Claude Bridge"
- Replaced OpenAI/Voyage AI with Anthropic Claude API throughout
- Fixed text search: LLM query expansion disabled (broke substring matching)
- Proxy: persistent HTTP keep-alive connection
- Proxy: automatic type coercion (string → int/float/array)
- Proxy: MCP protocol version translation (2025-11-25 → 2025-06-18)
- Removed all third-party AI service dependencies

### 1.0.1
- Initial release with OpenAI + Voyage AI embeddings

---
