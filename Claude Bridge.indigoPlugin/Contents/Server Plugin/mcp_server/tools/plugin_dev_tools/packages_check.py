#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    packages_check.py
# Description: Compare a plugin's Packages folder with its requirements.txt and
#              with the install record of each library in it.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

"""
Whether the libraries a plugin needs are really in its bundle.

Indigo runs pip for Contents/Server Plugin/requirements.txt when a plugin
starts, puts the libraries in Contents/Packages and leaves a success marker
there. While the marker is there it does not look again, so a folder that has
lost some of its files stays that way until the plugin fails on an import.
When the whole folder has gone the marker has gone with it, and the next start
installs everything afresh.

Files in, dict out: nothing here changes anything or asks Indigo.
"""

import csv
import glob
import os
import re
from typing import Any, Dict, List, Optional, Tuple

_REQUIREMENT_RE = re.compile(
    r"^(?P<name>[A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)\s*(?:\[[^\]]*\])?\s*"
    r"(?P<rest>(?:[<>=!~;@(].*)?)$")
_PIN_RE = re.compile(r"^={2,3}\s*([^\s,;*]+)\s*$")
# Lines that bring in requirements of their own, which are not followed.
_MORE_RE = re.compile(r"^(-r|--requirement|-c|--constraint|-e|--editable)\b")
# What a plugin runs from. Other files a library lists (licences, compiled
# caches, command line scripts put outside the folder) are not judged.
_CODE_SUFFIXES = (".py", ".so", ".dylib")


def _normal(name: str) -> str:
    """A library's name as pip compares it: Foo_Bar, foo.bar and foo-bar are one."""
    return re.sub(r"[-_.]+", "-", str(name)).lower()


# A version as pip reads it, in any of the spellings it takes: 2024.07.04 is
# 2024.7.4, 1.0-beta1 is 1.0b1, 1.0-1 is 1.0.post1 (packaging.python.org,
# "Version specifiers"). Python has no reader for these of its own.
_VERSION_RE = re.compile(
    r"v?(?:(?P<epoch>[0-9]+)!)?(?P<release>[0-9]+(?:\.[0-9]+)*)"
    r"(?:[-_.]?(?P<pre>alpha|beta|preview|pre|rc|a|b|c)[-_.]?(?P<pre_n>[0-9]*))?"
    r"(?:-(?P<bare_post>[0-9]+)|[-_.]?(?P<post>post|rev|r)[-_.]?(?P<post_n>[0-9]*))?"
    r"(?:[-_.]?(?P<dev>dev)[-_.]?(?P<dev_n>[0-9]*))?"
    r"(?:\+(?P<local>[a-z0-9]+(?:[-_.][a-z0-9]+)*))?")
_PRE_NAMES = {"alpha": "a", "beta": "b", "c": "rc", "pre": "rc", "preview": "rc"}


def _version_key(text: str) -> Optional[Tuple[Tuple[Any, ...], str]]:
    """(what pip compares, the local "+x" part), or None when `text` is not a
    version pip would understand."""
    m = _VERSION_RE.fullmatch(str(text).strip().lower())
    if m is None:
        return None
    release = [int(n) for n in m["release"].split(".")]
    while len(release) > 1 and release[-1] == 0:
        release.pop()
    pre = (_PRE_NAMES.get(m["pre"], m["pre"]), int(m["pre_n"] or 0)) if m["pre"] else None
    post = int(m["bare_post"] or m["post_n"] or 0) if m["bare_post"] or m["post"] else None
    dev = int(m["dev_n"] or 0) if m["dev"] else None
    return ((int(m["epoch"] or 0), tuple(release), pre, post, dev),
            re.sub(r"[-_]", ".", m["local"] or ""))


def _same_version(pin: str, installed: str) -> Optional[bool]:
    """Whether an exact pin is met, by pip's rules, or None when one of the two
    is not in a form that can be compared. A local part on the installed one
    (2.0+cpu) counts only when the pin has one too."""
    wanted, there = _version_key(pin), _version_key(installed)
    if wanted is None or there is None:
        return None
    return wanted[0] == there[0] and (not wanted[1] or wanted[1] == there[1])


def read_requirements(path: str) -> Tuple[List[Dict[str, str]], List[str]]:
    """([{"name", "pin", "condition"}], lines not understood). `pin` is set for
    an exact ==version, `condition` for one that applies only on some systems."""
    try:
        with open(path, encoding="utf-8-sig", errors="replace") as handle:
            text = handle.read()
    except FileNotFoundError:
        return [], []
    wanted, unread = [], []
    for raw in re.sub(r"\\\r?\n", " ", text).splitlines():
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        # Per-requirement options (--hash=...) follow the version.
        line = re.sub(r"\s--?[A-Za-z].*$", "", line).strip()
        if not line or (line.startswith("-") and not _MORE_RE.match(line)):
            continue                    # an option for pip, such as --index-url
        match = _REQUIREMENT_RE.match(line)
        if match is None:
            unread.append(raw.strip())
            continue
        rest, _, condition = match.group("rest").partition(";")
        pin = _PIN_RE.match(rest.strip())
        wanted.append({"name": match.group("name"), "pin": pin.group(1) if pin else "",
                       "condition": condition.strip()})
    return wanted, unread


def _metadata(info_dir: str, stem: str) -> Tuple[str, str]:
    """(name, version) from METADATA, or from the folder's own name."""
    name, _, version = stem.partition("-")
    try:
        with open(os.path.join(info_dir, "METADATA"), encoding="utf-8", errors="ignore") as f:
            for line in f:
                if not line.strip():
                    break                       # the headers end here
                if line.startswith("Name:"):
                    name = line.split(":", 1)[1].strip() or name
                elif line.startswith("Version:"):
                    version = line.split(":", 1)[1].strip() or version
    except OSError:
        pass
    return name, version or "?"


def _missing_files(packages_dir: str, info_dir: str) -> Tuple[List[str], int]:
    """(code files the record lists that are not there, how many it lists).
    Raises OSError when there is no record to go by."""
    root = os.path.realpath(packages_dir)
    gone, listed = [], 0
    with open(os.path.join(info_dir, "RECORD"), encoding="utf-8", errors="replace",
              newline="") as handle:
        for row in csv.reader(handle):
            rel = row[0] if row else ""
            if not rel.endswith(_CODE_SUFFIXES) or os.path.isabs(rel) or \
                    ".." in rel.split("/"):
                continue
            listed += 1
            if not os.path.isfile(os.path.join(root, rel)):
                gone.append(rel)
    return gone, listed


def inspect(bundle: str) -> Dict[str, Any]:
    """What a bundle's libraries look like against what it asks for.

    `missing` are requirements with nothing installed, `incomplete` are
    installed libraries some of whose code files have gone, `wrong_version` are
    exact pins another version sits in for, and `not_checked` is whatever could
    not be judged, each with why.
    """
    packages_dir = os.path.join(bundle, "Contents", "Packages")
    required, unread = read_requirements(
        os.path.join(bundle, "Contents", "Server Plugin", "requirements.txt"))
    exists = os.path.isdir(packages_dir)
    out: Dict[str, Any] = {
        "packages_dir": packages_dir, "packages_dir_exists": exists, "required": required,
        "packages": [], "missing": [], "incomplete": [], "wrong_version": [],
        "not_checked": [{"name": line, "why": "this line of requirements.txt was not understood"}
                        for line in unread],
        # Older Indigo versions write the marker without the Python version.
        "markers": sorted(glob.glob(os.path.join(glob.escape(packages_dir),
                                                 "*pip-install-log-success.txt"))),
    }
    entries = sorted(os.listdir(packages_dir)) if exists else []
    installed: Dict[str, List[str]] = {}
    for entry in entries:
        if not entry.endswith((".dist-info", ".egg-info")):
            continue
        info_dir = os.path.join(packages_dir, entry)
        name, version = _metadata(info_dir, entry.rsplit(".", 1)[0])
        installed.setdefault(_normal(name), []).append(version)
        out["packages"].append({"name": name, "version": version, "dist_info": entry})
        try:
            gone, listed = _missing_files(packages_dir, info_dir)
        except (OSError, csv.Error):
            out["not_checked"].append(
                {"name": name, "why": "it has no install record (RECORD) to compare its files with"})
            continue
        if gone:
            out["incomplete"].append({"name": name, "files_missing": len(gone),
                                      "files_listed": listed, "examples": gone[:3]})

    loose = [e for e in entries
             if not e.startswith((".", "__")) and e != "bin"
             and not e.endswith((".dist-info", ".egg-info"))
             and (e.endswith(_CODE_SUFFIXES) or os.path.isdir(os.path.join(packages_dir, e)))]
    folders = {_normal(os.path.splitext(e)[0]) for e in loose}
    if loose and not out["packages"]:
        out["not_checked"] += [{"name": e, "why": "it has no install record"} for e in loose]
    for req in required:
        versions = installed.get(_normal(req["name"]))
        if versions is None:
            if req["condition"]:
                out["not_checked"].append(
                    {"name": req["name"], "why": f"it is not there, and is only needed when "
                                                 f"{req['condition']}"})
            elif _normal(req["name"]) in folders:
                out["not_checked"].append(
                    {"name": req["name"], "why": "a folder of that name is there, with nothing "
                                                 "to say what version it is"})
            else:
                out["missing"].append(req["name"])
        elif req["pin"] and not req["condition"]:
            met = [_same_version(req["pin"], v) for v in versions]
            if False in met:
                out["wrong_version"].append({"name": req["name"], "wanted": req["pin"],
                                             "found": ", ".join(versions)})
            elif None in met:
                out["not_checked"].append(
                    {"name": req["name"], "why": f"version {', '.join(versions)} is there and "
                                                 f"{req['pin']} is asked for, and the two could "
                                                 f"not be compared"})
    return out


def name_list(items: List[Any]) -> str:
    names = [i["name"] if isinstance(i, dict) else str(i) for i in items]
    return names[0] if len(names) == 1 else f"{', '.join(names[:-1])} and {names[-1]}"


def summary(found: Dict[str, Any]) -> str:
    """One to three sentences: what is wrong and what puts it right."""
    if not found["packages_dir_exists"] or not found["packages"]:
        state = "There is no Packages folder" if not found["packages_dir_exists"] else \
            "The Packages folder holds no installed library"
        if not found["required"] and not found["not_checked"]:
            return f"{state}, and no requirements.txt asks for one: the plugin needs none."
        if not found["missing"]:
            return (f"{state} with an install record, so whether it is whole could not be "
                    f"checked: {name_list(found['not_checked'])}." if found["packages_dir_exists"]
                    else f"{state}. Nothing in requirements.txt is known to be missing, but "
                         + "; ".join(f"{n['name']}: {n['why']}" for n in found["not_checked"])
                         + ".")
        text = f"{state}, though requirements.txt asks for {name_list(found['missing'])}. "
        if found["markers"]:
            return text + ("Indigo's success marker is still there, so it will not install them by "
                           "itself: plugin_refresh_deps removes the marker, and the next start "
                           "installs them.")
        return text + ("Indigo installs them when the plugin next starts. Until then the running "
                       "copy can fail when it needs one.")
    said = []
    if found["missing"]:
        said.append(f"Missing from Packages: {name_list(found['missing'])}. "
                    + ("plugin_refresh_deps, then a restart, installs what is missing."
                       if found["markers"] else "Indigo installs them when the plugin next starts."))
    if found["incomplete"]:
        said.append(f"Files are missing from {name_list(found['incomplete'])}. An install does not "
                    f"replace a package folder that is still there: "
                    + ("delete the Packages folder and restart the plugin, and Indigo installs "
                       "everything afresh." if found["required"] else
                       "the plugin came with its own libraries, so install the plugin again."))
    if found["wrong_version"]:
        said.append(f"Not the version asked for: {name_list(found['wrong_version'])}. Delete the "
                    f"Packages folder and restart the plugin to get it.")
    if not said:
        said.append("Every library that could be checked is there and whole."
                    if found["not_checked"] else "Every library is there and whole.")
    if found["not_checked"]:
        said.append(f"Not checked: {name_list(found['not_checked'])}.")
    return " ".join(said)
