"""
Script tools handler for ClaudeBridge MCP server.

Provides read, write, create, run, and log access to the Indigo Scripts folders,
allowing Claude to inspect, debug, update, and execute automation scripts directly.

The active scripts folder is resolved at runtime:
  1. <PA base>/Python Scripts — primary location (preferred, ~35 scripts)
  2. <PA base>/Scripts        — secondary location (rarely used)

For reads, both folders are searched (Python Scripts first).

Tools:
  - read_script(name)               : return full content of a script
  - write_script(name, content)     : overwrite a script (auto-backup created)
  - create_script(name, content)    : create a new script (fails if exists) —
                                      both reached through the write_script tool
  - delete_script(name)             : move a script to the _backups/_archived subfolder
  - list_script_backups(name)       : list auto-backups for a script
  - run_script(name)                : execute a script in the Indigo Python context
  - log_message(message, level)     : write a message to the Indigo on-screen log
"""

import io
import logging
import os
import re
import shutil
import stat as _stat
import tempfile
import tokenize
import warnings
from datetime import datetime, timedelta
from typing import Any, Dict, Optional, Tuple

try:
    import indigo
except ImportError:
    pass

from ...client_setup import PROXY_NAME, scripts_dir_for
from ...common import exec_lock, run_host
from ...common.text_safety import exception_text, server_log
from ..base_handler import BaseToolHandler, CallerError
from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...common.log_levels import resolve as resolve_level

BACKUP_DIR_NAME = "_backups"
# A backup goes only when it is neither one of the newest five nor from the
# last 30 days. By count alone, six quick edits pushed out the last good copy.
MAX_BACKUPS_PER_SCRIPT = 5
KEEP_BACKUP_DAYS = 30
NEW_SCRIPT_MODE = 0o644


# How a backup's name says which script folder it came from. The two folders
# share one _backups folder, and may each hold a script of the same name.
_FOLDER_TAGS = {"Python Scripts": "python-scripts", "Scripts": "scripts"}


def _backup_name_re(stem: str) -> "re.Pattern":
    """Matches ONLY "<stem>.<timestamp>.<folder>.py", the names _make_backup
    writes, and "<stem>.<timestamp>.py", as it wrote them before 22-12-2026.

    One pattern for pruning and listing: a plain startswith("<stem>.") also
    matches a SIBLING script whose name starts with this one plus a dot (e.g.
    'foo' would sweep up 'foo.bar' backups)."""
    # Case-blind, like the disk (APFS): backups written under two spellings
    # of one script's name are one script's backups (finding 90).
    return re.compile(r"^" + re.escape(stem) + r"\.(\d{8}_\d{6}(?:_\d+)?)(?:\.("
                      + "|".join(_FOLDER_TAGS.values()) + r"))?\.py$", re.IGNORECASE)


def _script_stem(name: str) -> str:
    """'MyScript.py' -> 'MyScript'. Only a trailing .py goes: replace(".py", "")
    also cut it out of the MIDDLE of a name ('a.py_old.py' -> 'a_old')."""
    base = os.path.basename((name or "").strip())
    return base[:-3] if base.endswith(".py") else base


def _scripts_dir() -> str:
    """
    Return the primary Indigo Python scripts folder (used for new writes).

    Resolution order:
      1. <PA base>/Python Scripts — primary location (~35 scripts, preferred)
      2. <PA base>/Scripts        — secondary / fallback
      3. <PA base>/Python Scripts — default if neither exists (created on first write)
    """
    pa_base        = os.path.dirname(indigo.server.getInstallFolderPath())
    python_scripts = os.path.join(pa_base, "Python Scripts")
    scripts        = os.path.join(pa_base, "Scripts")
    if os.path.isdir(python_scripts):
        return python_scripts
    if os.path.isdir(scripts):
        return scripts
    return python_scripts  # default — will be created on first write


def _all_scripts_dirs() -> list:
    """Return all script folders that exist, Python Scripts first."""
    pa_base        = os.path.dirname(indigo.server.getInstallFolderPath())
    python_scripts = os.path.join(pa_base, "Python Scripts")
    scripts        = os.path.join(pa_base, "Scripts")
    return [d for d in [python_scripts, scripts] if os.path.isdir(d)]


def _backup_dir() -> str:
    return os.path.join(_scripts_dir(), BACKUP_DIR_NAME)


class ProtectedScriptError(CallerError):
    """The name reaches the Claude Code proxy the plugin deploys into Scripts/."""

    def __init__(self, name: str):
        super().__init__(
            f"'{name}' is Claude Bridge's own Claude Code proxy ({PROXY_NAME}). It holds "
            f"the web server's access key, so the script tools never read, list, write, "
            f"archive or run it. It is rewritten every time the plugin starts.")


class ScriptFolderError(CallerError):
    """A script name with a folder part the script tools do not reach."""


def _deployed_proxy_path() -> str:
    """Where client_setup deploys the proxy: <PA base>/Scripts/indigo_mcp_proxy.py."""
    return str(scripts_dir_for(indigo.server.getInstallFolderPath()) / PROXY_NAME)


def is_protected_script(path: str) -> bool:
    """True if path is, or names, the deployed proxy.

    The deployed proxy carries the live bearer token — the ADMIN key when there
    is no scopes.json — and it sits in Scripts/, which read_script searches. So
    a read key could have read the admin key out of it. The name is compared
    case-blind (macOS volumes usually are), and an existing file is compared by
    identity too, so a symlink or hard link to the proxy under another name is
    caught as well."""
    if os.path.basename(path).casefold() == PROXY_NAME.casefold():
        return True
    if not os.path.isabs(path):
        return False
    try:
        proxy = _deployed_proxy_path()
        return os.path.exists(path) and os.path.exists(proxy) and os.path.samefile(path, proxy)
    except (OSError, TypeError, ValueError):
        return False


def _same_folder(a: str, b: str) -> bool:
    """Whether two paths are one folder. By identity where both exist, as the
    disk is usually case-blind and either path may go through a link."""
    try:
        return os.path.realpath(a) == os.path.realpath(b) or os.path.samefile(a, b)
    except (OSError, ValueError):       # not there, or no path at all (a zero byte)
        return False


def _split_name(name: str) -> Tuple[str, str]:
    """A caller's script name as (folder part, file name). "./x.py" has no
    folder part: a dot names no folder."""
    folder, base = os.path.split((name or "").strip())
    if not folder.startswith("/") and all(part in ("", ".") for part in folder.split("/")):
        folder = ""
    return folder, base


def _folder_for(folder: str, name: str, allow_backups: bool = False) -> str:
    """The script folder that the folder part of a caller's script name means.

    "Python Scripts/x.py", "Scripts/x.py" and a full path to either are fine.
    Any other folder is refused by name. It used to be dropped, so a script
    asked for in one place was read, overwritten or run in another."""
    pa_base = os.path.dirname(indigo.server.getInstallFolderPath())
    scripts_dirs = _all_scripts_dirs() or [_scripts_dir()]
    accepted = list(scripts_dirs)
    if allow_backups:
        accepted.append(_backup_dir())
    wanted = os.path.join(pa_base, folder)      # a full path is left as it is
    if folder.rstrip("/") == BACKUP_DIR_NAME:
        wanted = _backup_dir()
    for known in accepted:
        if _same_folder(wanted, known):
            return known
    raise ScriptFolderError(
        f"'{name}' is in the folder '{folder}', and the script tools only reach a file "
        f"directly inside {' or '.join(repr(d) for d in accepted)}. Nothing was done. "
        f"Give the script's name on its own, or with one of those folders.")


def _checked_name(name: str) -> Tuple[str, str]:
    """(folder part, file name ending in .py) of a caller's script name."""
    folder, base = _split_name(name)
    if not base or base in (".", "..") or "\0" in folder + base:
        raise ScriptFolderError("That is not a script's name: give a file name such as "
                                "'MyScript.py'. Nothing was done.")
    return folder, base if base.endswith(".py") else base + ".py"


def _within_reach(path: str) -> bool:
    """Whether the file a path really leads to is inside a script folder, at
    any depth. The one rule for a link, however the script was named."""
    full = os.path.realpath(path)
    return any(full == home or full.startswith(home + os.sep)
               for home in map(os.path.realpath, _all_scripts_dirs() + [_scripts_dir()]))


def _also_in(name: str, path: str) -> Dict[str, str]:
    """{"also_in": the other script} when a script named without its folder is
    in both script folders, so the caller can see which one was used."""
    if _split_name(name)[0]:
        return {}
    for folder in _all_scripts_dirs():
        other = os.path.join(folder, _on_disk_name(folder, os.path.basename(path)))
        if not _same_folder(folder, os.path.dirname(path)) and os.path.isfile(other):
            return {"also_in": other}
    return {}


def _resolve(name: str, allow_backups: bool = False) -> str:
    """
    Return full path for a script name (adds .py if missing).

    A name on its own is looked for in Python Scripts first, then Scripts, and
    falls back to the primary folder for a new file. A name with a folder part
    must mean a file directly inside one of those folders (_folder_for), or
    inside _backups when allow_backups is set; it is never tried under its bare
    file name instead. Either way the real path is asserted to live inside an
    allowed folder, which catches a symlink pointing outside.
    """
    folder, name = _checked_name(name)
    if is_protected_script(name):
        raise ProtectedScriptError(name)
    if folder:
        return _resolve_in(folder, name, allow_backups)

    for folder in _all_scripts_dirs():
        candidate = os.path.join(folder, _on_disk_name(folder, name))
        if os.path.isfile(candidate) and _within_reach(candidate):
            if is_protected_script(candidate) or _is_proxy_backup(candidate):
                raise ProtectedScriptError(name)
            return candidate
    # Not found in any folder — return path in primary folder for creation
    target = os.path.join(_scripts_dir(), name)
    if not _within_reach(target):
        raise ScriptFolderError(_LINK_REFUSAL.format(name=name, home=os.path.dirname(target)))
    if is_protected_script(target):
        raise ProtectedScriptError(name)
    return target


_LINK_REFUSAL = ("'{name}' in '{home}' is a link that leads outside the script folders, so the "
                 "script tools leave it alone. Nothing was done.")


def _is_proxy_backup(path: str) -> bool:
    """Whether a path leads to a backup of the proxy, which holds the access
    key as the proxy does."""
    return os.path.basename(os.path.realpath(path)).casefold().startswith(
        PROXY_NAME.casefold()[:-3] + ".")


def _resolve_in(folder: str, name: str, allow_backups: bool) -> str:
    """The path of a script named together with its folder."""
    home = _folder_for(folder, os.path.join(folder, name), allow_backups)
    path = os.path.join(home, _on_disk_name(home, name))
    if is_protected_script(path) or _is_proxy_backup(path) or _is_proxy_backup(name):
        raise ProtectedScriptError(name)
    if not _within_reach(path):
        raise ScriptFolderError(_LINK_REFUSAL.format(name=name, home=home))
    return path


def _on_disk_name(folder: str, name: str) -> str:
    """The spelling the file has on disk, if a file in `folder` matches `name`
    ignoring case; else `name` unchanged. The disk is case-blind, so a path in
    the caller's spelling opens the file, but backups and replies named after
    it split one script into two (finding 90)."""
    try:
        entries = os.listdir(folder)
    except OSError:
        return name
    if name in entries:
        return name
    wanted = name.casefold()
    for entry in entries:
        if entry.casefold() == wanted:
            return entry
    return name


def _content_problem(content: Any) -> Optional[str]:
    """Why `content` cannot be written as a script, or None. Checked before
    any backup or file is made, so a refusal leaves nothing behind (84)."""
    if not isinstance(content, str):
        return f"content must be text (a string), got {type(content).__name__}"
    try:
        content.encode("utf-8")
    except UnicodeEncodeError as exc:
        return f"content cannot be saved as UTF-8 text ({exc.reason} at position {exc.start})"
    return None


def _python_problem(content: str, path: str) -> Dict[str, Any]:
    """What is wrong with the saved text as Python, found by compiling it as
    Python would read the file, without running it. Fields for the reply, or
    {} for none. The text is saved all the same: it may be half finished."""
    data = content.encode("utf-8")
    try:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")     # a warning is not a refusal, nor for the log
            compile(data, path, "exec", dont_inherit=True)
        encoding = tokenize.detect_encoding(io.BytesIO(data).readline)[0]
    except SyntaxError as exc:
        return {"syntax_error": {"line": exc.lineno, "message": str(exc.msg)},
                "warning": ("The script is saved, but it is not valid Python"
                            + (f" (line {exc.lineno}: {exc.msg})" if exc.lineno
                               else f" ({exc.msg})")
                            + ", so it cannot run until that is put right.")}
    except Exception as exc:                    # noqa: BLE001 - too deep, too large
        return {"warning": f"The script is saved, but Python could not check it "
                           f"({exception_text(exc)[:200]})."}
    if not encoding.startswith("utf-8") and not content.isascii():
        return {"warning": (f"The script is saved as UTF-8, but its first lines tell Python to "
                            f"read it as {encoding}, so its accented letters will be read "
                            f"wrongly. Change that line to utf-8.")}
    return {}


def _read_source(path: str) -> Tuple[str, Dict[str, Any]]:
    """(text, extra reply fields) of a script, read as Python reads it: a byte
    order mark is dropped and a declared encoding followed. A file that is not
    what it says it is comes back read as UTF-8, with a warning, and with
    replacement characters if it is not that either."""
    with open(path, "rb") as fh:
        data = fh.read()
    extra: Dict[str, Any] = {}
    try:
        encoding = tokenize.detect_encoding(io.BytesIO(data).readline)[0]
        text = data.decode(encoding)
        if not encoding.startswith("utf-8"):
            extra = {"encoding": encoding,
                     "warning": (f"This file is saved as {encoding}. write_script saves UTF-8, "
                                 f"so if you write this text back, change the coding line to "
                                 f"utf-8 as well.")}
    except (SyntaxError, UnicodeDecodeError, LookupError):
        text = data.decode("utf-8", errors="replace")
        if "\ufffd" in text:
            extra = {"warning": ("This file could not be read in the encoding it is meant to be "
                                 "in, so some characters are shown as U+FFFD. Do not write this "
                                 "text back: it would save the damage.")}
        else:
            extra = {"warning": ("Python cannot read this file in the encoding its coding line "
                                 "names, so it will not run. It was read here as UTF-8 and is "
                                 "shown whole. Change that line to utf-8.")}
    return text.replace("\r\n", "\n").replace("\r", "\n"), extra


def _holds_already(path: str, content: str) -> bool:
    """Whether the file is byte for byte what `content` would be written as.
    A file that cannot be read counts as different, so the write goes on."""
    try:
        with open(path, "rb") as fh:
            return fh.read() == content.encode("utf-8")
    except OSError:
        return False


def _backup_time(stamp: str) -> Optional[datetime]:
    """When a backup was taken, from the time in its name. The file's own date
    is the script's, copied with it. None for a name that holds no real time,
    and such a file is never removed."""
    try:
        return datetime.strptime(stamp[:15], "%Y%m%d_%H%M%S")
    except ValueError:
        return None


def _make_backup(script_path: str) -> Optional[str]:
    """
    Copy script_path to _backups/<name>.YYYYMMDD_HHMMSS_ffffff.<folder>.py.
    Then removes backups that are both past the newest MAX_BACKUPS_PER_SCRIPT
    and more than KEEP_BACKUP_DAYS old.
    Returns backup path or None on failure.
    """
    backup_dir = _backup_dir()
    os.makedirs(backup_dir, exist_ok=True)

    base = os.path.basename(script_path)          # e.g. MyScript.py
    stem = base[:-3]                               # e.g. MyScript
    # Microsecond precision so two writes in the same second cannot collide and
    # silently overwrite the earlier backup.
    ts   = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    tag  = _FOLDER_TAGS.get(os.path.basename(os.path.dirname(script_path)))
    dest = os.path.join(backup_dir, f"{stem}.{ts}.{tag}.py" if tag else f"{stem}.{ts}.py")

    try:
        shutil.copy2(script_path, dest)
    except OSError:
        return None

    # Prune old backups for this script. Match ONLY "<stem>.<timestamp>.py" — a
    # plain startswith("<stem>.") also matches a SIBLING script whose name starts
    # with this one plus a dot (e.g. pruning 'foo' would sweep 'foo.bar' backups,
    # or delete the backup just created). Requiring a timestamp after the dot
    # confines the prune to this script's own backups. The other folder's script
    # of the same name keeps its own; a backup with no folder in its name is
    # taken for the script the bare name means.
    try:
        ours = {tag}
        first = next((d for d in _all_scripts_dirs() if os.path.isfile(os.path.join(d, base))),
                     None)
        if first is None or _same_folder(first, os.path.dirname(script_path)):
            ours.add(None)
        ts_re = _backup_name_re(stem)
        found = ((ts_re.match(e.name), e.path) for e in os.scandir(backup_dir))
        backups = sorted(((m.group(1), path) for m, path in found
                          if m and (m.group(2) and m.group(2).lower()) in ours), reverse=True)
        oldest_kept = datetime.now() - timedelta(days=KEEP_BACKUP_DAYS)
        for stamp, path in backups[MAX_BACKUPS_PER_SCRIPT:]:
            taken = _backup_time(stamp)
            if taken is not None and taken < oldest_kept:
                try:
                    os.remove(path)
                except OSError:
                    pass
    except OSError:
        pass

    return dest


_LOG_MESSAGE_LEVELS = ("INFO", "WARNING", "ERROR", "DEBUG", "CRITICAL")
# Other spellings read as one of those, in any case: "WARN" and an empty level
# were honoured before 3.12.4 and still are.
_LOG_MESSAGE_ALIASES = {"WARN": "WARNING", "": "INFO"}


def _refused(why: str) -> Dict[str, Any]:
    """An ordinary refusal: fixed words about what the caller sent, marked so
    that the dispatcher's error scrub lets the caller see them."""
    return {"success": False, "argument_refused": True, "error": why}


class ScriptToolsHandler(BaseToolHandler):
    """Handler for reading, writing, and managing Indigo Python scripts."""

    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None,
    ):
        super().__init__(tool_name="script_tools", logger=logger)
        self.data_provider = data_provider

    def handle_exception(self, e: Exception, context: str = "") -> dict:
        """As the base class, but a refusal to touch the deployed proxy, or a
        folder out of reach, is marked, so the dispatcher's error scrub for
        write_script still lets the caller see why (the text is the plugin's
        own, never file content)."""
        result = super().handle_exception(e, context)
        if isinstance(e, ProtectedScriptError):
            result["protected_script"] = True
        elif isinstance(e, ScriptFolderError):
            result["argument_refused"] = True
        return result

    # ────────────────────────────────────────────────────────────────────────
    # read_script
    # ────────────────────────────────────────────────────────────────────────

    def read_script(self, name: str) -> Dict[str, Any]:
        """Return the full content of a Python script by name."""
        self.log_incoming_request("read_script", {"name": name})
        try:
            path = _resolve(name, allow_backups=True)
            if not os.path.isfile(path):
                return {"success": False,
                        "error": f"Script '{name}' not found at {path}"}
            content, extra = _read_source(path)
            stat = os.stat(path)
            result = {
                "success":      True,
                "name":         os.path.basename(path),
                "path":         path,
                "scripts_dir":  _scripts_dir(),
                "size_kb":      round(stat.st_size / 1024, 1),
                "modified":     datetime.fromtimestamp(stat.st_mtime).strftime("%Y-%m-%d %H:%M"),
                "lines":        content.count("\n") + 1,
                "content":      content,
                **extra, **_also_in(name, path),
            }
            self.log_tool_outcome("read_script", True,
                                  f"Read {result['lines']} lines from '{name}'")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "read_script")

    # ────────────────────────────────────────────────────────────────────────
    # write_script
    # ────────────────────────────────────────────────────────────────────────

    def write_script(self, name: str, content: str) -> Dict[str, Any]:
        """
        Overwrite an existing script with new content.
        A timestamped backup is created in _backups/ before writing. When the
        new content is what the file holds already, neither is done.
        Fails if the script does not already exist — write_script(create=true) makes new ones.
        """
        self.log_incoming_request("write_script", {"name": name})
        problem = _content_problem(content)
        if problem:
            return _refused(f"Script '{name}' not written: {problem}.")
        try:
            path = _resolve(name)
            if not os.path.isfile(path):
                return _refused(f"Script '{name}' does not exist. To create a new "
                                f"script, call write_script with create=true.")

            if _holds_already(path, content):
                message = (f"'{path}' already holds exactly this text, so nothing was "
                           f"written and no backup was taken.")
                self.log_tool_outcome("write_script", True, message)
                return {"success": True, "name": os.path.basename(path), "path": path,
                        "lines": content.count("\n") + 1, "unchanged": True,
                        "message": message, **_python_problem(content, path),
                        **_also_in(name, path)}

            # Refuse to overwrite a live script if the pre-write backup failed —
            # the whole point of the auto-backup is to make this reversible. A
            # silent backup failure followed by a successful overwrite is
            # unrecoverable data loss.
            backup = _make_backup(path)
            if backup is None:
                msg = (f"Refusing to overwrite '{name}' — the pre-write backup "
                       f"failed (disk full or permissions?). No changes made.")
                self.log_tool_outcome("write_script", False, msg)
                return _refused(msg)

            # Atomic write: stage to a temp file in the SAME directory, then
            # os.replace() so an interrupted write can never leave the live
            # script truncated. The confirmed backup is kept on any failure.
            tmp_path = None
            try:
                fd, tmp_path = tempfile.mkstemp(
                    dir=os.path.dirname(path), prefix=".cb_write_", suffix=".tmp"
                )
                # mkstemp makes the file 0600, and os.replace keeps the temp
                # file's mode — so every write left the script readable by its
                # owner only. Carry the existing script's mode across.
                os.fchmod(fd, _stat.S_IMODE(os.stat(path).st_mode))
                with os.fdopen(fd, "w", encoding="utf-8") as fh:
                    fh.write(content)
                os.replace(tmp_path, path)
            except Exception as e:      # noqa: BLE001 - the temp file must always go
                if tmp_path and os.path.exists(tmp_path):
                    try:
                        os.unlink(tmp_path)
                    except OSError:
                        pass
                msg = (f"Write failed for '{name}': {e}. The original is intact; "
                       f"a backup was saved at {backup}.")
                self.log_tool_outcome("write_script", False, msg)
                return {"success": False, "error": msg}

            lines = content.count("\n") + 1
            result = {
                "success": True,
                "name":    os.path.basename(path),
                "path":    path,
                "lines":   lines,
                "backup":  backup,
                "message": f"Script '{name}' updated ({lines} lines). Backup: {backup}",
                **_python_problem(content, path), **_also_in(name, path),
            }
            self.log_tool_outcome("write_script", True, result["message"])
            return result
        except Exception as exc:
            return self.handle_exception(exc, "write_script")

    # ────────────────────────────────────────────────────────────────────────
    # create_script
    # ────────────────────────────────────────────────────────────────────────

    def create_script(self, name: str, content: str) -> Dict[str, Any]:
        """
        Create a new Python script, in the folder _resolve gives, and say which.
        Fails if a script with that name already exists.
        """
        self.log_incoming_request("create_script", {"name": name})
        problem = _content_problem(content)
        if problem:
            return _refused(f"Script '{name}' not created: {problem}.")
        try:
            path = _resolve(name)
            exists = (f"Script '{name}' already exists. To update it, call write_script "
                      f"without create (a backup is kept).")
            if os.path.isfile(path):
                return _refused(exists)

            os.makedirs(os.path.dirname(path), exist_ok=True)
            # "x" fails if the file appeared since the check above, rather than
            # overwriting a script someone else has just written.
            try:
                fh = open(path, "x", encoding="utf-8")
            except FileExistsError:
                return _refused(exists)
            try:
                with fh:
                    os.fchmod(fh.fileno(), NEW_SCRIPT_MODE)
                    fh.write(content)
            except BaseException:
                # The file was made by this call: a failed write must not leave
                # an empty or half-written script a schedule could run.
                try:
                    os.unlink(path)
                except OSError:
                    pass
                raise

            lines = content.count("\n") + 1
            result = {
                "success": True,
                "name":    os.path.basename(path),
                "path":    path,
                "lines":   lines,
                "message": (f"Script '{os.path.basename(path)}' created in "
                            f"{os.path.basename(os.path.dirname(path))} ({lines} lines)"),
                **_python_problem(content, path),
            }
            self.log_tool_outcome("create_script", True, result["message"])
            return result
        except Exception as exc:
            return self.handle_exception(exc, "create_script")

    # ────────────────────────────────────────────────────────────────────────
    # delete_script
    # ────────────────────────────────────────────────────────────────────────

    def delete_script(self, name: str) -> Dict[str, Any]:
        """
        Safely archive a script by moving it to _backups/_archived/.
        Does not permanently delete — can be manually recovered.
        """
        self.log_incoming_request("delete_script", {"name": name})
        try:
            path = _resolve(name)
            if not os.path.isfile(path):
                return {"success": False,
                        "error": f"Script '{name}' not found"}

            archive_dir = os.path.join(_backup_dir(), "_archived")
            os.makedirs(archive_dir, exist_ok=True)
            dest = os.path.join(archive_dir, os.path.basename(path))
            # Never overwrite an earlier archived copy: shutil.move replaces
            # an existing file without a word. Microseconds, then a counter.
            if os.path.exists(dest):
                ts   = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
                stem = os.path.basename(path)[:-3]
                dest = os.path.join(archive_dir, f"{stem}.{ts}.py")
                n = 1
                while os.path.exists(dest):
                    dest = os.path.join(archive_dir, f"{stem}.{ts}_{n}.py")
                    n += 1

            also = _also_in(name, path)
            shutil.move(path, dest)
            result = {
                "success":  True,
                "name":     os.path.basename(path),
                "archived": dest,
                "message":  f"Script '{name}' archived to {dest}", **also,
            }
            self.log_tool_outcome("delete_script", True, result["message"])
            return result
        except Exception as exc:
            return self.handle_exception(exc, "delete_script")

    # ────────────────────────────────────────────────────────────────────────
    # list_script_backups
    # ────────────────────────────────────────────────────────────────────────

    # ────────────────────────────────────────────────────────────────────────
    # run_script
    # ────────────────────────────────────────────────────────────────────────

    def run_script(self, name: Optional[str] = None, wait_seconds: Any = None,
                   job_id: Optional[str] = None) -> Dict[str, Any]:
        """
        Execute a Python script in the Indigo Python context, as a job.

        The script is looked up in Python Scripts (then Scripts) and executed
        via exec() with the `indigo` module pre-injected into globals — bare
        references like `indigo.devices.iter(...)` work without an explicit
        `import indigo`, matching Indigo's own GUI action runner. stdout and
        stderr are captured. The call waits up to wait_seconds; a script still
        running after that returns a job_id to collect it with (see
        common/exec_lock.py).
        """
        self.log_incoming_request("run_script", {"name": name, "job_id": job_id})
        try:
            if job_id:
                if name:
                    return {"success": False,
                            "error": "give either name (a new run) or job_id (collect one), not both"}
                return exec_lock.collect("run_script", job_id, wait_seconds)
            if not name:
                return {"success": False, "error": "name is required"}
            path = _resolve(name)
            if not os.path.isfile(path):
                return {"success": False,
                        "error": f"Script '{name}' not found at {path}"}

            # The bytes, so that Python itself reads the byte order mark and
            # the coding line, and refuses a wrong one aloud.
            with open(path, "rb") as fh:
                source = fh.read()

            def _body(ns: Dict[str, Any]) -> None:
                exec(compile(source, path, "exec", dont_inherit=True), ns)  # noqa: S102

            also = _also_in(name, path)

            def _work() -> Dict[str, Any]:
                # The script runs inside Claude Bridge's own plugin host, not
                # in a process of its own as Indigo runs a script file.
                # run_host puts back what it changes there.
                outcome = run_host.run("__main__", _body, __file__=path, indigo=indigo)
                result = {"success": False,
                          "name": os.path.basename(path), "path": path, **also}
                outcome.add_to(result, 4000, 2000)
                if result["success"] and outcome.printed_nothing:
                    result["note"] = run_host.NOTHING_PRINTED
                # A failure here is the SCRIPT's, reported to the caller in the
                # reply — not a fault in Claude Bridge — so it logs at DEBUG and
                # never reaches the event log as a red error.
                self.log_tool_outcome(
                    "run_script", result["success"],
                    f"Ran '{name}'" + (f" — ERROR: {result['error']}" if "error" in result
                                       else ""),
                    level=logging.DEBUG)
                return result

            job, busy = exec_lock.start("run_script", f"'{os.path.basename(path)}'", _work)
            if busy:
                self.log_tool_outcome("run_script", False,
                                      f"refused — job {busy['running_job_id']} holds the capture",
                                      level=logging.DEBUG)
                return busy
            return exec_lock.wait(job, wait_seconds)
        except Exception as exc:
            return self.handle_exception(exc, "run_script")

    # ────────────────────────────────────────────────────────────────────────
    # log_message
    # ────────────────────────────────────────────────────────────────────────

    def log_message(self, message: str, level: str = "INFO") -> Dict[str, Any]:
        """
        Write a message to the Indigo on-screen event log.

        Level can be: INFO (default), WARNING, ERROR, DEBUG.
        The message appears immediately in the Indigo Log Viewer, as one entry:
        lines after the first are indented (common/text_safety.one_entry).
        """
        self.log_incoming_request("log_message", {"message": message, "level": level})
        if not isinstance(message, str):
            return {"success": False,
                    "error": (f"message must be text (a string), got {type(message).__name__}. "
                              f"Nothing was logged.")}
        # An unknown level used to be logged at Info and echoed back as if
        # honoured, and a number raised (finding 87). Refuse both by name.
        if level is None:
            level = "INFO"
        name = level.strip().upper() if isinstance(level, str) else None
        if name is not None:
            name = _LOG_MESSAGE_ALIASES.get(name, name)
        if name not in _LOG_MESSAGE_LEVELS:
            return {"success": False,
                    "error": (f"level must be one of {', '.join(_LOG_MESSAGE_LEVELS)} (or "
                              f"WARN), got {level!r}. Nothing was logged.")}
        try:
            level_upper = name
            # indigo.server.log(level=...) wants a Python logging INT. A STRING is
            # silently ignored and the line logs as plain Info — so passing
            # level_upper straight through meant every WARNING/DEBUG request was
            # echoed back as honoured while the log line was actually Info.
            level_int = resolve_level(level_upper)
            if level_int >= logging.ERROR:
                server_log(message, level=level_int, isError=True)
            else:
                server_log(message, level=level_int)
            result = {"success": True, "message": message, "level": level_upper}
            self.log_tool_outcome("log_message", True, f"Logged [{level_upper}] {message[:60]}")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "log_message")

    # ────────────────────────────────────────────────────────────────────────
    # list_script_backups
    # ────────────────────────────────────────────────────────────────────────

    def list_script_backups(self, name: str) -> Dict[str, Any]:
        """List auto-backups available for a given script name."""
        self.log_incoming_request("list_script_backups", {"name": name})
        try:
            folder, base = _checked_name(name)
            if is_protected_script(base):
                raise ProtectedScriptError(name)
            wanted = None
            if folder:                          # refuses any but a script folder
                wanted = os.path.basename(_folder_for(folder, name))
            backup_dir = _backup_dir()
            ts_re      = _backup_name_re(_script_stem(base))
            folders    = {tag: folder for folder, tag in _FOLDER_TAGS.items()}

            backups = []
            if os.path.isdir(backup_dir):
                found = [(m, e) for e in os.scandir(backup_dir) if (m := ts_re.match(e.name))]
                for match, entry in sorted(found, key=lambda pair: pair[0].group(1)):
                    # None for a backup made before the name said so.
                    origin = folders.get((match.group(2) or "").lower())
                    if wanted and origin and origin != wanted:
                        continue
                    taken = _backup_time(match.group(1))
                    backups.append({
                        "filename":    entry.name,
                        "path":        entry.path,
                        "from_folder": origin,
                        "size_kb":     round(entry.stat().st_size / 1024, 1),
                        "created":     taken and taken.strftime("%Y-%m-%d %H:%M"),
                    })

            result = {
                "success": True,
                "script":  name,
                "count":   len(backups),
                "backups": list(reversed(backups)),   # newest first
            }
            self.log_tool_outcome("list_script_backups", True,
                                  f"{len(backups)} backups for '{name}'")
            return result
        except Exception as exc:
            return self.handle_exception(exc, "list_script_backups")
