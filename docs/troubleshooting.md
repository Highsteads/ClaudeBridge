---
title: When something goes wrong
nav_order: 9
---

# When something goes wrong

Start with the Indigo Event Log. The plugin says there what it did at startup and why it refused anything. **Plugins → Claude Bridge → Show Plugin Info** and **Print Plugin Health** add the details worth pasting into an [issue](https://github.com/Highsteads/ClaudeBridge/issues).

## Connecting

| What you see | What it means | What to do |
|---|---|---|
| Claude Code says **Could not attach to MCP server indigo-mcp** | Claude Code started the go-between script, but it could not reach the plugin. | Check **Plugins → Manage Plugins** shows Claude Bridge enabled, and that the **Claude Bridge** device says **Running**. Then quit and restart Claude Code. After the Mac restarts, the script waits up to 45 seconds for Indigo's web server, so if Claude Code opened before Indigo was ready, restarting Claude Code is enough. |
| **indigo-mcp** is not listed at all when you type `/mcp` | Claude Code has not been told about the plugin, or has not re-read its settings. | Restart Claude Code. If it is still missing, check the Event Log for **Claude Code integration configured** or **already up to date**, and that **Auto-configure Claude Code** is ticked in the settings. If you start Claude Code from a folder other than your home folder, add it for every folder with the command under [Setting Claude Code up by hand](getting-started.md#setting-claude-code-up-by-hand). |
| The Event Log says **No bearer token available to patch into the MCP proxy** | Indigo has no local secret, and the credentials file has no `CLAUDEBRIDGE_BEARER_TOKEN`, so there is no key to give Claude Code. | Follow step 3 of [Getting started](getting-started.md#3-make-sure-indigo-has-an-access-key). |
| **401 Unauthorized** | Indigo's web server did not accept the key in the go-between script. | If you changed `secrets.json`, restart the Indigo Server so the web server reads it, which also restarts the plugin and writes the new key into the script. If you set Claude Code up by hand, check the key on the `BEARER_TOKEN` line of your copy of the script. |
| **Unsupported protocol version** | Claude Code is still running an old copy of the go-between script. | Quit and restart Claude Code. |
| **indigo-mcp shows as failed after the Mac restarts**, with Claude Code set to connect over HTTP | Claude Code started before Indigo's web server was listening. Over HTTP it does not wait, as the go-between script does. | Type `/mcp` in Claude Code and reconnect **indigo-mcp**. |
| **indigo-mcp fails with a headersHelper error** | The go-between script in Indigo's `Scripts` folder has no access key in it, or is not there. | Reload Claude Bridge, which writes it again, then reconnect with `/mcp`. The Event Log says if there is no key to write. |
| A tool call fails with **may or may not have run**, **may have already executed** or **the call may still have run** | The connection to Indigo broke, Indigo's web server answered with an error, or its reply was cut off (the message then starts **Indigo's web server sent an empty reply**), after the request had gone. The go-between script sends each tool call once, on a fresh connection, and never sends it again once it has gone, because it may have worked. The only exception is a tool that Claude Bridge marks as one that only reads, which it may send a second time after a dropped connection. `confirm` is never one of those, as it carries out the action it confirms. Other requests, such as the list of tools, may also be sent a second time. | Check the device, variable or Event Log before asking Claude to try again. |
| Claude Code takes up to 45 seconds to say Claude Bridge is not there | The go-between script waits that long for the plugin at start, so that it rides out a Mac restart. A plugin that is switched off is reported only after the wait. | Enable Claude Bridge under **Plugins → Manage Plugins**, then restart Claude Code. |
| The Event Log warns **Could not update ~/.mcp.json** or **Could not update ~/.claude/settings.json** | The plugin could not write to Claude Code's settings files, usually because of their permissions. The plugin itself is running. | Fix the file's permissions and use **Plugins → Claude Bridge → Reload**, or [set Claude Code up by hand](getting-started.md#setting-claude-code-up-by-hand). |

## The plugin

| What you see | What it means | What to do |
|---|---|---|
| The **Claude Bridge** device says **Unavailable** | The plugin started, but its server part could not. The Event Log has an error starting **MCP handler initialization failed** with the reason. | Use **Plugins → Claude Bridge → Reload**. If it happens again, open an issue with that error and the output of **Show Plugin Info**. |
| Claude says it cannot restart Claude Bridge | That is deliberate. The plugin cannot restart itself while it is still answering the request that asked it to. | Use **Plugins → Claude Bridge → Reload**. Claude can restart any other plugin. |
| New tools you read about in a newer version do not appear | Claude Code reads the list of tools only when it starts. | Restart Claude Code once after updating the plugin. A fix to an existing tool needs no restart of Claude Code. |
| A device control fails with **expected number** | Claude Code is working from an old list of tools. | Restart Claude Code. |
| A folder called `Packages` inside the plugin, left from an older version | Versions before 3.0 installed extra Python packages. Nothing uses them now. | Leave it, or delete `Contents/Packages` inside the plugin while the plugin is stopped. |

## Asking Claude to do things

| What you see | What it means | What to do |
|---|---|---|
| A search finds nothing | The search matches whole words in names, descriptions, folders and kinds of device. | Use a simple word from the name, such as "conservatory" or "lamp". A device renamed a moment ago is found under its new name at the next search. |
| Claude says a name is only a loose match and switches nothing | A device is switched by name only when every word you said is a whole word of its name, and only one device fits. | Use the name as Indigo shows it, or its id. The refusal lists the nearest devices with their ids. |
| A delete is refused | **Allow Claude to delete devices, variables and automations** is off, which is how it starts. | Tick it in the [settings](configuration.md#deleting) while you tidy up, and untick it afterwards. |
| A request is refused for lack of permission | The access key does not have the read, write or admin permission that tool needs. | Change the key's entry in `scopes.json` and use **Reload scopes.json** — see [Settings](configuration.md#giving-each-key-its-own-permissions). |
| A request is refused with "Unknown argument(s)", "Missing required argument(s)" or "Invalid arguments" | Claude sent a tool something it does not take, often because it still has an older list of the tools. Nothing was run. | Claude is told what was wrong and usually tries again by itself. If it keeps happening, start a new conversation so that Claude reads the tools afresh. |
| A `state_filter` or webhook condition with a `regex` is refused | The pattern runs on Indigo's one web server thread, so Claude Bridge refuses any pattern it cannot prove fast. The refusal names the reason: too long, a construct it does not allow (a back-reference, a lookahead or lookbehind, an atomic group, a possessive repeat or a conditional), a repeat of something that can match nothing, a count over 1000, or too many ways to match the same text. | Use a simpler pattern: plain text, classes, groups, alternatives and repeats, with at most one `.*` in the middle. [Security](security.md) gives the full rule. |
| Requests are refused as over the limit | The access key has made more requests this minute or today than **Rate limit (per minute)** or **Rate limit (per day)** allow. | Wait, or raise the limits in the [settings](configuration.md#limits-and-speed). |
| A script run comes back as still running | It took longer than a few seconds, so it carries on in the background. | Nothing — Claude collects the result when it is ready. A finished result is kept for ten minutes. |
| Asking for a device's or a variable's history gives an error | History comes from Indigo's SQL Logger, in SQLite (its standard database) or PostgreSQL. | With PostgreSQL the error says why it could not log in, naming each source it tried and never a password. Check the SQL Logger's PostgreSQL settings, or fill in the **History database** settings in the plugin's [settings](configuration.md#history-database-postgresql-only). The SQL Logger's own driver cannot use SCRAM-SHA-256 logins, so a server that the logger can write to is one that accepts password or MD5 logins. With SQLite, if the reply carries `db_stale`, the history file has not been written for an hour, so the SQL Logger is probably using another database or has stopped. Check the SQL Logger is enabled and logging that device or variable. |
| A history reply begins with "This reply was too long to send whole" | Claude Bridge keeps a history reply to about 40,000 characters, because longer ones are cut off or refused by the program Claude runs in. | The newest part is given, and the message says what to ask for to get the rest: an earlier stretch, fewer states, or hourly or daily figures instead of every row. |
| A Z-Wave request is refused because Z-Wave is turned off | Z-Wave is turned off in Indigo's **Interfaces** menu, perhaps on purpose for a controller backup. Indigo refuses Z-Wave commands while it is off. | When any backup has finished, choose **Interfaces > Z-Wave > Enable** in the Indigo client and ask again. |
| An e-mail, a lock or a script fails with a permission error | Sending e-mail, locking and unlocking, and writing or running scripts need a key with **admin**. | Give the key admin in `scopes.json` if you trust that client with those. |

## Event webhooks

| What you see | What it means | What to do |
|---|---|---|
| A webhook stops sending | Five messages in a row failed, so the plugin switched it off. **Plugins → Claude Bridge → Print Event Webhook Subscriptions** says why. | If it says **waiting to try again**, it comes back by itself once the receiver answers, and sends what it has held. If it says **switched off**, the receiver refused the messages: put it right, then use **Plugins → Claude Bridge → Re-enable Quarantined Event Webhooks**. |
| A webhook message arrives late | The receiver could not be reached when it was first sent, so it was held and tried again. | Nothing, unless it keeps happening. [When a message cannot be delivered](security.md#when-a-message-cannot-be-delivered) gives the times. |
| The same webhook message arrives several times | The receiver acted on it but answered after more than ten seconds, or with an error, so the plugin could not tell that it had arrived. It is sent eight times at most. | Make the receiver answer within ten seconds, and answer 200 to an `event_id` it has already dealt with, without acting again. See [what a receiver should answer](security.md#what-a-receiver-of-your-own-should-answer). |
| Claude cannot create a webhook | **Enable Event Webhooks** is off, the address is not on the **Egress allow-list**, or the key does not have admin. | See the [event webhook settings](configuration.md#event-webhooks). |
