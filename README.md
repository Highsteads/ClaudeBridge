# Claude Bridge for Indigo

**Ask Claude about your Indigo house in plain English, and have it check, switch and fix things for you.**

**Version:** 3.12.4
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

### 3.12.4 (2026-12-07)
Third batch from the December review, with what the audits of 3.12.2 and 3.12.3 turned up.

- **The tool explorer opens in a browser again.** 3.12.3 refused it on any install with a `scopes.json`, because a browser sends no key. It now refuses only a key that has no scopes.
- **A key may hold 200 sessions**, up from the 32 of 3.12.3, which was too few for a house that runs many assistants on one key. Past 200 the one unused for longest goes. Callers with no key share one rate-limit count, so opening a new session no longer brings a fresh allowance.
- **`scopes.json` warnings never repeat text from the file.** They give a count and the entry's name or place, so a slip that puts a key where a field name belongs cannot reach the log.
- **The confirm step holds more.** An action group, trigger or schedule with a step that switches every device or every light is held like `all_devices`, and so is one with a script condition or a step whose reach cannot be told. A call whose target cannot be worked out is refused outright, where its confirm could look the name up again and skip the check. A database file that has gone missing holds the call.
- **Credentials are masked in more places**: inside lists and nested settings, in settings stored as JSON text, on variables and action groups, and in a device state named like a credential. Ordinary settings such as a GPIO pin number are no longer masked by mistake. The output of a failed run is checked for credentials before it is cut to length.
- **Arguments are read one way everywhere.** "no", "off", "0" and "false" mean false and an unknown word is refused, so `plugin_refresh_deps` with `restart` set to "no" no longer restarts the plugin. Infinity, NaN and a fraction given for a whole number are refused by name.
- **`state_filter` refuses a pattern that could stall the web server**: nested repeats, group references and anything over 100 characters.
- **`send_notification` and `send_email` say "handed to Pushover" and "handed to Email+"**, which is all Claude Bridge can know, and refuse when that plugin is not running. A priority outside -2 to 1 is refused.
- **Running scripts.** What a run prints is captured for that run alone, so another thread's output cannot land in the reply. `run_script` puts back the search path, the working folder and the socket timeout when it ends, and its description now says that modules a script imports stay loaded between runs. Only the key that started a background run can collect its result.
- **Script files.** Content that is not text is refused before any backup is made, a failed write leaves nothing behind, a script's backups stay together whatever spelling the caller used, and an archived script never replaces an earlier archive. `log_message` refuses a level it does not know.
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

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
