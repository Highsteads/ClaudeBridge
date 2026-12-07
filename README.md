# Claude Bridge for Indigo

**Ask Claude about your Indigo house in plain English, and have it check, switch and fix things for you.**

**Version:** 3.12.8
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

### 3.12.8 (2026-12-07)
The pattern check on `state_filter` rebuilt, with the mends the audit of 3.12.7 asked for. This is the release that carries 3.12.4 to 3.12.7, none of which went out by itself.

- **The pattern check now allows only what it can cost.** Three audits running found a pattern that passed the check and then took seconds, each time through a construct the check did not know about. It now reads Python's own parse of the pattern, allows a short list of constructs and refuses everything else by name. A pattern may use plain characters, classes such as `[a-z]` and `\d`, the dot, anchors, groups, `|` and repeats, up to 100 characters. One `.*` in the middle is fine and two are not. Lookahead, lookbehind, back-references, conditionals, atomic groups and possessive repeats are refused, and so is a repeat of something that can match nothing.
- **More everyday patterns pass than in 3.12.7**: `^\w+ \w+ \w+$`, a MAC address and a dotted IP address among them. The slowest of 429,138 allowed patterns tried took 21.5 ms.
- **`confirm` is no longer advertised as read-only**, so the proxy never sends it twice. In 3.12.7 a dropped connection could resend it, and the caller was told the token had been used for an action that had in fact run.
- **A reply cut off part way** to a call that changes something now says the call may or may not have run.
- **A webhook URL pasted with a space or newline on the end is trimmed**, where 3.12.7 refused it. A masked URL in the log keeps its host name readable.

Still 75 tools, 34 of them read-only.

### 3.12.7 (2026-12-07)
The mends the audit of 3.12.6 asked for. It was not released by itself and went out with 3.12.8.

- **The pattern check on `state_filter` is tighter again.** 3.12.6 could still be beaten by a pattern under `(?i)` or inside a flag group such as `(?i:…)`, or one followed by a letter beyond Latin-1, and such a pattern could take seconds on one value. A repeat is now counted in full unless the check can prove that nothing matches both it and what follows. The cost is that a few harmless patterns are refused under `(?i)`, an IP address pattern among them. Everyday filters such as `(?i)motion`, `.*door.*` and `Bed(room)? \d` work as before.
- **The proxy no longer resends a tool call that changes something.** After a dropped connection it used to send the call again, which could send a device command twice. A call now goes out once, on a fresh connection, and if the connection drops afterwards the reply says the call may or may not have run. A read-only tool may still be asked again.
- **A dotfile that is a link stays a link.** Client set-up in 3.12.6 would have replaced a linked `~/.mcp.json` or `~/.claude/settings.json` with a plain file. It now follows the link and writes the real file.
- **A webhook URL can no longer reach the log through an error.** A URL with a space or control character is refused when the webhook is created, and every delivery error has the URL masked before it is logged or stored.
- **A webhook saved with a long dwell keeps working.** 3.12.6 would have skipped a stored webhook whose dwell was over the new seven-day limit. The limit now applies to new webhooks only, and `webhook_list` marks the old one.
- **The tests cannot read a live install by accident.** One test still read the house's database without the switch. A test that opens a file under the Indigo folder without `CLAUDEBRIDGE_LIVE_TESTS=1` now fails, as long as it does so in the test process itself.

Still 75 tools, 34 of them read-only.

### 3.12.6 (2026-12-07)
Last numbered batch from the December review: webhooks, other plugins' tools, the proxy, client set-up and start-up, with the mends the audit of 3.12.5 asked for. It was not released by itself and went out with 3.12.8.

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

## Authors & licence

Vibed into existence by **CliveS**, who knew what he wanted, argued until he got it, and tested it on a real house. Typed at inhuman speed by **Claude** (Anthropic), who mostly did as it was told.

© 2026 CliveS · [MIT licence](LICENSE) — copy it, fork it, bend it, break it, fix it, ship it. If it breaks, you get to keep both pieces.
