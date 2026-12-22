---
title: Security in detail
nav_order: 13
parent: Technical notes
---

# Security in detail

The short version: the work happens on your Mac, nothing new is opened to the internet, every tool
is classed read, write or admin and a key gets only the class it was given, and the things that
cannot be undone are off until you turn them on.

- **The work stays local.** Searching and control all happen on your own
  Mac. What leaves it is your conversation with Claude, and anything you ask
  Claude to send out: an e-mail (admin keys only), a Pushover notification to
  your own devices, and event webhooks, which are off until you turn them on
  and can only reach the addresses you allow.
- **Nothing new is opened on your network.** Everything travels through Indigo's
  own web server on its existing port, protected by Indigo's own access key.
  If you have an Indigo Reflector, it carries the same address for use away
  from home.
- **Permission levels.** Every tool is classed as read, write, or admin. A
  read-only key really is read-only. Deleting things, running code, locking
  and unlocking, sending e-mail, zeroing an energy total and the other things
  that cannot be taken back need the admin level, and so does any tool that is
  not classified. But a **write** key can run
  any action group and fire any trigger or schedule, and those run whatever
  they contain. The [confirm step](#the-confirm-step) holds the ones that
  reach a lock, a door or a device you listed, but it does not cover every
  route. See [what a write key can do](#what-a-write-key-can-do).
- **Careful by default.** Dangerous operations refuse ambiguous input rather
  than guessing, deletes that can cascade make you say so explicitly, and
  the plugin checks its own permission setup every time it starts.

---

## Scopes

Every tool is in exactly one of three sets in the plugin's own source: **read** (pure queries),
**write** (changes Indigo state) and **admin** (destructive, irreversible, code execution, plugin
lifecycle, physical security, data leaving the house). A tool that is in none of them is treated as
admin, and the plugin checks that classification against its
registry every time it starts. One action of a tool can need more than the tool itself:
`device_control` is a write tool, but its `reset_energy` action, which zeroes a kWh total for good,
needs admin. So does switching a lock with `device_control`, because turning a lock on or off is
locking or unlocking it, which `lock_control` keeps for admin, and so does switching a virtual
device group (Indigo's own Virtual Devices) that has a lock in it, or whose settings cannot be read.
Which key has which scopes is `scopes.json` under Preferences, described on the
[Settings](configuration.md#giving-each-key-its-own-permissions) page. **Without a `scopes.json`, every
key has every scope**, admin included, and the Event Log says so each time the plugin starts. Once
the file exists, a key it gives no scopes (an empty list, a missing `scopes` entry, or a key it does
not name when there is no `default_scopes`) is shown nothing: no tools, no tool list, no prompts, no
resources and no tool explorer page. The full list is the [Tool reference](tools.md).

## What a write key can do

A write key changes things in the house: it switches devices, sets variables and thermostats, and
enables and disables automations. It can also run any action group, fire any trigger and run any
schedule now, and those run whatever they contain. When the [confirm step](#the-confirm-step) is on,
Claude Bridge reads the steps first and holds the call if they act on a lock, a garage or door
controller or a device you listed, or run a script. But a write key can still reach a door in ways
the step does not see: by setting a variable or switching a device that one of your triggers
watches, or by enabling or changing a trigger so that Indigo fires it later. The full list is under
[what the step does not cover](#what-it-does-not-cover).

So give a phone, a tablet or anything you would not trust with the front door a **read** key, or
keep the automations that open the house out of its reach (a separate Indigo install is the only
hard boundary, because Claude Bridge cannot hide one action group from a key that may run action groups).

## Deletes

Deleting a device, a variable, an automation or a folder needs two things at once: the tool call
must say `confirm=true`, and *Allow Claude to delete devices, variables and automations* must be on
under Configure. It is off by default. A folder with things still in it is refused unless the call
says the contents are to go too. Putting the Z-Wave controller into exclusion mode
(`zwave` with `action="enter_exclusion"`, or the same command clicked in the Indigo client's menus
with `execute_client_menu_item`) is behind the same two conditions: it removes the next device whose button is pressed from the network, and getting it back means pairing it again. So is clicking
*Edit > Delete* with that tool, which deletes whatever is selected in the client.

The setting covers the delete tools, not every way there is to delete. A key with admin can run Python
(`execute_indigo_python`) and scripts, and that code can delete an object with the setting off. It can
also choose a menu item, in the Indigo client or of another plugin, and one of those may delete
something: only the two named above are held back. The only way to rule it out is to give the key no admin.

Indigo takes more with a delete than it says. Measured on real Indigo:

- Deleting a device or a variable also deletes the triggers that watch it, a schedule with a condition
  on it, and an action group whose only step uses it. Deleting an action group deletes a trigger whose
  only step runs it. (Indigo 2025.2.) An automation with other steps as well may stay and lose that
  step. That was not measured.
- Deleting a device in the Indigo client or from a script can also delete every other device in its
  group, such as the motion, light and temperature devices of one sensor. (Indigo 2026.1.)
  `delete_device` deletes only the device it is given. On an older Indigo that cannot do that, it
  refuses and names the rest of the group.
- A copy of a device joins its original's group, so deleting the copy could delete the original.
  (Indigo 2026.1.) `duplicate` takes the copy out of the group, and says so if it could not.

So when `delete_device`, `variable_delete`, `delete_automation` or `delete_folder` is refused for want
of `confirm=true`, the refusal names the triggers, schedules and action groups that will go or lose a
step, the control pages that refer to the object, and the grouped devices that stay. A reply names up
to ten of each and gives the count. If Claude Bridge could not look something up, it says so. A delete
that goes ahead compares the devices, variables, triggers, schedules and action groups that are left
with those that were there before, and lists the others that went under `also_deleted`, up to 50 of
them with the count. Control pages are not compared. The reply's `confirmed` says whether what you
asked for was itself seen to go. When it is false, Indigo took the request and a second later still
listed the thing, or Claude Bridge could not read what was left. On a busy Mac that may only be slow,
so look again before asking a second time.

`delete_folder` with `delete_children=true` refuses a device folder when a device in it is grouped with
one outside, because Indigo gives no way to keep the one outside. It also refuses when it cannot read
the groups, or when reading them takes too long.

`delete_script` is not behind them. It moves the script to `_backups/_archived/` in the script
folder, where it can be taken back by hand, and nothing is lost. Archiving a script a schedule or
trigger runs does stop that automation until the script is put back, so it needs admin.

A tool another plugin provides is behind the same two conditions only when its manifest says
`"destructive": true` (see [Plugin-provided tools](providers.md)). The delete setting covers Claude
Bridge's own deletes and those tools, and nothing else: a provider tool that does not declare itself
destructive is that plugin's own business.

## The confirm step

A key's scope says who may do something. It cannot say whether a particular unlock was asked for
by you or by text Claude read: a variable's value, a device description, a log line or a web page.
That second case is a prompt injection, and the confirm step is the guard against it. It is on when
you install the plugin, and you can turn it off under Configure.

When a call is held, nothing happens. The reply carries `confirmationRequired: true`, a token, the
instruction to confirm only if the user asked for that action in their own message, what the call
acts on (`object` and `object_id`), the exact `arguments` that will run, and for an automation a
short `acts_on` list of what its steps reach. Claude then calls `confirm` with the token, and the call
runs. You are not asked anything.

If you would rather be asked, tick **Ask me each time, not only Claude**
([Settings](configuration.md#confirm-step) says what it does and which clients take notice). It marks
the `confirm` tool with `anthropic/requiresUserInteraction`. Without it, "always allow" lets Claude finish
the confirm step by itself, which is what most people want at home and may not be what you want for a
front door.

### What it checks

A device is held when it is a lock, a garage or door controller (Indigo's `Lock`, `GarageController`
and `DoorController` sub-types, however they are spelt, or a device whose settings say it is a lock),
is marked `MCPMustConfirm`, or is in the *Also confirm these devices* list in Configure. These tools
are checked:

- `device_control`: switching, dimming or colouring a held device. Polling it, beeping or pinging it,
  and zeroing its energy total are never held up. The one exception is a virtual device that runs
  an action group or a script to answer a status request (see below).
- `lock_control`: every call, whatever the lock. A device that cannot be a lock, such as a lamp, is
  refused.
- `thermostat_control`, `speed_control` and `sprinkler_control` on a held device.
- `execute_device_action`: when its device is held, or when its settings (`props`) name the id of a
  held device or of an action group that would be held if it ran. The id is found on its own, in a
  list, in JSON text or as the name of a setting. An id inside a substitution such as
  `%%d:123456789:onOffState%%` only reads the device, so quoting a lock's state in a message holds
  nothing. A plugin action that reaches a device without naming it in its arguments cannot be seen.
- `all_devices`: when one of Indigo's own (non-plugin) devices that the broadcast reaches is held.
  The reply lists them.
- `action_execute_group`, `fire_trigger` and `execute_schedule_now`: when the steps act on a held
  device, run a script, run action groups nested more than five deep, or cannot be read. A step
  that switches the whole house (*All Off*, *All Lights On* or *All Lights Off*) is judged as
  `all_devices` is, and a device step whose kind Claude Bridge does not know and that names no
  device is held. So is an automation whose condition is a script, because Indigo runs that script
  when it checks the condition.
- `fire_indigo_event`: when any Claude Event trigger it would run is held for one of those reasons.
  The reply names the triggers.
- `duplicate`: copying a trigger, schedule or action group that would be held if it ran. A copied
  trigger or schedule is switched off, but `set_enabled` (below) could switch it on with no check,
  so the copy is checked when it is made. Copying a held device is held too, because the copy has a
  new id that is not on your list: add it there if it should be held as well. So is copying a
  virtual device that would be held if it were switched.
- A tool from another plugin, when that plugin asks for the step in its manifest (see
  [Plugin providers](providers.md)).

**Virtual devices.** A device made by Indigo's own Virtual Devices interface stands in front of other
things, so the step looks behind it wherever it is switched: by one of the tools above, by an
automation's step or as a member of another virtual device. It is held when the action group it
would run would be held, or when a device in its group is. On, off, toggle and a status request each
have an action group of their own, and only that one is followed. Two cases follow more. A switch
that undoes itself later (`device_control` with a `duration`, or an automation's step set to turn
back by itself) is judged by the on and the off group. A toggle is judged by all three unless
the device's *Supports Toggle* box is ticked and names a group. For any other action all of them
are, except that interface's own *Update Device Group Saved States* and *Set Virtual On/Off Device
State*, which only write states down and run nothing. A virtual sensor is a script of yours, so
asking it for its status, or telling it to update, is held as any script is. A virtual device whose
settings cannot be read is held. The reply says what it would run, for example: it runs the action
group 'Open Up', which runs a script.

Claude Bridge works out what a call acts on the same way the tool does, once, before it decides. A
name, some of the words of a name that no other device comes close to, or an id written as `123.0`
reaches the same device either way. The call then
runs, or waits for its token, with that object's id, so a name cannot come to mean something else
before it is confirmed. An argument that names nothing is refused and nothing runs. So is a
command that would go nowhere, because the device is disabled or its plugin is stopped. If the lookup
itself fails (the search is not answering, say), the call is refused with that reason and nothing
runs, so Claude can try again. For a call that had been confirmed the token is spent, so the reply
says that nothing was done and to make the original call again if it is still wanted. If Claude
Bridge cannot read an automation's steps, the call is held.

- A token works once, only for the key it was issued to, and expires after two minutes, counted on
  a clock that keeps going while the Mac sleeps.
- The confirmed call is checked again as itself (rate limit, scope, the delete gate, its
  arguments), so `confirm` grants nothing the original call lacked. A confirm turned away by the
  rate limit keeps its token for the retry.
- A refused confirm (a wrong key, an expired or unknown token) goes in the change log.
- Indigo 2026.1's own MCP server uses the same design, so a client sees one convention.

### What it does not cover

The step looks at the call in front of it, not at what that call sets off later. These are outside
it on purpose:

- **Code.** `execute_indigo_python` and `run_script` run any Python, which can reach any device,
  `write_script` writes a script that one of them, or a trigger, can then run, and
  `raw_server_request` sends a request straight to the Indigo server (Claude Bridge passes only
  requests whose names start with `Get`).
- **Menu items.** `execute_plugin_menu_item` and `execute_client_menu_item` do whatever the menu
  item does. `execute_client_menu_item` will not click anything in the Apple menu, Quit, an item
  in the Indigo menu that stops or starts the server or connects to another one, or Claude
  Bridge's own submenu. Nothing over MCP could undo those.
- **Writes that make a trigger fire.** `variable_update` on a variable a trigger watches, or
  switching a device that is not held but that a trigger watches, fires the trigger through Indigo
  with no check. `set_enabled` and `update_automation` can enable a trigger or schedule, or change
  what starts it, so that Indigo runs it later.
- **Other plugins' devices that run things.** Only Indigo's own virtual devices are followed. A device
  from another plugin can run an action group or switch other devices when it is switched, and
  Claude Bridge cannot tell. Put such a device on the *Also confirm these devices* list.
- **Ids filled in at run time.** A plugin action whose setting is a substitution, such as
  `%%v:123456789%%` where it expects a device, acts on whatever that variable holds when it runs.
- **Other changes.** `remove_delayed_actions` can cancel a delayed step, such as a lock that relocks
  itself after a few minutes. `zwave` changes a Z-Wave device's settings, which can include a
  lock's. `enable_device` needs only a write key, and can stop Indigo talking to a lock, a garage
  controller or a leak sensor until it is enabled again.
- **Tools from other plugins** that do not ask for the step in their manifest.
- **Recent edits in the Indigo client.** The steps are read from Indigo's database file, which the
  server writes a few minutes after a change, so for those minutes an automation is judged on its
  old steps. While that file fails to read, or has gone missing, every automation call is held.

What that means for you: every route in the code and menu groups needs admin. So for a key with
admin, such as the one Claude Code on your Mac usually has, the step is a second look at requests
that go through the named tools, which makes a mistaken or injected unlock much less likely, not
impossible: the same key could reach any device with Python. It is a real barrier only for a key
without admin, and even then a write key can reach a door through the indirect routes above if
your automations allow it. Give a key only the scopes it needs (see
[Settings](configuration.md#giving-each-key-its-own-permissions)), and give anything that reads text
you do not control a read key. The step relies on Claude judging where a request came from.

## Running code

`execute_indigo_python` runs arbitrary Python inside the plugin's Indigo context. It is admin scope,
and it is full code execution on the Indigo server: give an admin key only to a client you would
trust with a terminal on that Mac.

`run_script` runs a script inside Claude Bridge's own plugin host too, not in a process of its own
as Indigo runs a script file. A module the script imports stays loaded for later runs, so an edited
helper module may not be read again until Claude Bridge restarts. After each run of either tool
Claude Bridge puts back the module search path, the output streams, the root logger's handlers and
level, any logger the run switched off, the working folder, the default network timeout and the
environment, and the reply names what it put back. It undoes only the changes the run made to the
search path, the streams and the handlers, so what another part of the plugin changes there
meanwhile stays. Anything else the code changes in the plugin's process lasts. Both tools capture what their own code prints, and the error report of any of the following
that fails: the run itself, a thread it starts (a `threading.Thread`, a `Timer`, and threads those
start), and work it hands to a thread pool (`ThreadPoolExecutor.submit` or `map`, and
`asyncio.to_thread`). Work handed to a pool is captured task by task for the run that handed it in,
so a pool a helper module keeps between runs sends each run's output to that run's reply. When a
pool task fails, its error report goes into the reply even if the script never asks for the
result. A thread still running after the run ends prints to the plugin's own output from then on.
What other parts of the plugin print, including work they hand to a pool the run started, never
reaches the reply. Two things are not captured: a thread started with the low-level
`_thread.start_new_thread`, and work handed to a pool by a thread that is not the run's own. A
run that goes on in the background belongs to the key that started it, and only that key can
collect its result. If Claude Bridge stops while a run is going, the run is cut off, and the Event
Log and the change log say so. Claude Bridge keeps about the first million characters a run prints and counts the rest, so a loop
that prints for ever cannot fill the Mac's memory. The reply gives the full count, and `/health`
shows an admin key how much a run still going has printed.

A `regex` condition in a `state_filter` (on `list_devices`, `search_entities` and the like, and in
`webhook_create` conditions, which run again on every change of the device they watch) runs on
Indigo's one web server thread, and Python cannot stop a pattern that runs too long. So Claude
Bridge checks every pattern before it runs and searches only the first 200 characters of each
value. The check reads the pattern with Python's own parser and allows only what it knows how to
cost: plain characters, classes such as `[a-z]` or `\d`, the dot, the anchors `^`, `$`, `\A`,
`\Z`, `\b` and `\B`, groups (capturing, non-capturing, and flag groups such as `(?i:...)`),
alternatives with `|`, and greedy or lazy repeats (`*`, `+`, `?`, `{m,n}`). Everything else is
refused by name: back-references, conditionals, lookahead and lookbehind, atomic groups and
possessive repeats, and anything a later Python adds. It also refuses a pattern longer than 100
characters, a count above 1000, and a repeat of something that can match nothing, such as
`(?:)*` or `(a?)+`. It then works out, for one starting point in the text, an upper bound on the
ways the search can go and the characters each way must test: repeats one after another
multiply, alternatives add, a group repeated n times multiplies its own cost n times over, and a
repeat such as `[a-z]{20}` counts the 20 characters it must test before it can end. A class
that lists characters beyond U+FFFF (emoji and the like) is slower, because the engine tests
each of them in turn. So a class may list at most 8 of them, and each one is charged, twice under
`(?i)`, which is more than the engine spends and so errs on the safe side. A pattern over the
limit is refused. One saving is allowed, because it can be proved: a repeat of one kind of character followed by a
character it can never match (`[a-z]+ `, `colou?r`, `\d+\.`) can end in only one place. It is
given only when the check can prove the two never match the same character, letters beyond the
Latin alphabet included, so never under `(?i)`, inside a group that sets a flag, or with a class
too wide to check. In practice one `.*` in the middle of a pattern is fine and two are refused, so
`.*door.*` and `^(Kitchen|Hall|Landing) .*Light$` work and `.*kitchen.*light` does not, and a
repeat of varying length inside another repeat works only when each round ends at such a
character, as in
`(\d+\.){3}\d+` or `^([0-9A-Fa-f]{2}:){5}[0-9A-Fa-f]{2}$`. A number such as `^\d+(\.\d+)?$` is
refused for that reason, and the refusal suggests `^-?[\d.]+$` or the `gt`, `lt` and `eq`
operators instead. The bound covers one starting point, and the search tries up to 201, so the
limit itself was set by timing rather than worked out. A test generates 20,000 patterns across
everything the check allows, nesting, flags, empty alternatives and classes of characters beyond
U+FFFF included, climbs from them towards slower ones, and times each against awkward
200-character values: ordinary English, text in other alphabets, and, for the last three characters
or classes in the pattern, runs of the last character each one lists. It fails if any takes 50 milliseconds. That is a
search, so it shows the limit holds for every pattern it tried, not for every pattern there is.

When `execute_indigo_python` or `run_script` fails, the reply keeps its traceback, output and
error text, so Claude can see what went wrong without going to the event log. Any credential
value that appears in them is replaced with a marker such as `[redacted MQTT_PASSWORD]`. Claude
Bridge knows the values from the settings in `IndigoSecrets.py` whose names mark them as
credentials (the names listed under [Credentials in replies](#credentials-in-replies), and in that
file also SIGN, AUTH and PRIVATE, and names run together in either case, such as `HUBPASS2` and
`openaikey`), from Indigo's own API keys, and
from its own credential settings. It finds a value as it is written, percent-encoded in a web
address, escaped in JSON text or Python's own notation, in base64 of the value alone, or, for a
number of six digits or more, held as a number. A value put into base64 together with something
else, or cut into pieces, is not found. The password of a login inside a web address counts
under any setting name. Addresses, usernames and email addresses are
left alone, as are values shorter than six characters. A setting that `IndigoSecrets.py` works out
when it runs cannot be known in full, because the file is read and never run. Text of six
characters or more in it is blanked when it can be the value or a piece of it: joined with `+`, a
fallback after `or` or in `get()`, or only decoded or stripped. Text given to any other call, such
as the name of a keychain entry, is not. The event log names the setting once. Settings written
in the other usual ways are read too: with a type beside the name, inside a dictionary, a list or
a class, joined with `+=` or `join()`, or set by key (`HUB["password"] = ...`). The event log says how
many credential settings were read and how many skipped, and never what one holds. The whole output is checked before it is cut to length,
so a value that straddles the cut is not left half shown. If the values cannot be read, the reply
falls back to a bare "see the event log", and a failed run's output is withheld. The other
sensitive tools (email, notifications, webhooks, script creation) return that bare message on
failure, except where the call was refused before anything was done, and then the reply says why.

`send_notification` and `send_email` hand the message to the Pushover and Email+ plugins, which
report nothing about delivery. A success means handed over, not received. Both refuse when that
plugin is not enabled and running. A notification is handed over without waiting for the Pushover
plugin's answer, so if that plugin refuses it, only the event log says so. An email is waited for, up to
3 seconds. After that the reply says that it was handed over and not yet answered, and how it ended is
written to the event log and the change log. The 3 seconds hold only if Indigo lets the plugin carry
on while it sends the email, which has not been measured. `send_notification` accepts only priorities -2 to 1, so a key
cannot send Pushover's emergency priority, which repeats every ten minutes for up to a day.

## Credentials in replies

A device's settings, a plugin's saved settings (`get_plugin_status` with `include_prefs`), the
settings of a plugin's step or event in an automation, and the settings Indigo keeps on variables
and action groups can hold passwords. Claude Bridge replaces
each of those values with `********` before any reply leaves it, for every key, admin included. One
rule decides, and it is the same for the replies, the event log line of a plugin action, the
history tools and the change log.

**By the plugin's own word.** A value is hidden when its plugin marks the field `secure` in
`Devices.xml`, `Actions.xml`, `Events.xml` or `PluginConfig.xml`, in the JSON form of those files,
or in a template file they bring in. A disabled plugin's fields count too. When a plugin's list
cannot be read, only names can be judged, and `get_plugin_status` says so.

**By its name.** Words such as password, passkey, pincode, secret and token hide a value anywhere in
the name, and so do HomeKit's `setupCode`, `setupUri`, `setupPayload` and `qrCode`. The short words
(pass, pin, key, pwd, psk, pw, logins, cookie, otp, signature) count as a word of their own, or run together
with a word that makes them plain (`wifipass`, `mqttpass`, `dbpwd`), so `apiKey` and
`userPin` are hidden and `pingInterval`, `signalThreshold`, `bypass` and `gpioPin` are not. The same
rule also hides a few ordinary names, such as `pinNumber`, `keyFobBattery` and `lastKeyPressed`. In
the settings of an action a plain `code` is hidden too, and in any settings the code of a door, a
lock, an alarm or a pairing (`doorCode`, `userCode`, `alarmCode`, `pairingCode`), but not a
`postCode`, an `errorCode`, an `irCode` and the like. A long picture under such a name reads
`[image, 5120 characters]`.

**By its shape.** It looks
inside nested settings (Indigo's own dictionaries and lists included), lists of them, and text
holding JSON, whether stored as text or as bytes, so a list of camera logins loses each password
and keeps each user name. In a web address such as `rtsp://user:pass@camera/stream` it hides the
`user:pass` part and keeps the rest, even when the password holds a `/` or an `@`. A password
made only of digits and followed by a `/` reads exactly like a port number, so it is left alone. In
`http`, `https` and `rtsp` addresses a name on its own before the `@` is hidden as well, because it
is as often a key, and so is a credential after the `?` (`?key=`, `?token=`, `?appid=`), in a
connection string (`Server=x; Password=y`, with the value in quotes or braces or without) and in a
command (`--password=y` or `--password y`). What follows
`Authorization:` is hidden up to its closing quote or the end of the line, whatever the scheme, and
only the name of a well-known scheme (Basic, Bearer, Digest and the like) is kept. The `user:pass`
of a `curl -u` command and a HomeKit `X-HM://` address are hidden wherever they stand. A device's
address is treated the same way, and so is what a plugin's action answers.

**States and history.** A device state with one of the unmistakable names, such as a HomeKit
bridge's `pincode` or a weather station's `passkey`, is hidden, and so are its `.ui` twin and the
display value that repeats it. `device_history` hides the values of a column with such a name and
lists it in `masked_columns`, and its `list_columns` says beforehand which those will be.
A short word on its own (`pin`, `key`) and the code of a door, a lock or an alarm do not hide a
state.

**Variables.** The value of a variable whose name marks it as a credential, and a login inside any
variable's value, is hidden in every reply, except that a key with admin can read it by asking for
that one variable by its id (`get_variable_by_id`, or the `indigo://variables/` resource).
The name is judged as a setting's is (*By its name*, above), so `alarm_code`, `door_code` and `PIN`
are hidden, and so is an ordinary one such as `key_holder`. A plain true, false, yes, no, on or off
is shown, so `wifi_password_set` still tells you something. `variable_history` hides the values of such a
variable and says `masked`, and `get_automation` hides the value it is set to or compared with.
`update_automation` gives a trigger's fields as they were and as they are now. For a key without admin
the value such a state or variable is compared with is hidden there, and so is that of a state named
for the code of a door, a lock or an alarm.

A count of tokens is not a token: a value whose name counts tokens and says nothing else of a
credential, such as `happyHourTokens` holding 4 or
`maxTokens` holding 2048, is shown when it is a number (or text of one to four digits). One token,
such as `accessToken`, is hidden whatever it holds, and so is a
field marked `secure`. A value under some other name is not
seen, and Python run with an admin key can still read anything.

## Text in the event log

Claude can write to the event log, and a script, a client or another plugin can put its own words
in a line Claude Bridge logs. One message always makes one entry: any line after the first is
indented, so text with line breaks in it cannot pass for entries of its own. A request whose text
holds half of an emoji, which no file can store and which can stop the plugin, is refused before
anything runs.

## The change log

From 3.4.0 Claude Bridge keeps a record of every call that needs the write or admin scope,
whether it worked, failed or was refused. Refused means refused by its scope, by the delete
setting, by the confirm step, for arguments it could not use (missing, empty, misspelt, of the
wrong type or no longer taken), or by the rate limit. A key that keeps hitting the rate limit gets
one entry a minute for each tool, not one for every call. Three things are not recorded: a call to
a tool that does not exist, a request sent without an id, and one whose text holds half of an
emoji. The last two are refused before anything reads them as a call. Nothing ever deletes the log.
Each entry says:

- when, to the second
- which access key, by the name it has in `scopes.json` ("default" when there is no
  `scopes.json`, "unregistered" for a key the file does not name, "unnamed" for a key it lists
  without a name, "anonymous" for a call with no key). The key itself is never written down
- the tool and its arguments, including the full Python or script it ran, up to 64 KB of each
- what the call was about to change, as it was just before (`object`): its kind, id and name, and for
  a variable its old value, for a device the state the command sets, and for a delete, a move, a
  switch on or off or an edit what that replaces. A deleted variable can be made again from it.
  If the object could not be read, the entry says so and the call goes on
- the outcome: done, failed (with the first 500 characters of the error), refused (with the
  reason), awaiting confirmation (held by the [confirm step](#the-confirm-step)), or started in the
  background. A `confirm` that was refused is kept too, as refused. A background run that outlives its call gets a second
  entry when it finishes, or when Claude Bridge stops first
- how long it took.

It never keeps the tool's reply.

Secrets are blanked before anything is written. An argument whose name marks a credential (a
lock `pin` or `code`, a `password`, a `token`) is replaced outright. Because the log is kept for good,
the wider list of names used for `IndigoSecrets.py` decides, so `private` and `hubpass` count too.
Neither the old nor the new value of a variable with such a name is kept, nor what a trigger compares
a state with such a name with. What a trigger compares a variable with is always left out.
A login in a web address, a header or JSON text is hidden as it is in a
[reply](#credentials-in-replies), in the Python as well, and every credential value Claude
Bridge knows about (the same ones listed under [Running code](#running-code)) is replaced
wherever it appears, inside Python included, and also when it was given as a number. If those values cannot be read, the arguments are
left out of that entry rather than written unredacted.

The log is one file a month, `changes-YYYY-MM.jsonl`, in
`Preferences/Plugins/com.clives.indigoplugin.claudebridge/change-log/` under the Indigo folder.
The folder and files can be read only by the Mac user that runs Indigo. To read it:

- **Plugins > Claude Bridge > Print Recent Changes** writes the last 20 to the event log in plain
  lines and says where the files are.
- **The `change_log` tool** lets Claude search it by time, tool, key or outcome. It is a read
  tool. A key without admin sees every entry, but an admin call (running Python or a script,
  sending email, a webhook, a delete) comes back without its arguments, what it changed or its error text, with
  `args_withheld` saying why: the time, the key's name, the tool and the outcome stay. Its other
  text has the known credential values blanked, as it does for scripts. A search reads at most
  20,000 entries, and says `scan_limit_reached` if it stops there before it has a full page.

Any other `changes-*.jsonl` file in that folder, such as a copy you made, is not read, and both
ways of reading give its name.

The entries are written by a thread of their own, so a busy log never slows a reply. If changes
ever arrive faster than they can be written, or an entry cannot be written (a full disk, a folder
the plugin cannot write to), the next entry that is written records how many were missed, the
event log says so once, and `/health` shows the count to an admin key. An entry whose arguments
cannot be written at all is kept cut down to its time, key name, tool and outcome. If a write was
cut off part-way, by a power cut say, the next entry starts on a line of its own, so only the
cut-off one is lost.

## What a read-only key can see

A read key can see everything in the house that Claude Bridge can read, which is more than device
states. A write key sees the same. What only an admin key sees is said at each point below, and one
thing no other key sees at all is the result of a background run, which only the key that started it
can collect.

- **Scripts.** `read_script` and `list_python_scripts` reach every `.py` file in both of Indigo's
  script folders, `Python Scripts` and `Scripts`, and `read_script` the backups kept in
  `_backups`. A name with any other folder in it is refused. The one exception is the go-between script the
  plugin deploys into `Scripts` (`indigo_mcp_proxy.py`): it holds the access key, so no script
  tool will read, list, write, archive or run it, whatever the key.
- **Automations.** `get_automation` returns a trigger's, schedule's or action group's steps,
  including the source of any embedded script. A credential in a plugin step's settings is
  [hidden](#credentials-in-replies). One typed into a script is not, except that a key without
  admin has the known credential values blanked.
- **The event log.** `query_event_log`, `explain_device_changes` and the
  recent-log resource return the event log, which can hold whatever a plugin or script chose to
  write to it. `explain_device_changes` also says when one of Claude
  Bridge's own commands made a change: the tool and the time, and what was asked for except when
  the call needed admin.
- **Device and variable history.** `device_history` and `variable_history` read the SQL
  Logger's history database, including the history of a variable that has since been deleted.
  With a PostgreSQL SQL Logger they log in to that database. They take the login from the SQL
  Logger's own settings first, then from the `CLAUDEBRIDGE_PG_` keys in `IndigoSecrets.py`, then from
  the plugin's History database settings. Only the four PostgreSQL values are read from the logger's
  settings file, and the password is never put in a reply, an error or the Event Log. The connection
  refuses any write, cancels a statement that runs past 15 seconds, and each reply says which source
  gave the login. The login needs only permission to read the history tables.

For a key **without admin**, the script text, the embedded automation scripts, the event log
lines and the replies of `audit` have every credential value Claude Bridge knows about replaced with a marker such as
`[redacted IWS_API_KEY]`: the same values it removes from failure output (see
[Running code](#running-code)). If those values cannot be read, the reply is withheld rather than
sent unredacted. A search of the event log looks in the blanked text for such a key, so guessing
at a secret a piece at a time finds nothing. An admin key sees the text as it is. A secret Claude Bridge does not know about,
typed straight into a script, is not caught, so keep secrets in `IndigoSecrets.py`.

The `/health` address shows the configured key names, their scopes, recent tool calls and the
change log's write failures to an admin key only. Any other key gets the basic status and its own
rate limits.

**A note on variable values.** Any key with the `read` scope can see the value of every variable,
through `get_variable_by_id`, `search_entities` and the variable resources, and its past values
through `variable_history`. `audit` shows the ones no script uses, and `home_status` the key ones. Only a value that [reads as a credential](#credentials-in-replies)
is hidden, going by the variable's name or the shape of the value: a password in a variable called
`spare_text` is shown. Any Indigo script or control page can read them all. Keep genuine secrets in `IndigoSecrets.py` rather than in
a variable, and don't hand a read token to anyone you wouldn't trust with those values. (Claude
Bridge no longer writes a variable's full value into the event log either — long values are
shortened in the log line, though they're still returned to the caller as normal. For a plugin
action, the event log line gives the names of its settings and none of their values, and for an
e-mail it gives neither the address nor the subject.)

## Web pages cannot use it

A web page on any site can make your browser send a request to a device on your home network.
The MCP endpoint refuses any request whose `Origin` header names a site other than this Mac or
the Indigo server itself (its own address and its Reflector), with HTTP 403, so a page you happen
to open cannot control your house through a browser that is already signed in. The `/health` and
`/explorer` pages refuse the same requests. Requests with no
`Origin`, which is every client that is not a browser, are unaffected.

## Event webhooks — the outbound firewall

A webhook lets the home post a signed event to a URL you run. That is an outbound channel, so it
is guarded like one. The feature is off by default. Every destination has to be on an allow-list
you write (blank means deny all). Anything pointing back inside your own network — the Indigo
server, the router, the cloud-metadata address — is refused unless you name its address with `/32`
on the end, or a range it is in. Plain HTTP needs its own allow-list and is meant for LAN receivers only. Every destination is
checked twice, when the subscription is created and again at send time, because a name can
re-resolve between the two. And every message carries an HMAC-SHA256 signature over a per-
subscription key, so your receiver can be certain it came from your system. The three webhook
tools are admin scope. `examples/webhook_receiver.py` verifies the signature and prints each event, and
`examples/webhook_pushover_relay.py` turns one into a Pushover alert that works even if Indigo's
own notifications are stuck, and says so when Pushover could not take it, so the alert is held and
sent later. If you use a copy of it from before version 1.1, replace the copy: the older one answered
200 whatever Pushover said, and wrote its log only after several thousand characters. A webhook host with several addresses is tried address by address,
every one of them checked against the firewall.

For many receivers (Slack, Discord, IFTTT) the path or query of the URL is itself the password, so
Claude Bridge shows a webhook's full URL once, in the reply to `webhook_create`, and from then on
only its scheme and host, in `webhook_list` and in the Event Log. A message body has every known
secret value blanked before it is sent, as a tool reply has, and so is a login inside any other
value (`rtsp://user:password@...`). A state or variable whose name marks it
as a password, token or key is sent as `[redacted]` wherever it would appear, in the summary,
the conditions and the `dedupe_key` too, so the receiver learns that it changed and not what to. The
same goes for a lock's or an alarm's codes (`userCode`, `bypass_code`) and anything called
`authorization` or `oauth`. A name that says only key or pin goes by its value: `lastKeyPressed` at 3
is sent, while four digits, or eight characters with a digit among them, are not. In
the `dedupe_key` a short mark stands in for such a value: it differs when the value differs, cannot
be turned back into it, and changes when the plugin restarts. A plugin's own settings are never sent
and cannot be a condition. A webhook that waits for a state to
hold (a dwell) checks the device or variable again when the wait ends, and sends nothing if the
state no longer matches or the device is gone. A webhook on any change is sent only when something
it would show has changed, and one whose condition could never be met (a state the device does not
have, a word as a limit, a variable's name in place of its value) is refused when it is created. A wait can be up to seven days, and lives in memory: a plugin restart or
**Reload** drops any that was running. It starts again only when the condition next becomes true. So
after a restart, a door that was already open sends nothing until it has been shut and opened again.
The same goes for a webhook that was switched off after a refusal and has been switched back on. Deleting a
device or variable switches off every webhook that watched it, with a warning naming each one. One
deleted while the plugin was stopped is found when the plugin starts. If the file that keeps the
webhooks cannot be written, a new webhook is refused, and a deleted one is switched off at once but
may come back after a restart, which the reply says.

### When a message cannot be delivered

Some faults pass by themselves: the receiver's name cannot be looked up, nothing answers, a
certificate does not verify, or the receiver says 408, 429 or any 5xx. The message is then tried
again after about 1, 2 and 4 seconds, or after the time the receiver asks for, up to a minute. If
that is not enough it is held and tried again later. Every try is checked against the firewall and
signed afresh. How long it is held depends on whether the receiver can have acted on it:

- **It cannot have:** no connection, or an answer of 408, 429, 502 or 503. The message is tried
  after a minute, then after twice as long each time up to a quarter of an hour, for a day. A new
  message brings the next try forward.
- **It may have:** the message went and no answer came back within ten seconds, or the answer was
  500 or another 5xx. The message is sent eight times at most, the last about an hour after the
  first (sooner if new messages keep coming, but not under a quarter of an hour). Then the plugin
  gives up on it and the Event Log says so.

Messages arrive in the order they happened, so a new one waits behind one that is held. The
exception is a message the receiver goes on failing while it takes others: after its quick tries
and one more, about a minute later, the others go on without it.

A message larger than the webhook's size limit, or one that cannot be put into a request, is not
sent and holds up no other. The Event Log and `webhook_list` say so, and when none of the last few
could be sent `webhook_list` says that the webhook is on but not sending.

Any other 4xx answer, a redirect, or an address the firewall blocks is a refusal. That message is
not sent again. There is one exception: a name that now leads to a private or reserved address,
which it did not when you made the webhook. A router answers so for every name while the internet
is down. Nothing is sent to that address, and the message is held as for no connection.

Five failed messages in a row switch the webhook off, and the Event Log says so once:

- **After a passing fault** it is off only for now. It goes on watching the house and holds the
  newest 20 messages. The oldest is sent as a trial after ten minutes and then every quarter of an
  hour, with one more straight after it if it fails. A new message asks for a trial at once, though
  not within a minute of the last. When one gets through, the webhook comes back on and the rest
  follow.
- **After a refusal** it stays off, and sends nothing, until you put the receiver right and choose
  **Plugins → Claude Bridge → Re-enable Quarantined Event Webhooks**. The same menu item sends
  what a waiting webhook holds without waiting for the next trial.

`webhook_list` and **Print Event Webhook Subscriptions** say how each webhook is: working, waiting
to try again and at what time, or switched off and why. They also say when one cannot fire as
things are, for example because its device has no state of that name now. Held messages live in memory only, never in a file, so a plugin
restart or **Reload** loses them, with a line in the Event Log saying how many. Once the receiver
has answered with a status, that is the answer: a reply that is slow to finish never makes the
plugin send twice. The webhooks take turns, so a receiver that does not answer holds up the others
for one try, 15 seconds at most.

### What a receiver of your own should answer

Check the signature, do the work, and answer within ten seconds with how it went. The answer decides
whether an alert is kept, so do not answer 200 before the message is safe.

| Answer | It means | What Claude Bridge does |
|---|---|---|
| 200 | I have it, or I had it already | Finished with the message |
| 503 | Not now, and I have done nothing with it | Holds it and tries again, for a day |
| 500 | Something went wrong and I may have acted on it | Sends it eight times at most |
| 400, 401, 404 and the like | Never send this again | Drops the message and counts a failure |

The same message can arrive more than once, if you acted on it and your answer came late or was
lost. Remember each `event_id` you have finished with, answer 200 when it comes again, and do
nothing more. The `timestamp` in the message is when it happened, which may be hours ago if it was
held, so say so if you pass it on. `examples/webhook_pushover_relay.py` does all of this.
