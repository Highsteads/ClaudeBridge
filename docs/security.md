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
- **No extra doors into your network.** Everything travels through Indigo's
  own web server on its existing port, protected by Indigo's own access key,
  and the Reflector gives you secure remote access for free.
- **Permission levels.** Every tool is classed as read, write, or admin. A
  read-only key really is read-only. Deleting things, running code, locking
  and unlocking, sending e-mail, zeroing an energy total and the other things
  that cannot be taken back need the admin level. Anything not explicitly
  classified is locked down, not waved through. But a **write** key can run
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
admin — locked down, not waved through — and the plugin checks that classification against its
registry every time it starts. One action of a tool can need more than the tool itself:
`device_control` is a write tool, but its `reset_energy` action, which zeroes a kWh total for good,
needs admin. So does switching a lock with `device_control`, because turning a lock on or off is
locking or unlocking it, which `lock_control` keeps for admin. Which key has which scopes is `scopes.json` under Preferences, described on the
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
(`zwave` with `action="enter_exclusion"`) is behind the same two conditions: it removes the next
device whose button is pressed from the network, and getting it back means pairing it again.

Indigo deletes the triggers that watch a device or variable along with it, without saying so. So a
refused `device_delete` or `variable_delete` names those triggers, and a delete that goes ahead
lists them under `also_deleted` in its reply.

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

### What it checks

A device is held when it is a lock, a garage or door controller (Indigo's `Lock`, `GarageController`
and `DoorController` sub-types, however they are spelt, or a device whose settings say it is a lock),
is marked `MCPMustConfirm`, or is in the *Also confirm these devices* list in Configure. These tools
are checked:

- `device_control`: switching, dimming or colouring a held device. Polling it, beeping or pinging it,
  and zeroing its energy total are never held up.
- `lock_control`: every call, whatever the lock.
- `thermostat_control`, `speed_control` and `sprinkler_control` on a held device.
- `execute_device_action`: when its device is held, or when its settings (`props`) name the id of a
  held device. A plugin action that reaches a device without naming it in its arguments cannot be
  seen.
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
  new id that is not on your list: add it there if it should be held as well.
- A tool from another plugin, when that plugin asks for the step in its manifest (see
  [Plugin providers](providers.md)).

Claude Bridge works out what a call acts on the same way the tool does, once, before it decides. A
name, a partial name or an id written as `123.0` reaches the same device either way. The call then
runs, or waits for its token, with that object's id, so a name cannot come to mean something else
before it is confirmed. An argument that names nothing is refused and nothing runs. If the lookup
itself fails (the search is not answering, say), the call is refused with that reason and nothing
runs, so Claude can try again. If Claude Bridge cannot read an automation's steps, the call is
held, not waved through.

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
  item does.
- **Writes that make a trigger fire.** `variable_update` on a variable a trigger watches, or
  switching a device that is not held but that a trigger watches, fires the trigger through Indigo
  with no check. `set_enabled` and `update_automation` can enable a trigger or schedule, or change
  what starts it, so that Indigo runs it later.
- **Other changes.** `remove_delayed_actions` can cancel a delayed step, such as a lock that relocks
  itself after a few minutes. `zwave` changes a Z-Wave device's settings, which can include a
  lock's.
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
helper module may not be read again until Claude Bridge restarts. After each run Claude Bridge puts
back the module search path, the working folder and the default network timeout. It undoes only
the changes the run made to the search path, so an entry another part of the plugin adds meanwhile
stays. Both tools capture what their own code prints, and the error report of any of the following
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
collect its result.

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
credentials (KEY, TOKEN, PASSWORD, PASS, SECRET, PIN and so on), from Indigo's own API keys, and
from its own credential settings. Addresses, usernames and email addresses are left alone, as
are values shorter than six characters. The whole output is checked before it is cut to length,
so a value that straddles the cut is not left half shown. If the values cannot be read, the reply
falls back to a bare "see the event log", and a failed run's output is withheld. The other
sensitive tools (email, notifications, webhooks, script creation) always return that bare message
on failure.

`send_notification` and `send_email` hand the message to the Pushover and Email+ plugins, which
report nothing about delivery. A success means handed over, not received. Both refuse when that
plugin is not enabled and running. `send_notification` accepts only priorities -2 to 1, so a key
cannot send Pushover's emergency priority, which repeats every ten minutes for up to a day.

## Credentials in replies

A device's settings, a plugin's saved settings (`get_plugin_status` with `include_prefs`), and the
settings Indigo keeps on variables and action groups can hold passwords. Claude Bridge replaces
each of those values with `********` before any reply leaves it, for every key, admin included. A
value is hidden when its plugin marks the field `secure`, or when its name reads as a credential:
words such as password, passkey, pincode, secret and token anywhere in the name, and the short ones
(pass, pin, key, pwd, psk, pw, logins, cookie, otp) only as a word of their own, so `apiKey` and
`userPin` are hidden and `pingInterval`, `signalThreshold` and `gpioPin` are not. The same rule
also hides a few ordinary names, such as `pinNumber`, `keyFobBattery` and `lastKeyPressed`. It looks
inside nested settings (Indigo's own dictionaries and lists included), lists of them, and text
holding JSON, whether stored as text or as bytes, so a list of camera logins loses each password
and keeps each user name. In a web address such as `rtsp://user:pass@camera/stream` it hides the
`user:pass` part and keeps the rest, even when the password holds a `/` or an `@`. A password
made only of digits and followed by a `/` reads exactly like a port number, so it is left alone. A device state with one of the long words in its name, such as a HomeKit bridge's `pincode`
or a weather station's `passkey`, is hidden too. A count of tokens is not a token: a value whose
name says token and nothing else of a credential, such as `happyHourTokens` holding 4 or
`maxTokens` holding 2048, is shown when it is a number (or text of one to four digits), and a
field marked `secure` stays hidden whatever it holds. A value under some other name is not
seen, and Python run with an admin key can still read anything.

## The change log

From 3.4.0 Claude Bridge keeps a record of every call that needs the write or admin scope,
whether it worked, failed or was refused. Refused means refused by its scope, by the delete
setting, by the confirm step, for arguments it could not use (missing, empty, misspelt or of the
wrong type), or by the rate limit. A key that keeps hitting the rate limit gets one entry a
minute for each tool, not one for every call. Two things are not recorded: a call to a tool that does not exist,
and a request sent without an id, which is refused before anything reads it as a call. Nothing
ever deletes the log. Each entry says:

- when, to the second
- which access key, by the name it has in `scopes.json` ("default" when there is no
  `scopes.json`, "unregistered" for a key the file does not name, "unnamed" for a key it lists
  without a name, "anonymous" for a call with no key). The key itself is never written down
- the tool and its arguments, including the full Python or script it ran, up to 64 KB of each
- the outcome: done, failed (with the first 500 characters of the error), refused (with the
  reason), awaiting confirmation (held by the [confirm step](#the-confirm-step)), or started in the
  background. A `confirm` that was refused is kept too, as refused. A background run that outlives its call gets a second
  entry when it finishes
- how long it took.

It never keeps the tool's reply.

Secrets are blanked before anything is written. An argument whose name marks a credential (a
lock `pin`, a `password`, a `token`) is replaced outright, and every credential value Claude
Bridge knows about (the same ones listed under [Running code](#running-code)) is replaced
wherever it appears, inside Python included. If those values cannot be read, the arguments are
left out of that entry rather than written unredacted.

The log is one file a month, `changes-YYYY-MM.jsonl`, in
`Preferences/Plugins/com.clives.indigoplugin.claudebridge/change-log/` under the Indigo folder.
The folder and files can be read only by the Mac user that runs Indigo. To read it:

- **Plugins > Claude Bridge > Print Recent Changes** writes the last 20 to the event log in plain
  lines and says where the files are.
- **The `change_log` tool** lets Claude search it by time, tool, key or outcome. It is a read
  tool. A key without admin sees every entry, but an admin call (running Python or a script,
  sending email, a webhook, a delete) comes back without its arguments or error text, with
  `args_withheld` saying why: the time, the key's name, the tool and the outcome stay. Its other
  text has the known credential values blanked, as it does for scripts. A search reads at most
  20,000 entries, and says `scan_limit_reached` if it stops there before it has a full page.

The entries are written by a thread of their own, so a busy log never slows a reply. If changes
ever arrive faster than they can be written, or an entry cannot be written (a full disk, a folder
the plugin cannot write to), the next entry that is written records how many were missed, the
event log says so once, and `/health` shows the count to an admin key.

## What a read-only key can see

A read key can see everything in the house that Claude Bridge can read, which is more than device
states:

- **Scripts.** `read_script` and `list_python_scripts` reach every `.py` file in both of Indigo's
  script folders, `Python Scripts` and `Scripts`. The one exception is the go-between script the
  plugin deploys into `Scripts` (`indigo_mcp_proxy.py`): it holds the access key, so no script
  tool will read, list, write, archive or run it, whatever the key.
- **Automations.** `get_automation` returns a trigger's, schedule's or action group's steps,
  including the source of any embedded script.
- **The event log.** `query_event_log`, `investigate_event` and the recent-log resource return
  the event log, which can hold whatever a plugin or script chose to write to it.
- **Device and variable history.** `device_history` and `variable_history` read the SQL
  Logger's history database, including the history of a variable that has since been deleted.
  With a PostgreSQL SQL Logger they log in to that database. They take the login from the SQL
  Logger's own settings first, then from the `CLAUDEBRIDGE_PG_` keys in `IndigoSecrets.py`, then from
  the plugin's History database settings. Only the four PostgreSQL values are read from the logger's
  settings file, and the password is never put in a reply, an error or the Event Log. The connection
  refuses any write, cancels a statement that runs past 15 seconds, and each reply says which source
  gave the login. The login needs only permission to read the history tables.

For a key **without admin**, the script text, the embedded automation scripts and the event log
lines have every credential value Claude Bridge knows about replaced with a marker such as
`[redacted IWS_API_KEY]`: the same values it removes from failure output (see
[Running code](#running-code)). If those values cannot be read, the reply is withheld rather than
sent unredacted. An admin key sees the text as it is. A secret Claude Bridge does not know about,
typed straight into a script, is not caught, so keep secrets in `IndigoSecrets.py`.

The `/health` address shows the configured key names, their scopes, recent tool calls and the
change log's write failures to an admin key only. Any other key gets the basic status and its own
rate limits.

**A note on variable values.** The Read tools that return variables (`get_variable_by_id`,
`list_variables`, `home_status` and the like) return each variable's value in full, so any
token with the `read` scope can see them. If you keep a secret in an Indigo variable — an API
token, a password — bear in mind that a read-only Claude Bridge token can read it, the same way
any Indigo script or control page can. Keep genuine secrets in `IndigoSecrets.py` rather than in
a variable, and don't hand a read token to anyone you wouldn't trust with those values. (Claude
Bridge no longer writes a variable's full value into the event log either — long values are
shortened in the log line, though they're still returned to the caller as normal.)

## Web pages cannot use it

A web page on any site can make your browser send a request to a device on your home network.
The MCP endpoint refuses any request whose `Origin` header names a site other than this Mac or
the Indigo server itself (its own address and its Reflector), with HTTP 403, so a page you happen
to open cannot drive your house through a browser that is already signed in. The `/health` and
`/explorer` pages refuse the same requests. Requests with no
`Origin`, which is every client that is not a browser, are unaffected.

## Event webhooks — the outbound firewall

A webhook lets the home post a signed event to a URL you run. That is an outbound channel, so it
is guarded like one. The feature is off by default. Every destination has to be on an allow-list
you write (blank means deny all). Anything pointing back inside your own network — the Indigo
server, the router, the cloud-metadata address — is refused unless you name it with an explicit
CIDR. Plain HTTP needs its own allow-list and is meant for LAN receivers only. Every destination is
checked twice, when the subscription is created and again at send time, because a name can
re-resolve between the two. And every message carries an HMAC-SHA256 signature over a per-
subscription key, so your receiver can be certain it came from your system. The three webhook
tools are admin scope. `examples/webhook_receiver.py` verifies the signature and prints each event, and
`examples/webhook_pushover_relay.py` turns one into a Pushover alert that works even if Indigo's
own notifications are stuck. A webhook host with several addresses is tried address by address,
every one of them checked against the firewall.

For many receivers (Slack, Discord, IFTTT) the path or query of the URL is itself the password, so
Claude Bridge shows a webhook's full URL once, in the reply to `webhook_create`, and from then on
only its scheme and host, in `webhook_list` and in the Event Log. A message body has every known
secret value blanked before it is sent, as a tool reply has. A webhook that waits for a state to
hold (a dwell) checks the device or variable again when the wait ends, and sends nothing if the
state no longer matches or the device is gone. Those waits live in memory: a plugin restart or
**Reload** drops any that were running, and they start again at the next change. Deleting a
device or variable switches off every webhook that watched it, with a warning naming each one.
A webhook the dispatcher switches off after repeated failed sends is logged when it happens, and
**Plugins → Claude Bridge → Re-enable Quarantined Event Webhooks** turns it back on.
