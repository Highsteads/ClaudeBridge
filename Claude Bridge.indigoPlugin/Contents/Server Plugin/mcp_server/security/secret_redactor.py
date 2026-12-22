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
A value is found as it is, as a web address, JSON text or Python's repr would
spell it, as base64 of the value alone, and as a number.

``load()`` raises when a source exists but cannot be read, so the caller can
fall back to the old whole-payload scrub rather than ship an unredacted error.
"""

import ast
import base64
import json
import os
import re
import threading
from collections import ChainMap
from functools import lru_cache
from typing import Any, Callable, Dict, Iterable, MutableMapping, Optional, Set, Tuple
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


def _bytes_text(value: bytes) -> str:
    """Bytes as the text they hold, "" when they hold none."""
    try:
        return value.decode("utf-8")
    except UnicodeDecodeError:
        return ""


def _leaf_strings(value: Any) -> Iterable[str]:
    """Every string (or bytes or int rendered as text) inside a literal value."""
    if isinstance(value, bool):
        return
    if isinstance(value, bytes):
        value = _bytes_text(value)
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


def _statements(body: list, names: MutableMapping) -> Iterable[Tuple[ast.stmt, MutableMapping]]:
    """Top-level statements, and those inside if, try and with blocks and
    classes, which run when the file is loaded, each with the names it can use.
    Function bodies do not run. A name set in a class is not the file's."""
    for node in body:
        yield node, names
        inside = ChainMap({}, names) if isinstance(node, ast.ClassDef) else names
        if isinstance(node, (ast.If, ast.Try, ast.With, ast.ClassDef)) or (
                hasattr(ast, "TryStar") and isinstance(node, getattr(ast, "TryStar"))):
            for attr in ("body", "orelse", "finalbody"):
                yield from _statements(getattr(node, attr, None) or [], inside)
            for handler in getattr(node, "handlers", None) or []:
                yield from _statements(handler.body, inside)


def _named(target: ast.AST) -> Tuple[str, bool]:
    """(label, whether it names a credential) for what a value is given to: a
    name, an attribute, or an entry (HUB["password"], where either name can
    say so)."""
    if isinstance(target, ast.Subscript):
        label, secret = _named(target.value)
        key = target.slice.value if isinstance(target.slice, ast.Constant) else ""
        if isinstance(key, str) and is_credential_name(key):
            return key, True
        return label, secret
    label = getattr(target, "attr", None) or getattr(target, "id", None) or "a setting"
    return label, is_credential_name(label)


def _pairs(target: ast.AST, value: Any) -> Iterable[Tuple[ast.AST, Any]]:
    """(target, value) for one name, attribute or entry, or for each of a
    tuple target unpacked from a literal of the same length."""
    if isinstance(target, (ast.Name, ast.Attribute, ast.Subscript)):
        yield target, value
    elif isinstance(target, (ast.Tuple, ast.List)) and isinstance(value, (tuple, list)) \
            and len(target.elts) == len(value):
        for elt, item in zip(target.elts, value):
            yield from _pairs(elt, item)


def _node_pairs(target: ast.AST, node: ast.AST) -> Iterable[Tuple[ast.AST, ast.AST]]:
    """As _pairs, for a value that is not a literal."""
    if isinstance(target, (ast.Name, ast.Attribute, ast.Subscript)):
        yield target, node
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
_WITH_DEFAULT = frozenset({"get", "getenv", "pop", "setdefault"})
_PLACE = re.compile(r"/|~/|\.\.?/|[a-z][a-z0-9+.\-]*://|(?:bearer|basic)\s*$", re.I)


def _joins_text(node: ast.AST) -> bool:
    """"-".join(...), and not os.path.join(...)."""
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) \
        and node.func.attr == "join" and len(node.args) == 1 and not node.keywords \
        and isinstance(node.func.value, ast.Constant) and isinstance(node.func.value.value, str)


def _constants(node: Optional[ast.AST]) -> Iterable[str]:
    """The text constants of an expression that can be the credential itself,
    or a piece of it: joined, chosen between, a fallback, or only changed in
    how it is written. The arguments of any other call say where to look or
    how (a keychain's service, a line's name). They are ordinary words, and
    taking them would blank those words everywhere."""
    parts: Iterable[Optional[ast.AST]] = ()
    if isinstance(node, ast.Constant):
        text = _bytes_text(node.value) if isinstance(node.value, bytes) else node.value
        if isinstance(text, str) and not _PLACE.match(text):
            yield text.strip()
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
        elif _joins_text(node):
            parts = node.args
    for part in parts:
        yield from _constants(part)


def _joined(node: ast.AST, literals: MutableMapping) -> Any:
    """The value of a literal, an earlier name, or text put together from
    those with +, join() or an f-string. Raises ValueError for anything else."""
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
    if _joins_text(node) and isinstance(node.args[0], (ast.List, ast.Tuple)):
        return node.func.value.value.join(
            [_joined(item, literals) for item in node.args[0].elts])
    return ast.literal_eval(node)


class _Reading:
    """What one reading of the file found: `found` maps each value to its
    setting's name. The other three hold names only: of the settings that gave
    a value, of those worked out when the file runs, so not known in full, and
    of those with a value too short to blank."""

    def __init__(self) -> None:
        self.found: Dict[str, str] = {}
        self.read: Set[str] = set()
        self.unread: Set[str] = set()
        self.short: Set[str] = set()

    def keep(self, leaves: Iterable[Tuple[str, str]]) -> None:
        for text, label in leaves:
            if len(text) >= MIN_SECRET_LENGTH:
                self.found[text] = label
                self.read.add(label)
            elif text:
                self.short.add(label)

    def counts(self) -> Tuple[int, int]:
        """(settings read, settings skipped)."""
        read = self.read - self.unread
        return len(read), len((self.unread | self.short) - read)


def _worked_out(node: ast.AST, name: str, secret: bool, literals: MutableMapping,
                reading: _Reading) -> None:
    """Collect what can be known of a value that is not a plain literal: the
    text constants under a credential name, and the name of a credential
    setting whose real value is only known when the file runs."""
    if isinstance(node, ast.Dict):
        for key, item in zip(node.keys, node.values):
            inner = key.value if isinstance(key, ast.Constant) else ""
            _worked_out(item, name, secret or is_credential_name(str(inner)), literals, reading)
        return
    if isinstance(node, (ast.List, ast.Tuple, ast.Set)):
        for item in node.elts:
            _worked_out(item, name, secret, literals, reading)
        return
    if isinstance(node, ast.Call) and not secret:
        for keyword in node.keywords:
            # key= says which entry to look up, or how to sort.
            _worked_out(keyword.value, name,
                        keyword.arg != "key" and is_credential_name(keyword.arg or ""), literals,
                        reading)
        return
    try:
        leaves = _credential_leaves(_joined(node, literals), secret, name)
    except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
        if not secret:
            return
        reading.unread.add(name)
        # A piece of the value may be short; that says nothing of the whole.
        leaves = ((text, name) for text in _constants(node) if len(text) >= MIN_SECRET_LENGTH)
    reading.keep(leaves)


def _given(node: ast.stmt) -> Tuple[list, Optional[ast.AST]]:
    """(targets, value) of a statement that gives something a value: X = v,
    X: str = v, X += v (as X = X + v), D.setdefault("X", v), and the entries of
    D.update({...}) and D.update(X=v). The value is None for any other statement."""
    if isinstance(node, ast.Assign):
        return node.targets, node.value
    if isinstance(node, ast.AnnAssign):
        return [node.target], node.value
    if isinstance(node, ast.AugAssign):
        return [node.target], ast.BinOp(left=node.target, op=node.op, right=node.value)
    call = node.value if isinstance(node, ast.Expr) else None
    if not isinstance(call, ast.Call) or not isinstance(call.func, ast.Attribute):
        return [], None
    holder = call.func.value
    if call.func.attr == "setdefault" and len(call.args) == 2:
        return [ast.Subscript(value=holder, slice=call.args[0])], call.args[1]
    if call.func.attr == "update":
        given = [a for a in call.args if isinstance(a, ast.Dict)]
        named = [k for k in call.keywords if k.arg]
        entries = ast.Dict(
            keys=[*(k for d in given for k in d.keys), *(ast.Constant(k.arg) for k in named)],
            values=[*(v for d in given for v in d.values), *(k.value for k in named)])
        if entries.keys:
            # An entry of the holder, not the holder: the rest of it stands.
            return [ast.Subscript(value=holder, slice=ast.Constant(None))], entries
    return [], None


def credential_values_from_source(source: str) -> Dict[str, str]:
    """Map secret value -> setting name for the credential settings in a
    Python source file (see read_source)."""
    return read_source(source).found


def read_source(source: str) -> _Reading:
    """Read the credential settings of a Python source file without running
    it, at the top level or inside if, try and with blocks and classes, tuple
    unpacking included; a name assigned from an earlier name
    (``UNIFI_PASSWORD = SMLIGHT_PASSWORD``) is followed. A value nested under
    a credential key counts even when the setting's own name does not
    (CAMERA_LOGINS)."""
    tree = ast.parse(source)
    literals: Dict[str, Any] = {}
    reading = _Reading()
    for node, names in _statements(tree.body, literals):
        targets, value_node = _given(node)
        if value_node is None:
            continue
        try:
            value = _joined(value_node, names)
        except (ValueError, TypeError, SyntaxError, MemoryError, RecursionError):
            for target in targets:
                for part, item in _node_pairs(target, value_node):
                    if isinstance(part, ast.Name):
                        names.pop(part.id, None)
                    label, secret = _named(part)
                    _worked_out(item, label, secret, names, reading)
            continue
        for target in targets:
            for part, item in _pairs(target, value):
                if isinstance(part, ast.Name):
                    names[part.id] = item
                label, secret = _named(part)
                reading.keep(_credential_leaves(item, secret, label))
    return reading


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
    (%2B, or "+" for a space), in JSON text, in Python's repr, and in base64,
    in either alphabet and with its "=" or without."""
    in_address = [quote(secret, safe=""), quote(secret), quote_plus(secret)]
    in_json = json.dumps(secret)[1:-1]
    forms = [secret, *in_address,
             *(re.sub(r"%[0-9A-F]{2}", lambda m: m.group(0).lower(), f) for f in in_address),
             in_json, json.dumps(in_json)[1:-1], json.dumps(secret, ensure_ascii=False)[1:-1],
             repr(secret)[1:-1]]
    for coded in (base64.b64encode(secret.encode()), base64.urlsafe_b64encode(secret.encode())):
        padded = coded.decode("ascii")
        in_address = quote(padded, safe="")
        forms += [padded, padded.rstrip("="), in_address,
                  re.sub(r"%[0-9A-F]{2}", lambda m: m.group(0).lower(), in_address)]
    return tuple(dict.fromkeys(forms))


@lru_cache(maxsize=8)
def _spelt(known: Tuple[Tuple[str, str], ...]) -> Tuple[Tuple[str, str], ...]:
    """(what to look for, what to put there) for every spelling of every known
    value, longest first, so a secret that contains another is removed whole."""
    forms = {form: label for secret, label in known for form in _spellings(secret)}
    forms.update(known)
    return tuple((form, f"[redacted {forms[form]}]")
                 for form in sorted(forms, key=len, reverse=True))


@lru_cache(maxsize=8)
def _numbers(known: Tuple[Tuple[str, str], ...]) -> Dict[int, str]:
    """The known values that are numbers, as numbers: 73519024.0 finds one as
    73519024 does, and so does a PIN that lost its leading nought."""
    return {int(secret): label for secret, label in known
            if re.fullmatch(r"-?0*[1-9][0-9]{5,4000}|-[1-9][0-9]{4}", secret)}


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
            logger:           Told how many credential settings were read and
                              how many skipped, when that changes, and once,
                              by name only, of those worked out when it runs.
        """
        self._secrets_py_path  = secrets_py_path
        self._iws_secrets_path = iws_secrets_path
        self._extra_values     = extra_values
        self._logger           = logger
        self._told: Set[str]   = set()
        self._counted: Optional[Tuple[int, int]] = None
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
        reading = read_source(source)
        counts = reading.counts()
        if counts != self._counted and self._logger is not None:
            self._counted = counts
            self._logger.info(
                f"IndigoSecrets.py: {counts[0]} credential setting{'' if counts[0] == 1 else 's'} "
                f"read, to be blanked in replies and logs, and {counts[1]} skipped (worked out "
                f"when the file runs, or shorter than {MIN_SECRET_LENGTH} characters)")
        new = sorted(reading.unread - self._told)
        if new and self._logger is not None:
            self._told.update(new)
            self._logger.warning(
                f"IndigoSecrets.py works out {', '.join(new)} when it runs, so Claude Bridge "
                f"cannot tell what to blank for {'it' if len(new) == 1 else 'them'} in replies "
                f"and logs. A plain quoted value there would be hidden.")
        return reading.found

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

    @staticmethod
    def redact_number(number: Any, values: Dict[str, str]) -> Any:
        """A number, or its marker when it is itself a known value (a PIN held
        as one)."""
        numbers = _numbers(tuple(values.items()))
        return f"[redacted {numbers[number]}]" if number in numbers else number

    @classmethod
    def redact_obj(cls, obj: Any, values: Dict[str, str]) -> Any:
        """Redact every string inside a JSON-shaped object, keys included, and
        a number that is itself a known value (a PIN held as one)."""
        known = tuple(values.items())            # once for the whole reply
        spelt, numbers = _spelt(known), _numbers(known)

        def redact(item: Any) -> Any:
            if isinstance(item, str):
                return _blank(item, spelt)
            if isinstance(item, (int, float)) and not isinstance(item, bool):
                return f"[redacted {numbers[item]}]" if item in numbers else item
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
