#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    secret_redactor.py
# Description: Replace known credential VALUES in a tool's failure output, so a
#              failed execute_indigo_python / run_script can keep its traceback,
#              stdout and stderr instead of losing all of it.
# Author:      CliveS & Claude Opus 5.5
# Date:        23-09-2026
# Version:     1.0

"""
Redact by value, not by field.

Until v2.27.2 a failed ``execute_indigo_python`` or ``run_script`` lost its
whole payload: traceback, stdout and stderr were all replaced by "see the
Claude Bridge event log for details", because any of them COULD carry a
credential. That was safe and it made every failure cost a second call to go
and read the log — 85 failures in ten weeks, each one a round trip.

This module keeps the output and removes the secrets from it. It knows the
secret values from three places:

  1. IndigoSecrets.py — only the settings whose NAME says credential: the
     shared rule (common/device_props.py), and the few words that belong only
     to this file (see is_credential_name). Addresses, usernames and emails
     are not secrets and redacting them would only blind the traceback. The
     file is PARSED with ``ast``, never executed, and re-read whenever it
     changes on disk, so a rotated key is covered without restarting the
     plugin. A credential setting that is worked out when the file runs gives
     up the text in it that can be the value itself (see _constants), and is
     named once in the event log, because its real value is not known here.
  2. Indigo's own Preferences/secrets.json — the IWS API keys, all of them.
  3. Any extra values the caller supplies (the plugin's credential prefs).

Values shorter than MIN_SECRET_LENGTH are skipped: replacing a four-character
string everywhere would mangle ordinary output and hide nothing worth hiding.
A value is found as it is, and as a web address, JSON text or Python's repr
would spell it.

``load()`` raises when a source exists but cannot be read, so the caller can
fall back to the old whole-payload scrub rather than ship an unredacted error.
"""

import ast
import json
import os
import re
import threading
from functools import lru_cache
from typing import Any, Callable, Dict, Iterable, Optional, Set, Tuple
from urllib.parse import quote, quote_plus, unquote, urlsplit

from ..common.device_props import (_HARDWARE_PIN, _KEYBOARD, _name_words, as_mapping, as_sequence,
                                   is_secret_action_name, is_secret_name, is_token_count)

MIN_SECRET_LENGTH = 6

# The wide rule, for IndigoSecrets.py and the change log, where a name that is
# missed gives a secret away for good. These words would be wrong for a device's
# props ("authMode", "signMode").
_WIDE = re.compile(r"passw|authentication|private"
                   r"|(?:^|[^A-Z])(?:SIGN|SIGNING|AUTH)(?:$|[^A-Z])", re.I)
# A setting can run its words together in either case (HUBPASS2, openaikey),
# or say how the credential is written (KEYSTR).
_RUN_ON = re.compile(r"([a-z]+)(pass|key|pin|pwd|pw|psk|otp|auth|sign)s?"
                     r"|[a-z]*(?:pass|key|pin|pwd|psk|auth)(?:str|string|val|value|text|hex|b64)")
_ORDINARY = frozenset({
    "bypass", "compass", "encompass", "trespass", "surpass", "overpass", "underpass", "lowpass",
    "highpass", "bandpass", "monkey", "donkey", "turkey", "whiskey", "hockey", "jockey", "lackey",
    "mickey", "spin", "hairpin", "pushpin", "kingpin", "design", "redesign", "assign", "reassign",
    "resign", "consign", "cosign", "ensign"})


def _is_run_on(word: str) -> bool:
    match = _RUN_ON.fullmatch(word)
    if not match or not match.group(1):
        return bool(match)
    first, last = match.groups()
    ordinary = _HARDWARE_PIN if last == "pin" else _KEYBOARD if last == "key" else ()
    return first not in ordinary and first + last not in _ORDINARY


@lru_cache(maxsize=4096)
def is_credential_name(name: str) -> bool:
    """True if a setting's name in IndigoSecrets.py, or an argument's in the
    change log, marks its value as a credential: the shared rule, a door or
    alarm code included, and the words and spellings of the wide one."""
    text = str(name or "")
    return is_secret_action_name(text) or bool(_WIDE.search(text)) \
        or any(_is_run_on(word) for word in _name_words(text))


def _leaf_strings(value: Any) -> Iterable[str]:
    """Every string (or int rendered as text) inside a literal value."""
    if isinstance(value, bool):
        return
    if isinstance(value, (str, int)):
        yield str(value)
    elif isinstance(value, dict):
        for v in value.values():
            yield from _leaf_strings(v)
    elif isinstance(value, (list, tuple, set)):
        for v in value:
            yield from _leaf_strings(v)


def _credential_leaves(value: Any, secret: bool, label: str) -> Iterable[Tuple[str, str]]:
    """(text, label) for every leaf that is a credential: all of them under a
    credential name, and otherwise those whose own key, or a parent key, is
    one (CAMERA_LOGINS = {"<ip>": {"user": ..., "password": ...}}). The label
    is the setting's own name, so a marker never repeats a key inside it.
    The password of a login inside a web address counts under any name."""
    if secret:
        for text in _leaf_strings(value):
            yield text, label
    elif isinstance(value, dict):
        for key, item in value.items():
            name = str(key)
            yield from _credential_leaves(item, is_credential_name(name), label)
    elif isinstance(value, (list, tuple, set)):
        for item in value:
            yield from _credential_leaves(item, False, label)
    elif isinstance(value, str) and "://" in value and "@" in value:
        try:
            password = urlsplit(value).password
        except ValueError:                      # not an address after all
            password = None
        if password:
            yield unquote(password), label


def _statements(body: list) -> Iterable[ast.stmt]:
    """Top-level statements, and those inside if, try and with blocks, which
    run when the file is loaded. Function and class bodies do not."""
    for node in body:
        yield node
        if isinstance(node, (ast.If, ast.Try, ast.With)) or (
                hasattr(ast, "TryStar") and isinstance(node, getattr(ast, "TryStar"))):
            for attr in ("body", "orelse", "finalbody"):
                yield from _statements(getattr(node, attr, None) or [])
            for handler in getattr(node, "handlers", None) or []:
                yield from _statements(handler.body)


def _pairs(target: ast.AST, value: Any) -> Iterable[Tuple[str, Any]]:
    """(name, value) for a plain name, or for each name of a tuple target
    unpacked from a literal of the same length."""
    if isinstance(target, ast.Name):
        yield target.id, value
    elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (tuple, list)) \
            and len(target.elts) == len(value):
        for elt, item in zip(target.elts, value):
            yield from _pairs(elt, item)


def _node_pairs(target: ast.AST, node: ast.AST) -> Iterable[Tuple[str, ast.AST]]:
    """As _pairs, for a value that is not a literal."""
    if isinstance(target, ast.Name):
        yield target.id, node
    elif isinstance(target, (ast.Tuple, ast.List)):
        items = node.elts if isinstance(node, (ast.Tuple, ast.List)) \
            and len(node.elts) == len(target.elts) else [node] * len(target.elts)
        for elt, item in zip(target.elts, items):
            yield from _node_pairs(elt, item)


# Calls that give back their text changed: on the text itself, and with the text
# as their first argument.
_TEXT_METHODS = frozenset({"encode", "decode", "strip", "lstrip", "rstrip", "lower", "upper",
                           "replace", "removeprefix", "removesuffix", "split", "format"})
_TEXT_CALLS = frozenset({"str", "bytes", "bytearray", "b64decode", "b64encode",
                         "urlsafe_b64decode", "standard_b64decode", "unhexlify", "fromhex",
                         "quote", "quote_plus", "unquote", "unquote_plus"})
# Calls whose second argument is used when there is nothing to find.
_WITH_DEFAULT = frozenset({"get", "getenv", "pop"})
_PLACE = re.compile(r"/|~/|\.\.?/|[a-z][a-z0-9+.\-]*://|(?:bearer|basic)\s*$", re.I)


def _constants(node: Optional[ast.AST]) -> Iterable[str]:
    """The text constants of an expression that can be the credential itself,
    or a piece of it: joined, chosen between, a fallback, or only changed in
    how it is written. The arguments of any other call say where to look or
    how (a keychain's service, a line's name). They are ordinary words, and
    taking them would blank those words everywhere."""
    parts: Iterable[Optional[ast.AST]] = ()
    if isinstance(node, ast.Constant):
        if isinstance(node.value, str) and not _PLACE.match(node.value):
            yield node.value.strip()
    elif isinstance(node, ast.BinOp):
        parts = (node.left, node.right)
    elif isinstance(node, (ast.BoolOp, ast.JoinedStr, ast.Dict)):
        parts = node.values
    elif isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        parts = node.elts
    elif isinstance(node, ast.IfExp):
        parts = (node.body, node.orelse)
    elif isinstance(node, ast.Subscript):
        parts = (node.value,)
    elif isinstance(node, ast.Call):
        called = getattr(node.func, "attr", None) or getattr(node.func, "id", None)
        if called in _TEXT_CALLS:
            parts = node.args[:1]
        elif called in _TEXT_METHODS and isinstance(node.func, ast.Attribute):
            parts = (node.func.value,)
        elif called in _WITH_DEFAULT:
            parts = [*node.args[1:], *(k.value for k in node.keywords if k.arg == "default")]
        elif called == "dict":
            parts = [k.value for k in node.keywords]
    for part in parts:
        yield from _constants(part)


def _joined(node: ast.AST, literals: Dict[str, Any]) -> Any:
    """The value of a literal, an earlier name, or text put together from
    those with + or an f-string. Raises ValueError for anything else."""
    if isinstance(node, ast.Name) and node.id in literals:
        return literals[node.id]
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        left, right = _joined(node.left, literals), _joined(node.right, literals)
        if isinstance(left, str) and isinstance(right, str):
            return left + right
    if isinstance(node, ast.JoinedStr):
        parts = []
        for part in node.values:
            if isinstance(part, ast.FormattedValue):
                if part.conversion != -1 or part.format_spec is not None:
                    raise ValueError("formatted")
                part = part.value
            parts.append(str(_joined(part, literals)))
        return "".join(parts)
    return ast.literal_eval(node)


def _worked_out(node: ast.AST, name: str, secret: bool, literals: Dict[str, Any],
                found: Dict[str, str], unread: Set[str]) -> None:
    """Collect what can be known of a value that is not a plain literal:
    `found` gets the text constants under a credential name, and `unread` the
    name of a credential setting whose real value is only known when the file
    runs."""
    if isinstance(node, ast.Dict):
        for key, item in zip(node.keys, node.values):
            inner = key.value if isinstance(key, ast.Constant) else ""
            _worked_out(item, name, secret or is_credential_name(str(inner)), literals,
                        found, unread)
        return
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for item in node.elts:
            _worked_out(item, name, secret, literals, found, unread)
        return
    if isinstance(node, ast.Call) and not secret:
        for keyword in node.keywords:
            # key= says which entry to look up, or how to sort.
            _worked_out(keyword.value, name,
                        keyword.arg != "key" and is_credential_name(keyword.arg or ""), literals,
                        found, unread)
        return
    try:
        leaves = _credential_leaves(_joined(node, literals), secret, name)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        if not secret:
            return
        unread.add(name)
        leaves = ((text, name) for text in _constants(node))
    for text, label in leaves:
        if len(text) >= MIN_SECRET_LENGTH:
            found[text] = label


def credential_values_from_source(source: str, unread: Optional[Set[str]] = None) -> Dict[str, str]:
    """Map secret value -> setting name for the credential settings in a
    Python source file, at the top level or inside if, try and with blocks,
    tuple unpacking included; a name assigned from an earlier name
    (``UNIFI_PASSWORD = SMLIGHT_PASSWORD``) is followed. A value nested under
    a credential key counts even when the setting's own name does not
    (CAMERA_LOGINS). `unread` collects the names of credential settings whose
    value is worked out when the file runs, so cannot be known here."""
    tree = ast.parse(source)
    unread = set() if unread is None else unread
    literals: Dict[str, Any] = {}
    found: Dict[str, str] = {}
    for node in _statements(tree.body):
        if isinstance(node, ast.Assign):
            targets, value_node = node.targets, node.value
        elif isinstance(node, ast.AnnAssign) and node.value is not None:
            targets, value_node = [node.target], node.value
        else:
            continue
        try:
            value = _joined(value_node, literals)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            for target in targets:
                for name, item in _node_pairs(target, value_node):
                    literals.pop(name, None)
                    _worked_out(item, name, is_credential_name(name), literals, found, unread)
            continue
        for target in targets:
            for name, item in _pairs(target, value):
                literals[name] = item
                for text, label in _credential_leaves(item, is_credential_name(name), name):
                    if len(text) >= MIN_SECRET_LENGTH:
                        found[text] = label
    return found


def _iws_values(text: str) -> Dict[str, str]:
    data = json.loads(text)
    found: Dict[str, str] = {}
    for text_value in _leaf_strings(data):
        # Indigo's documented marker for "no API keys" is a setting, not a key.
        if len(text_value) >= MIN_SECRET_LENGTH and text_value != "do-not-use-api-keys":
            found[text_value] = "IWS_API_KEY"
    return found


@lru_cache(maxsize=2048)
def _spellings(secret: str) -> Tuple[str, ...]:
    """The ways one value is written in output: as it is, in a web address
    (%2B, or "+" for a space), in JSON text, and in Python's repr."""
    in_address = [quote(secret, safe=""), quote(secret), quote_plus(secret)]
    in_json = json.dumps(secret)[1:-1]
    forms = [secret, *in_address,
             *(re.sub(r"%[0-9A-F]{2}", lambda m: m.group(0).lower(), f) for f in in_address),
             in_json, json.dumps(in_json)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1],
             repr(secret)[1:-1]]
    return tuple(dict.fromkeys(forms))


@lru_cache(maxsize=8)
def _spelt(known: Tuple[Tuple[str, str], ...]) -> Tuple[Tuple[str, str], ...]:
    """(what to look for, what to put there) for every spelling of every known
    value, longest first, so a secret that contains another is removed whole."""
    forms = {form: label for secret, label in known for form in _spellings(secret)}
    forms.update(known)
    return tuple((form, f"[redacted {forms[form]}]")
                 for form in sorted(forms, key=len, reverse=True))


def _blank(text: str, spelt: Tuple[Tuple[str, str], ...]) -> str:
    for form, marker in spelt:
        if form in text:
            text = text.replace(form, marker)
    return text


class SecretRedactor:
    """Knows the secret values and replaces them in text or JSON payloads."""

    def __init__(
        self,
        secrets_py_path: Optional[str] = None,
        iws_secrets_path: Optional[str] = None,
        extra_values: Optional[Callable[[], Dict[str, str]]] = None,
        logger=None,
    ):
        """
        Args:
            secrets_py_path:  IndigoSecrets.py. Absent file = no values from it.
            iws_secrets_path: Indigo's Preferences/secrets.json. Absent = none.
            extra_values:     Callable returning {setting name: value}; only
                              credential-named settings are used.
            logger:           Told once, by name only, of credential settings
                              whose value could not be read.
        """
        self._secrets_py_path  = secrets_py_path
        self._iws_secrets_path = iws_secrets_path
        self._extra_values     = extra_values
        self._logger           = logger
        self._told: Set[str]   = set()
        self._lock             = threading.Lock()
        self._cache: Dict[str, Tuple[Tuple[float, int], Dict[str, str]]] = {}

    def _read_file(self, key: str, path: Optional[str],
                   parse: Callable[[str], Dict[str, str]]) -> Dict[str, str]:
        if not path or not os.path.exists(path):
            return {}
        st = os.stat(path)
        stamp = (st.st_mtime, st.st_size)
        cached = self._cache.get(key)
        if cached and cached[0] == stamp:
            return cached[1]
        with open(path, encoding="utf-8") as fh:
            values = parse(fh.read())
        self._cache[key] = (stamp, values)
        return values

    def _secrets_file(self, source: str) -> Dict[str, str]:
        unread: Set[str] = set()
        values = credential_values_from_source(source, unread)
        new = sorted(unread - self._told)
        if new and self._logger is not None:
            self._told.update(new)
            self._logger.warning(
                f"IndigoSecrets.py works out {', '.join(new)} when it runs, so Claude Bridge "
                f"cannot tell what to blank for {'it' if len(new) == 1 else 'them'} in replies "
                f"and logs. A plain quoted value there would be hidden.")
        return values

    def load(self) -> Dict[str, str]:
        """Return {secret value: label}. Raises if a source that exists
        cannot be read — the caller must then fail closed."""
        with self._lock:
            values: Dict[str, str] = {}
            values.update(self._read_file(
                "secrets_py", self._secrets_py_path, self._secrets_file))
            values.update(self._read_file(
                "iws", self._iws_secrets_path, _iws_values))
            if self._extra_values is not None:
                for name, value in (self._extra_values() or {}).items():
                    if not is_secret_name(name) or is_token_count(name, value):
                        continue
                    for text in _leaf_strings(value):
                        if len(text) >= MIN_SECRET_LENGTH:
                            values[text] = name
            return values

    @staticmethod
    def blanker(values: Dict[str, str]) -> Callable[[str], str]:
        """A function that replaces every known value in a text, for a caller
        with many texts."""
        spelt = _spelt(tuple(values.items()))
        return lambda text: _blank(text, spelt)

    @staticmethod
    def redact_text(text: str, values: Dict[str, str]) -> str:
        """Replace every known value, however it is spelt (see _spellings)."""
        if not text or not values:
            return text
        return _blank(text, _spelt(tuple(values.items())))

    @classmethod
    def redact_obj(cls, obj: Any, values: Dict[str, str]) -> Any:
        """Redact every string inside a JSON-shaped object, keys included, and
        a number that is itself a known value (a PIN held as one)."""
        spelt = _spelt(tuple(values.items()))    # once for the whole reply

        def redact(item: Any) -> Any:
            if isinstance(item, str):
                return _blank(item, spelt)
            if isinstance(item, int) and not isinstance(item, bool):
                return f"[redacted {values[str(item)]}]" if str(item) in values else item
            # By behaviour, not type: indigo.Dict and indigo.List are not dict
            # or list subclasses, and a reply can still hold one.
            mapping = as_mapping(item)
            if mapping is not None:
                return {_blank(str(k), spelt): redact(v) for k, v in mapping.items()}
            sequence = as_sequence(item)
            if sequence is not None:
                return [redact(v) for v in sequence]
            return item

        return redact(obj)
