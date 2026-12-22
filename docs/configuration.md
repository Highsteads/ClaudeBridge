---
title: Settings
nav_order: 7
---

# Settings

Most people never need to change anything here. The plugin sets up the connection to Claude Code by itself, needs no API key, and starts with the safe choice for every setting.

## The plugin settings

Open **Plugins → Claude Bridge → Configure**. Every setting takes effect when you click **Save**, with no restart.

### Limits and speed

| Setting | What it does |
|---|---|
| **Rate limit (per minute)** | How many requests each access key may make in a minute. Tool calls, resource reads and prompt fetches count, listing them does not. Every caller without a key shares one count, whatever session it opens. The default is 120, and it can be anything from 1 to 100,000. |
| **Rate limit (per day)** | How many requests each access key may make in a day. The default is 5,000, and it can be anything from 1 to 10,000,000. |
| **Read-cache TTL (seconds)** | How long the plugin keeps the answer to a question that only reads, so the same question asked again comes back at once. The default is 60 seconds, 0 turns it off, and the most is 300. It keeps at most 500 answers, dropping the oldest first. A change to a device, a variable or an action group — through Claude or in Indigo — clears the answers it affects straight away. Indigo does not say when a folder, a trigger, a schedule or a plugin changes, so answers that show those are never kept, and an answer about devices is also dropped when a device folder has a new name. The energy history and the Mac's own figures can be as old as this setting. |

Both limits count each access key separately, not each conversation. A key with the **admin** permission gets ten times both figures, and until you create a `scopes.json` (below) every key has admin, so on a new install the limits in force are 1,200 a minute and 50,000 a day. **Plugins → Claude Bridge → Print Plugin Health** shows the limits each key is held to.

### Tools from other plugins

| Setting | What it does |
|---|---|
| **Allow plugin-provided tools to make changes** | Ticked when you install the plugin. Untick it to stop any tool that another plugin adds from changing anything. Their tools that only read always work. |

### Event webhooks

| Setting | What it does |
|---|---|
| **Enable Event Webhooks** | Off when you install the plugin. Tick it to let Claude set up event webhooks, which send a message to a web address you run when something happens in the house. |
| **Egress allow-list** | The only places a webhook may send to, separated by commas or on separate lines. You can give a name such as `hooks.example.com`, every name under one with `*.example.com`, or an address such as `203.0.113.5`. Left blank, nothing is allowed. A receiver on your own home network is refused unless you write its address with `/32` on the end, such as `192.168.1.50/32`. Write the name or address alone, not a whole web address: while webhooks are enabled, an entry with `https://`, a port or a path in it is not saved, and the dialog says what to write instead. |
| **Plain-HTTP allow-list** | Places that may be sent to over plain `http`, which is not encrypted. It is meant for a receiver on your own home network, takes the same forms, and the receiver must be on the list above as well. Every place on the allow-list above may always be reached over `https`. |

Messages waiting for a receiver that is away are held in memory only, never in a file, so a plugin restart loses them.

Only a key with **admin** can create, list or delete webhooks. The [Security](security.md#event-webhooks--the-outbound-firewall) page describes the safeguards in full.

### Logging

| Setting | What it does |
|---|---|
| **Event Logging Level** | How much the plugin writes to the Indigo Event Log: **Extra Debugging Messages**, **Debugging Messages**, **Informational Messages** (the default), **Warning Messages**, **Error Messages** or **Critical Errors Only**. |

### Deleting

| Setting | What it does |
|---|---|
| **Allow Claude to delete devices, variables and automations** | Off when you install the plugin. While it is off, Claude's delete tools refuse to delete a device, variable, trigger, schedule, action group or folder, whatever key is used, and the refusal goes in the Event Log. It covers the delete tools only: a key with **admin** can also run Python and scripts and choose menu items in Indigo, and those can still delete things. To rule that out, give the key no admin ([below](#giving-each-key-its-own-permissions)). Turning it on is not enough by itself — each delete must also be confirmed in the request. Leave it off unless you are tidying up, and turn it off again afterwards. Deleting a script is not covered, because that only moves the script to a `_backups/_archived` folder, where you can get it back. |

### Confirm step

| Setting | What it does |
|---|---|
| **Ask Claude to confirm locks, doors and the devices listed below** | On when you install the plugin. A lock, a garage or door controller, any device in the list below, and any action group, trigger or schedule that acts on one or runs a script does nothing on the first request. So does `fire_indigo_event` when a Claude Event trigger would do one of those, and `all_devices` when a broadcast would reach one. Claude gets a one-time token and sends it back only if you asked for that action yourself, which makes it much less likely that an instruction it merely read (in a variable, a description, a log line or a web page) opens a door. You are not asked anything. It is not a lock on the door: Python, scripts, menu items and writes that make a trigger fire are not held, so it is a real barrier only for a key without admin. See [Security](security.md#the-confirm-step). |
| **Ask me each time, not only Claude** | Off when you install the plugin, and shown only while the setting above is ticked. When it is on, Claude Code puts every held action in front of you and waits for your click, even if you have told it to always allow this server's tools. Reconnect Claude Code after changing it, because it reads the tool list when it connects. Only Claude Code takes notice of it at the time of writing: with any other client it changes nothing. A run with nobody there to click, such as a scheduled one, has its held actions refused. |
| **Also confirm these devices** | A list of your devices: Command-click to pick several. Use it for anything that must not be switched by mistake: a door opener on a plain relay, a heater, the plug that powers the Indigo Mac. If a picked device is later deleted, saving tells you to pick again. |

### Doors that read backwards

| Setting | What it does |
|---|---|
| **Sensors that read "on" when shut** | Most door and window sensors read "on" when open. Give the device ids of any that read "on" when shut, separated by commas, and the house summary, security section and report turn them round. Blank when you install the plugin. Saving checks that each id is a door or window sensor. The sensors a garage door device already uses need no entry, because the door's own state is used instead. |

### Notifications

| Setting | What it does |
|---|---|
| **Default notification sound** | The sound for a Pushover message when Claude names none, by Pushover's own name for it: `vibrate`, `none`, `bike`, `magic` and so on. Leave it blank to use the Pushover plugin's own default. |

### History database (PostgreSQL only)

Leave these blank unless your SQL Logger uses PostgreSQL **and** `device_history` and `variable_history` cannot log in with the SQL Logger's own settings, which they try first.

| Setting | What it does |
|---|---|
| **Host** | The PostgreSQL server, as a name or address, or `host:port`. The port is 5432 if you leave it off. |
| **Database** | The database the SQL Logger writes to, `indigo_history` unless you changed it. |
| **User** | The PostgreSQL user. |
| **Password** | That user's password. It is kept in this plugin's settings, which Indigo stores in plain text, so a better place is `IndigoSecrets.py` (below), which is read first. |

### Saving the settings

When you click **Save**, the Event Log ends with "Configuration updated successfully" only if nothing went wrong. If any setting raised a warning, the last line says how many warnings there were, so read the lines above it. Taking devices off the **Confirm step** list logs a warning naming each one, because one plain click in that list replaces the whole selection. Command-click to pick several.

### Claude Code

| Setting | What it does |
|---|---|
| **Auto-configure Claude Code** | Ticked when you install the plugin. Each time the plugin starts, it copies the go-between script `indigo_mcp_proxy.py` into Indigo's `Scripts` folder, writes your access key into it, and adds an **indigo-mcp** entry to `.mcp.json` and `.claude/settings.json` in your home folder, so Claude Code can connect without you setting anything up. Each entry is added once: if you take it out, the plugin leaves it out. If the whole file has gone, as on a new Mac, the plugin makes it again. To have both put back, untick this box and save, then tick it and save again. Anything you add to the `.mcp.json` entry yourself, such as `env` or a `python3` of your own choosing, is kept. A file that is empty or is not what Claude Code expects is left alone, with a warning in the Event Log. An **indigo-mcp** entry in `.mcp.json` that you have pointed somewhere else yourself is left alone. A start that cannot read an access key keeps the key the copied script already holds, rather than wipe it. Each file is replaced in one step, keeping its permissions, so a crash part-way never leaves it cut short. If a file is a link (to a copy kept in a repository or a synced folder, say), the plugin follows the link and replaces the file it points at, so the link stays. Untick it if you would rather look after those files yourself — [Getting started](getting-started.md#setting-claude-code-up-by-hand) shows how. |
| **Connect Claude Code** | **Through the go-between script** (the default) or **Straight to Indigo over HTTP**. The script works with every Claude Code and waits for Indigo after the Mac restarts. Over HTTP, Claude Code uses the newest version of the protocol, but if it starts before Indigo's web server it shows **indigo-mcp** as failed until you reconnect it with `/mcp`. If Indigo's web server uses https, Claude Code checks its certificate for itself and refuses one this Mac does not trust, so choose the script if **indigo-mcp** will not connect. Either way your access key stays in the script, which only your account can read: over HTTP, Claude Code asks the script for it each time it connects. This setting changes `.mcp.json` in your home folder. Claude Code reads that file in your home folder and any folder inside it. For any other folder it uses its own list, which the plugin does not edit: **Plugins → Claude Bridge → Print MCP Client Connection Information** prints the two Terminal lines that change it to match. |

## Giving each key its own permissions

Indigo's web server checks the access key before a request reaches the plugin. On top of that, the plugin can give each key its own set of permissions — **read**, **write** and **admin**, explained on the [How it works](how-it-works.md#read-write-and-admin) page. Those live in a small file, `scopes.json`.

1. Choose **Plugins → Claude Bridge → Create Starter scopes.json**. The plugin writes a starter file and puts its location in the Event Log. It is in the `Preferences/Plugins/com.clives.indigoplugin.claudebridge` folder inside your Indigo folder, and **Show Plugin Info** also prints the path.
2. Open it in a text editor. It looks like this:

   ```json
   {
     "default_scopes": ["read"],
     "tokens": {
       "REPLACE_WITH_FULL_BEARER_TOKEN_FOR_CLAUDE_CODE": {
         "name": "claude-code",
         "scopes": ["read", "write", "admin"]
       },
       "REPLACE_WITH_BEARER_FOR_PHONE_OR_OTHER_CLIENT": {
         "name": "phone-readonly",
         "scopes": ["read"]
       }
     }
   }
   ```

3. Replace each placeholder with a real access key, the same one that client uses. Give each key a **name** you will recognise — it is what the change record shows, never the key itself. Add or remove entries as you need.
4. Save the file and choose **Plugins → Claude Bridge → Reload scopes.json**. No restart is needed. Nothing changes until you do this or the plugin restarts. From then on, a key that is not in the file can only read. If you change your mind before then, delete the file.

Each permission stands by itself: **admin** does not bring **write** or **read** with it, so a key for everything needs all three. The Event Log warns about an entry with **write** or **admin** and no **read**.

Until the file exists, every key has every permission, and the Event Log says so each time the plugin starts. Once it exists, a key the file does not name gets only what `default_scopes` says, which is read-only in the starter file. The [Tool reference](tools.md) lists which tools need which permission.

What the plugin does with a mistake in the file:

- **A key with no `scopes` list**, or an entry that is not written as `{"name": ..., "scopes": [...]}`, gets no permissions at all. The Event Log names the entry by its name or its place in the file, never by the key.
- **An entry still holding a placeholder** such as `REPLACE_WITH_...` lets nothing in, and the Event Log says the starter file has not been filled in.
- **A file it cannot read** (broken JSON, a `scopes` value that is neither a list nor one scope name as a string) is refused whole. Whatever was in force before stays in force, every key exactly as it was. If the plugin has just started and has nothing to fall back on, every key gets read only until the file is fixed.
- **A file that disappears** never gives every key full access again by accident. While the plugin is running, the permissions loaded earlier stay in force. If the file is still missing when the plugin next starts, every key can only read. The Event Log shows an error both times. To go back to having no `scopes.json` on purpose, take the file away and choose **Plugins → Claude Bridge → Stop Using scopes.json**: every key then has every permission again.
- **A key with only some permissions** is shown only the tools it may use, so a read-only key gets a list about half as long. Claude keeps the list it was given until it reconnects, so reconnect after changing the file.
- **A key with no permissions** sees nothing at all, not even the list of tools or the tool explorer page.

## The credentials file

Every one of my Indigo plugins can read private values from one shared file, `IndigoSecrets.py`, so you keep them in one place. Claude Bridge reads these values from that file, all optional. Its one password field, in the History database settings, is only the fallback for the `CLAUDEBRIDGE_PG_` values:

| Name in the file | What it is for |
|---|---|
| `CLAUDEBRIDGE_BEARER_TOKEN` | The access key to write into the go-between script. The plugin uses it only when Indigo's own `secrets.json` has no key in it, because that file is read first. |
| `CLAUDEBRIDGE_PG_HOST`, `CLAUDEBRIDGE_PG_DATABASE`, `CLAUDEBRIDGE_PG_USER`, `CLAUDEBRIDGE_PG_PASSWORD` | A PostgreSQL login for the history tools, used only when the SQL Logger is set to PostgreSQL and its own settings are missing or refuse the login. `CLAUDEBRIDGE_PG_HOST` may carry a port as `host:port`. They take priority over the **History database** settings. |
| `WEBHOOK_ALLOWLIST` | Extra places event webhooks may send to, as a list such as `["hooks.example.com"]`. They are added to the **Egress allow-list** in the settings, not used instead of it. |

If you do not have the file yet:

1. Right-click `Claude Bridge.indigoPlugin`, choose **Show Package Contents**, and open `Contents/Server Plugin`.
2. Copy `IndigoSecrets_example.py` into `/Library/Application Support/Perceptive Automation/`.
3. Rename the copy to `IndigoSecrets.py`.
4. Open it in a text editor, fill in the names you need, and leave the rest empty.
5. Restart the plugin with **Plugins → Claude Bridge → Reload**, because it reads the file only when it starts.

Keep a copy of the file somewhere safe, such as a password manager, and never share it — it holds your keys.

## The Claude Bridge device

The device the plugin creates has one setting, **Server Name**, which is a label and changes nothing. The [device page](devices-and-triggers.md) explains what the device shows.
