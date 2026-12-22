---
title: Getting started
nav_order: 2
---

# Getting started

This takes about ten minutes, and most of it is waiting for downloads. If the words "MCP server" are new to you, here is all you need to know: Claude on its own can only talk. An MCP server is a small program that lets it look at things and do things — in this case a plugin inside Indigo that answers Claude's questions about your house and carries out its requests.

## What you need

- **Indigo 2023.2 or later** on your Mac. I develop and test it on Indigo 2025.2.
- **[Claude Code](https://claude.ai/download)**, Anthropic's app for working with Claude on a Mac, installed on the Mac that runs Indigo and used from the same Mac user account that Indigo runs under.
- **Python's `python3` command**, on every Mac where Claude Code will run, because Claude Code starts the plugin's small go-between script with it. Type `python3 --version` in Terminal. If the Mac does not have it, macOS offers to install Apple's command line tools, which include it. The version that comes with them is new enough.
- **A paid Claude account.** Claude Code needs one, and a **Claude Pro or Max** subscription from [claude.ai](https://claude.ai) is the usual choice. That monthly plan pays for your conversations. If you already have one, there is nothing more to pay. An Anthropic API account, which you pay for as you use it, works instead.
- **An Indigo access key.** This is the key Indigo's web server asks for before it answers anything. Most people already have one — see step 3 below.

The plugin itself needs no API key and no extra Python packages. It runs on what Indigo already has, so it downloads nothing when you install it.

## 1. Install the plugin

1. Go to the [Releases page](https://github.com/Highsteads/ClaudeBridge/releases/latest) and download `Claude.Bridge.indigoPlugin.zip`
2. Unzip the downloaded file — you will get `Claude Bridge.indigoPlugin`
3. Double-click `Claude Bridge.indigoPlugin` — Indigo will install it automatically

Indigo asks whether to enable the plugin. Say yes. If you missed that, use **Plugins → Manage Plugins** and enable **Claude Bridge** there.

## 2. What the plugin does by itself

There is nothing to fill in. Every time it starts, the plugin:

- creates a device called **Claude Bridge**, if you do not already have one, which shows whether the plugin is running (see [The device and the trigger](devices-and-triggers.md))
- copies a small go-between program, `indigo_mcp_proxy.py`, into Indigo's `Scripts` folder, and writes your Indigo access key and the web server's address on this Mac into it (never your Reflector's, which does not take a local key)
- adds an entry called **indigo-mcp** to the two files Claude Code reads its settings from, `.mcp.json` and `.claude/settings.json` in your home folder, and leaves everything else in them alone. It adds each entry only once, so if you take it out and leave the rest of the file it stays out. If you have pointed the **indigo-mcp** entry in `.mcp.json` somewhere else yourself, that is left alone as well

The first time, the Indigo Event Log says **Claude Code integration configured** and what was added. After that a start says one thing, that Claude Bridge **is serving** its tools, and where.

If you would rather look after those files yourself, untick **Auto-configure Claude Code** in the plugin's settings and follow [Setting Claude Code up by hand](#setting-claude-code-up-by-hand) below.

## 3. Make sure Indigo has an access key

The plugin takes the access key from Indigo's own list of **local secrets** — a file called `secrets.json` in the `Preferences` folder inside your Indigo folder. It uses the first key in that list, and passes over Indigo's own `do-not-use-api-keys` marker and any example key. If that marker is all the list holds, Indigo accepts no key at all, and the Event Log says so.

If the Event Log shows an error starting **No bearer token available**, you do not have one yet. Do either of these:

- **Make a local secret.** Paste this line into Terminal on the Indigo Mac, with your own Indigo version in place of `2025.2`. It makes up a random key and writes it to `secrets.json`, and only your account can read the file. If you already have a `secrets.json`, it says the file exists and changes nothing.

  ```
  (umask 077; set -C; printf '["%s"]\n' "$(openssl rand -hex 32)" > "/Library/Application Support/Perceptive Automation/Indigo 2025.2/Preferences/secrets.json")
  ```

  Restart the Indigo Server so its web server reads the file. The plugin picks the key up as it starts again. Anyone who has the key can use your Indigo server, so never use an example key from a web page. A Claude that already signs in with one goes on working, and the Event Log says at every start that it has to be changed. If your file holds one, make a new key with `openssl rand -hex 32`, open the file in a text editor, put the new key between the quotes in place of the old one, and restart the Indigo Server. Indigo's own guide to local secrets is on the [Indigo web server page](https://docs.indigodomo.com/2025.2/user/remote-access/web-server/#authentication).
- **Use an API key from your Indigo account.** Make one in the [Authorizations section of your Indigo account](https://www.indigodomo.com/account/authorizations), put it in the shared credentials file as `CLAUDEBRIDGE_BEARER_TOKEN`, and reload the plugin. The [Settings](configuration.md#the-credentials-file) page explains that file.

The key in `secrets.json` wins if both are there. If `secrets.json` is there but cannot be read, the plugin keeps the key it is already using and says so in the Event Log.

## 4. Check it works

Quit Claude Code and start it again — it reads its list of tools only when it starts. Start it in your home folder or any folder inside it, because the entry the plugin wrote works only there. For a folder anywhere else, such as Indigo's own, type the `claude mcp add` command from [Setting Claude Code up by hand](#setting-claude-code-up-by-hand) in Terminal once. Then type `/mcp` in Claude Code. **indigo-mcp** should be listed as connected, and you should see 74 tools when you select it.

Now ask it things you already know the answer to, so you learn what it can see:

- *"Which lights are on?"*
- *"What is the temperature in the hall, and when did it last change?"*
- *"List every device that has not reported in a day."*
- *"Turn the landing light on for ten minutes."* — then watch it go off by itself.
- *"What happened in the event log in the last hour?"*

Then ask for something you have been putting off — a script, a report, or why a trigger did not fire. [Working with Claude](working-with-claude.md) has worked examples.

If **indigo-mcp** is missing or will not connect, the [When something goes wrong](troubleshooting.md) page goes through the usual causes.

## Using the Claude desktop app instead

The go-between program works with any Claude app on a Mac that has `python3` and can run a local MCP server, including the chat side of the Claude desktop app. Give the desktop app's MCP server settings (the file `claude_desktop_config.json`) the same entry the plugin writes for Claude Code:

```json
{
  "mcpServers": {
    "indigo-mcp": {
      "command": "python3",
      "args": ["/Library/Application Support/Perceptive Automation/Scripts/indigo_mcp_proxy.py"]
    }
  }
}
```

I develop and test with Claude Code. The desktop app should work the same way, but it has not had the same testing here, so please [open an issue](https://github.com/Highsteads/ClaudeBridge/issues) if it does not.

Chat can answer questions about the house and control devices, but it cannot act on the Mac itself, so it will not write a script to disk or check its own work the way Claude Code does. The comparison is on the Dashboards site's [beginner's page](https://highsteads.github.io/Dashboards/no-coding-needed.html#can-i-use-claude-chat-instead-of-claude-code).

**Plugins → Claude Bridge → Print MCP Client Connection Information** prints that entry with the right path for your Mac, and the settings for the desktop app on another machine: one for your home network and, if you have an Indigo Reflector, one for use away from home. Those two use a helper called `mcp-remote`, which needs Node.js on that machine, and they take the access key in the settings themselves.

## Setting Claude Code up by hand

You need this if you unticked **Auto-configure Claude Code**, or you run Claude Code on another Mac or as another Mac user. That Mac needs `python3`, as [above](#what-you-need). If you only want to start Claude Code in a folder outside your home folder on the Indigo Mac, step 3 is all you need.

1. Copy `indigo_mcp_proxy.py` out of the plugin (right-click `Claude Bridge.indigoPlugin`, choose **Show Package Contents**, and open `Contents/Server Plugin`) into
   `/Library/Application Support/Perceptive Automation/Scripts/` — on another Mac, any folder will do, as long as you use that path in step 3.
2. Open the copy in a text editor and put your access key between the quotes on the line that starts `BEARER_TOKEN`. On another Mac, also change `INDIGO_HOST` from `localhost` to the Indigo Mac's network address — the four numbers such as `192.168.1.20` — and change `INDIGO_SCHEME` and `INDIGO_PORT` if your web server does not use plain `http` on port 8176.
3. Tell Claude Code about it. This command, typed in Terminal, makes it available in every folder you start Claude Code from:

   ```
   claude mcp add --scope user indigo-mcp -- python3 "/Library/Application Support/Perceptive Automation/Scripts/indigo_mcp_proxy.py"
   ```

   A copy on another Mac does not update itself. Claude and **Print Plugin Health** say when it is out of date, and you then copy it again.

4. Start Claude Code again and check with `/mcp`, as in step 4 above.

### Connecting over HTTP instead

Claude Code can also reach the plugin straight through Indigo's web server, without the go-between script carrying each request. It then uses the newest version of the protocol. The script, and `python3` to run it, are still needed for one small job: Claude Code runs it with `--headers` to fetch your access key, so the key never has to go into Claude Code's settings. On the Indigo Mac, after step 2 above:

```
claude mcp remove --scope user indigo-mcp
claude mcp add-json --scope user indigo-mcp '{"type": "http", "url": "http://localhost:8176/message/com.clives.indigoplugin.claudebridge/mcp/", "headersHelper": "python3 '"'"'/Library/Application Support/Perceptive Automation/Scripts/indigo_mcp_proxy.py'"'"' --headers"}'
```

**Plugins → Claude Bridge → Print MCP Client Connection Information** prints these two lines for your own setup, so you can copy them rather than type them. Choose **Straight to Indigo over HTTP** under **Connect Claude Code** in the plugin's settings as well, so the plugin keeps `.mcp.json` the same way. One thing to know: after the Mac restarts, Claude Code may start before Indigo's web server and show **indigo-mcp** as failed. Type `/mcp` and reconnect it.
