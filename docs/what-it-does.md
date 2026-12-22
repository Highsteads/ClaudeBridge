---
title: What it does
nav_order: 3
---

# What it does

Claude Bridge gives Claude **74 tools**, enough to read and change almost anything on your Indigo server. This page goes through them by what they let Claude do. You never need to name a tool — you ask in your own words and Claude picks the right one. Every tool is listed by name in the [Tool reference](tools.md), and the [How it works](how-it-works.md#read-write-and-admin) page explains the read, write and admin permissions mentioned below.

## Devices

- **Find any device** by name (all of it or some of its words, capitals and plurals optional), by id, by type — relay, dimmer, sensor, thermostat, fan, sprinkler — by the plugin it belongs to, by folder, or by its current state. Asking for "light" finds your lamps and dimmers, and "plug" finds your sockets. Long lists come a page at a time, sorted by name. When nothing is called what you asked for, Claude is told the closest results are near misses, not answers.
- **Read a device in full** — every state and setting, as it is right now.
- **Switch devices** on, off or over, set brightness, brighten and dim, set a colour, a white level or a colour temperature (each by itself, or together), ask a device for its status, and beep or ping it. Claude can use the device's name, and if a name could mean two devices, nothing is switched and Claude is shown both instead.
- **Switch something for a set time** — "turn the fan on for ten minutes" or "switch that off in half an hour" is one request. Indigo's own timer does the timing, so it happens even after the conversation has ended, and Claude can cancel a waiting one on a single device without disturbing anything else. The time is in whole seconds. Setting one needs **write**, and cancelling one needs **admin**. A plain "on" later does not cancel the timer, so if Claude Bridge set one that is still to come, the reply says when it will act.
- **Fans, sprinklers and locks** — fan speeds, running a sprinkler for the minutes you give each zone or its last schedule again, its pause, resume and stop, and locking and unlocking. Locks need **admin**, because they are the security of the house.
- **A confirm step for doors and locks.** Locks, garage and door controllers, and any device you list wait for Claude to confirm that you asked for the action yourself, so an instruction it read somewhere is much less likely to open a door. Automations that reach a door, and plugin actions with a lock in their settings, wait too. Python, scripts and raw server requests are not covered. You are not asked anything. See [Security](security.md#the-confirm-step).
- **Turn a device's communication off and on**, rename it, copy it and move it to another folder.
- **Zero the energy total** on a plug that measures energy, to start a fresh measurement. This needs **admin**, because the old figure cannot be put back.
- **Run a plugin's own device actions**, the ones under **Device → Actions** in Indigo that belong to a particular plugin. This needs **admin**.
- **See which actions a plugin offers** before running one: their names, whether each needs a device, and the settings each takes. Give a device and Claude lists only the actions that suit it.
- **Whole-house commands** — Indigo's own all-lights-on, all-lights-off and all-off. These reach only devices Indigo talks to directly, such as Z-Wave. Devices that belong to plugins, such as Zigbee2MQTT or Shelly ones, do not hear them, and Claude tells you so.

## Heating

- **Every thermostat and radiator valve at a glance**, with its mode, setpoints, temperatures and whether it is heating, in the units Indigo shows.
- **Change a thermostat** — set a temperature, step it up or down, and change the heating, cooling and fan modes, in any combination in one request. It works with any Indigo thermostat, including Evohome, RAMSES and Z-Wave ones.

## The whole house

- **A summary of the house** — alarms, errors and low batteries first, then what is open, unlocked or left on, key variables, and how many devices and automations you have. It names only the devices worth a mention, and says how many it left out. Ask for every device and you get the full list.
- **What is open, unlocked and moving** — doors, windows, locks, motion, presence, and leak, smoke and carbon monoxide alarms, with how many of each were looked at. A sensor that is disabled, in error or not answering is named as not known, never counted as shut. A garage door that reports its own state speaks for the sensors it uses, and the door of a washing machine or dishwasher is left out. If a sensor reads "on" when shut, list it in the [settings](configuration.md).
- **A written report** of the house, which Claude can show you as it stands, covering energy, heating, security, devices, alerts and automations.
- **Energy**, if you use my Sigenergy Energy Manager plugin — the battery, solar and grid right now (or the last known figures and their time, when the inverter is not answering), day-by-day totals, and one period compared with another. Without that plugin Claude can still read a meter's or smart plug's own figures from the device's history.

## Variables, action groups, triggers and schedules

- **Variables** — list, read, create and change them, and organise them into folders.
- **Action groups** — list them, read every step, run them, copy them and move them to another folder.
- **Triggers and schedules** — list them, read every detail including conditions and steps, and switch them on or off, if you like for a set time ("silence the hall motion trigger for half an hour"). Claude can run a schedule or trigger straight away, and change an automation's name and description, and what a device or variable trigger watches. Claude can copy a trigger or schedule, which arrives switched off so it does not run beside the original, and move either to another folder.
- **Find an automation by name** — search triggers, schedules and control pages by their names and descriptions, as well as devices, variables and action groups.
- **What uses what** — for any device, variable or action group, every trigger, schedule, action group and script that refers to it, and the settings of other devices and plugins that hold its id, so you know what you would break before you change or delete it.
- **What can switch this?** — for one device, every schedule (with its days and times), trigger, action group, script, control page button and plugin setting that can change it, a whole-house step such as All Off included.
- **What switched this?** — for a device that changed, what most likely did it, with the evidence, or that Claude cannot tell. [Asking what switched something](working-with-claude.md#asking-what-switched-something) says what it can name and what "cannot tell" means.

## Scripts

- **Read, write, create and run** the Python scripts in both of Indigo's script folders, `Python Scripts` and `Scripts`. Writing and running scripts needs **admin**. A script with a syntax error is saved all the same, and Claude is told the line.
- **A backup before every change.** Each time Claude changes a script, the old version is saved first, and the newest five backups of each script are kept, along with every one from the last 30 days. If the new text is the same as the old, nothing is written and no backup is made. Deleting a script only moves it to an `_archived` folder.
- **Long runs carry on in the background.** A script that takes more than a few seconds keeps running while Claude collects the result later, so it does not hold up Indigo's web server for as long as it takes. [How it works](how-it-works.md#keeping-answers-quick) says how long Claude waits, and what else waits meanwhile.

## Plugins

- **Every installed plugin** with its version and whether it is running, and which plugins have an update waiting.
- **Restart a plugin** and report whether it came back, which version is running, how many of its devices are in error, and any error it logged on the way. This needs **admin**. A plugin whose start-up code failed may do nothing even though Indigo calls it running, so the reply gives that error by itself (`startup_error`). If the event log could not be read, the reply says so (`log_not_read`) and the counts of errors are left blank, never given as none.
- **Check a plugin you are writing** — its XML files against Indigo's naming rules, its JavaScript, its Python, the differences between your working copy and the installed one, and the versions of the libraries it bundles, in one request.
- **Click a plugin's menu item**, or any item in the Indigo client's own menus. This needs **admin**, and the Indigo client must be open on the Mac.

## The event log and history

- **Search the event log** by words, by plugin, by errors or warnings, or by time — including entries older than the Indigo window shows, because it reads the log files themselves.
- **A device's history**, and **a variable's history**, from Indigo's SQL Logger, whether it uses SQLite (its standard database) or PostgreSQL. For a variable Claude can say how long each value held, which answers questions such as "how long was the heating on today". For a device Claude can ask for hourly or daily figures (the average, lowest, highest and last reading in each hour or day, and for a switch the share of the time it was on) instead of every row, and can list which states the SQL Logger keeps for it. Either can be read for a stretch you choose, such as Tuesday from 6pm to 9pm (Claude fills in the tool's `after` and `before`), and when nothing changed in it Claude is told what the value was beforehand. One question covers at most 31 days.

## Checking the system

- **Health checks** — devices in error, low batteries, devices that have not changed for days, variables no script uses, duplicate names, scripts that name deleted devices, settings left behind by removed plugins, very large files, and, after an Indigo upgrade, anything new in Indigo worth using.
- **The Mac itself** — disk space, memory and how long it has been running.
- **Your Indigo server** — its folders, web server and Reflector addresses, location and today's sunrise and sunset.
- **Control pages** — every page and every control on it, with any control whose device or variable no longer exists picked out.

## Messages

- **Pushover notifications** to your own devices, through the Pushover account set up in Indigo, with the [sound you choose](configuration.md#notifications), and **lines in the Indigo Event Log**.
- **E-mail** through the e-mail account set up in Indigo. This needs **admin**, because it can go to any address.

## Z-Wave

With **admin**, Claude can set a Z-Wave device's configuration parameters from the numbers in its manual, heal the network, and start adding or removing a device. Removing needs the same two yeses as a delete, because a removed device has to be paired again.

When Claude waits for the device to answer a setting, the reply says whether the device acknowledged it. If Indigo ever reports the setting as queued for a sleeping device's next wake, the reply says that instead. While Z-Wave is turned off in Indigo's **Interfaces** menu, Indigo refuses Z-Wave commands, and Claude is told so.

## Running Python

With **admin**, Claude can run any Python inside Indigo, for the rare job no tool covers. That is full control of your Indigo server, so give an admin key only to a client you would trust with the Mac itself.

## Event webhooks

When you turn them on, event webhooks let Indigo send a signed message to a web address you run the moment something happens — "when a leak sensor trips", "if the battery drops below 20%", "when the garage has been open for ten minutes". They are off when you install the plugin, and can only reach the addresses you allow. Creating one needs **admin**. There are two small example receivers in the [examples folder](https://github.com/Highsteads/ClaudeBridge/tree/main/examples) on GitHub.

## Tools from other plugins

Any Indigo plugin can add tools of its own. The plugin finds them by itself and lists them to Claude under that plugin's name — the Dashboards plugin's appear as `dashboards_get_status`, `dashboards_set_camera` and so on. **Allow plugin-provided tools to make changes** in the [settings](configuration.md#tools-from-other-plugins) decides whether they may change anything.

## What it cannot do

- **Claude cannot create a trigger or a schedule**, or change the steps and conditions of an existing one. It can read them all, and change an automation's name and description and what a trigger watches. The rest you do in Indigo.
- **It cannot tell you that an action group worked.** When Claude runs one, the reply lists the devices and variables its own steps act on, and says when it includes a script or a plugin action that may do more. It does not check what happened.
- **It cannot hide one action group from a key.** A key with **write** can ask for any of them. With the [confirm step](security.md#the-confirm-step) on, one that reaches a lock, a door or a device you listed, or runs a script, waits for a confirmation first, which the same key can send. See [What a write key can do](security.md#what-a-write-key-can-do).
- **It reads the SQL Logger when that uses SQLite or PostgreSQL**, and nothing else. For PostgreSQL it needs the SQL Logger plugin installed, because it uses that plugin's driver.
- **It deletes nothing unless you let it.** Deleting a device, variable, automation or folder needs **admin** and the delete setting switched on — see [How it works](how-it-works.md#deleting-needs-two-yeses).
- **It checks, but you decide.** Read what Claude has written and try the change. The point of the plugin is that checking is one question away.
