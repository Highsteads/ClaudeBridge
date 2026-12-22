"""
State filtering utilities for Indigo entities.
"""

from collections import Counter
from datetime import datetime, timedelta
from difflib import SequenceMatcher
from typing import Dict, Iterable, List, Any, Optional, Tuple
import functools
import re

try:                                    # Python 3.11 and later
    import re._parser as _re_parser
except ImportError:                     # pragma: no cover - older Pythons
    import sre_parse as _re_parser      # type: ignore[no-redef]

# The `regex` operator runs a pattern a client chose on the plugin's one web
# server thread, and Python's re has no time limit. So a pattern is checked
# before it is used, and only the first REGEX_MAX_VALUE characters of a value
# are searched. The check is sound by construction, not a list of bad shapes
# (audits C to F each beat a list with a shape it did not name):
#
# 1. Python's own parser reads the pattern, and only node types the cost
#    model below understands are allowed: one-character items (a literal, a
#    negated literal, a class, the dot), position anchors and \b \B, groups
#    (capturing, non-capturing and flag groups), alternation, and greedy or
#    lazy repeats. Every other node is refused, whatever it is: back-
#    references, conditionals, lookahead and lookbehind, atomic groups,
#    possessive repeats, and anything a later Python adds (_ALLOWED).
# 2. A repeat whose body can match nothing is refused, as is a count over
#    REGEX_MAX_COUNT. So every round of a repeat takes at least one character,
#    and no repeat can run more than REGEX_MAX_VALUE rounds.
# 3. Every node gets two upper bounds for one start position: `ways`, how many
#    different paths can leave it (each one runs everything after it), and
#    `work`, how many engine steps it can take itself. In a sequence each
#    item is entered once for every way through the items before it, so work
#    is the sum of (ways before) x (work of the item), and ways multiply. An
#    alternation adds its branches. Work is counted in character tests, and
#    one test costs what _char_cost says (a class listing characters above
#    U+FFFF tests them one by one, and may list at most
#    REGEX_MAX_SLOW_MEMBERS). A repeat of one character tests every
#    character it must take before it can leave (its lower count, so
#    [a-z]{66} costs 67 tests) and leaves in (rounds it may take) ways; the
#    characters past that are paid for by the ways. Any other repeat walks a tree of
#    rounds: with c ways through its body it enters the body 1 + c + ... +
#    c^(n-1) times and leaves in c^lo + ... + c^n ways, n being its top count
#    (REGEX_MAX_VALUE when open-ended). Nothing comes after the pattern's last
#    item, so its ways are never multiplied: that is the "trailing" discount,
#    and it falls out of the sums rather than being granted.
# 4. One discount is granted: a repeat of one character kind followed by one
#    character it can never match ([a-z]+ , colou?r, \d+\.) can leave in only
#    one way, because the next character must be the first one the repeat
#    does not take. It is given only when the two are PROVED apart under the
#    flags in force (_disjoint): never under (?i), never inside a group that
#    sets or clears a flag, never for a class too wide to test.
# A pattern whose work passes REGEX_MAX_WORK is refused. The limit is set by
# measurement: tests/test_regex_bound.py generates patterns over the whole
# allowed grammar and hill-climbs towards slower ones, and none may take
# 50 ms on an adversarial 200-character value.
REGEX_MAX_PATTERN = 100
REGEX_MAX_VALUE = 200
REGEX_MAX_COUNT = 1000
REGEX_MAX_WORK = 10000
REGEX_MAX_SLOW_MEMBERS = 8               # class members above U+FFFF (_char_cost)
_CAP = 10 ** 15                         # every bound is capped here; far above the limit
_CACHE_ENTRIES = 256                    # each key at most REGEX_MAX_PATTERN characters
_UNCHECKABLE = ("the regex pattern could not be checked, so it is refused; write it "
                "with plain characters, classes, groups, alternatives and repeats")

try:                                    # Python 3.11 and later
    import re._compiler as _re_compiler
except ImportError:                     # pragma: no cover - older Pythons
    import sre_compile as _re_compiler  # type: ignore[no-redef]

# The node types the cost model handles. Anything else is refused by default.
_ONE_CHAR = ("LITERAL", "NOT_LITERAL", "IN", "ANY")
_ANCHORS = ("AT_BEGINNING", "AT_BEGINNING_STRING", "AT_END", "AT_END_STRING",
            "AT_BOUNDARY", "AT_NON_BOUNDARY")
_ALLOWED = frozenset(_ONE_CHAR + ("AT", "SUBPATTERN", "BRANCH", "MAX_REPEAT", "MIN_REPEAT"))

# What each refused node type is called in the reply.
_REFUSED_NAMES = {
    "GROUPREF": "a back-reference, such as \\1 or (?P=name)",
    "GROUPREF_EXISTS": "a conditional, such as (?(1)a|b)",
    "ASSERT": "a lookahead or lookbehind, such as (?=x) or (?<=x)",
    "ASSERT_NOT": "a negative lookahead or lookbehind, such as (?!x) or (?<!x)",
    "ATOMIC_GROUP": "an atomic group, such as (?>x)",
    "POSSESSIVE_REPEAT": "a possessive repeat, such as a++ or a*+",
}
_TOO_SLOW_NESTED = ("a repeat inside a repeat, such as (a+)+, or an alternation inside "
                    "one, such as (a|ab)*, can take minutes to run")
_TOO_SLOW_GROUPED = ("the regex pattern has a repeat whose length can vary (*, +, ? or {m,n}) "
                     "inside a group that is optional or repeated, such as (\\.\\d+)? or "
                     "(,\\d+)* (a repeat inside a repeat, like (a+)+), which can take seconds "
                     "or minutes to run; write it as one class instead, such as ^-?[\\d.]+$ "
                     "for a number, ^[\\d,]+$ for a list or ^[A-Za-z ]+$ for words, or compare "
                     "numbers with the gt, gte, lt, lte or eq operators instead of regex")
_TOO_SLOW_ROW = ("the regex pattern has too many repeats whose length can vary (*, +, ? "
                 "or {m,n}) one after another, which can take seconds to run; use fewer, "
                 "or anchor them with a fixed character after each, as in [a-z]+ ")
_TOO_SLOW_BRANCHES = ("the regex pattern has too many alternatives one after another, such as "
                      "(a|b|c)(a|b|c), and each | multiplies the ways the text can be taken, "
                      "which can take seconds to run; use fewer, or write a choice of single "
                      "characters as a class, such as [abc]")
_SLOW_ALTERNATIVES = (f"a choice of single characters, such as (a|b|c), may list at most "
                      f"{REGEX_MAX_SLOW_MEMBERS} characters beyond U+FFFF (emoji and the like), "
                      "because each one is tested in turn for every character searched")

_SLOW_EITHER = (f"a class, or a choice of single characters such as (a|b|c), may list at most "
                f"{REGEX_MAX_SLOW_MEMBERS} characters or ranges beyond U+FFFF (emoji and the "
                "like), because each one is tested in turn for every character searched")


class _Refused(Exception):
    """Raised inside the walk with the reason a pattern is refused."""


class _TooManySlowMembers(_Refused):
    """A class with too many members above U+FFFF. Python's parser also folds
    single-character alternatives, (a|b|c), into a class, so the reply is
    worded for what the pattern shows (_regex_problem)."""


def _single_char_matcher(item, state):
    """A compiled pattern for one parsed item that matches one character
    (a literal, a class, a category), or None for anything else."""
    if str(item[0]) not in _ONE_CHAR:
        return None
    return _re_compiler.compile(_re_parser.SubPattern(state, [item]))


# Pairs of \d \s \w and their opposites that share no character, with or
# without the ASCII flag (tests/test_regex_bound.py sweeps every code point
# to prove it). Any pair not listed is taken to overlap.
_DISJOINT_CATEGORIES = {frozenset(pair) for pair in (
    ("CATEGORY_DIGIT", "CATEGORY_SPACE"),
    ("CATEGORY_WORD", "CATEGORY_SPACE"),
    ("CATEGORY_DIGIT", "CATEGORY_NOT_DIGIT"),
    ("CATEGORY_SPACE", "CATEGORY_NOT_SPACE"),
    ("CATEGORY_WORD", "CATEGORY_NOT_WORD"),
    ("CATEGORY_DIGIT", "CATEGORY_NOT_WORD"),
)}
_MAX_RANGE_CHARS = 4096                 # code points tested one by one, at most


def _char_set(item):
    """(code point ranges, category names) for a literal or a class that
    lists what it matches, or None for anything wider or less plain (a
    negated class, [^x], the dot), which is then taken to overlap."""
    op, arg = str(item[0]), item[1]
    if op == "LITERAL":
        return [(arg, arg)], []
    if op != "IN":
        return None
    ranges, categories = [], []
    for member_op, member in arg:
        name = str(member_op)
        if name == "LITERAL":
            ranges.append((member, member))
        elif name == "RANGE":
            ranges.append(tuple(member))
        elif name == "CATEGORY":
            categories.append(str(member))
        else:                           # NEGATE, or anything unexpected
            return None
    return ranges, categories


def _disjoint(first, second, state) -> bool:
    """True only when it is PROVED that no character matches both items.
    Anything the check cannot prove counts as overlapping."""
    if state.flags & (re.IGNORECASE | re.LOCALE):
        return False                    # case folding links characters across sets
    m_first = _single_char_matcher(first, state)
    m_second = _single_char_matcher(second, state)
    if m_first is None or m_second is None:
        return False
    sets = (_char_set(first), _char_set(second))

    def _size(char_set):
        return sum(hi - lo + 1 for lo, hi in char_set[0])

    # One side that is only listed characters (no \d or \w) is settled by
    # trying each of them on the other side, whatever that is ([^a], the dot).
    for known, other in ((sets[0], m_second), (sets[1], m_first)):
        if known is not None and not known[1] and _size(known) <= _MAX_RANGE_CHARS:
            return not any(other.match(chr(c)) for lo, hi in known[0]
                           for c in range(lo, hi + 1))
    if sets[0] is None or sets[1] is None:
        return False
    # Every code point either item names outright is tried on the other, so
    # a character above 255 is tested like any other.
    if _size(sets[0]) + _size(sets[1]) > _MAX_RANGE_CHARS:
        return False
    for (ranges, _cats), other in ((sets[0], m_second), (sets[1], m_first)):
        for lo, hi in ranges:
            if any(other.match(chr(c)) for c in range(lo, hi + 1)):
                return False
    # What is left is category against category.
    return all(frozenset((a, b)) in _DISJOINT_CATEGORIES
               for a in sets[0][1] for b in sets[1][1])


def _delimited(items, index, state, scoped=False) -> bool:
    """True when the repeat at items[index] repeats one character kind and is
    followed in the same sequence by one character it can never match, as in
    \\d+\\. : the repeat can then leave in one way only, at the first
    character it does not take. The rule must be sound: inside a group that
    changes flags ((?i:...), (?s:...)) or wherever the two cannot be proved
    apart, it is False."""
    if scoped:
        return False
    _op, (_low, _high, body) = items[index]
    if len(body) != 1 or index + 1 >= len(items):
        return False
    return _disjoint(body[0], items[index + 1], state)


def _char_cost(item, icase) -> int:
    """What one character test by this one-character item costs, in units of
    one plain test. The engine keeps a class's members up to U+FFFF in a
    table, one look-up however many there are, and \\d \\s \\w cost about
    the same (measured). A member above U+FFFF cannot go in the table, so the
    engine tries each such character or range in turn. Under (?i) each is
    charged twice: the engine lowers the character searched once, and a
    member costs one compare (a range a compare and an upper-case look-up),
    so twice is a safe over-estimate. So a class may list
    at most REGEX_MAX_SLOW_MEMBERS of them, and each is charged."""
    if str(item[0]) != "IN":
        return 1
    slow = 0
    for member_op, member in item[1]:
        name = str(member_op)
        if name == "LITERAL" and member > 0xFFFF:
            slow += 1
        elif name == "RANGE" and member[1] > 0xFFFF:
            slow += 1
    if slow > REGEX_MAX_SLOW_MEMBERS:
        raise _TooManySlowMembers(f"a class may list at most {REGEX_MAX_SLOW_MEMBERS} characters or "
                       "ranges beyond U+FFFF (emoji and the like), because each one is "
                       "tested in turn for every character searched")
    return 1 + slow * (2 if icase else 1)


def _cap(value: int) -> int:
    return value if value < _CAP else _CAP


def _geometric(base: int, low: int, high: int) -> int:
    """base**low + ... + base**high, capped; 0 when low > high."""
    total, term = 0, 1
    for power in range(high + 1):
        if power >= low:
            total = _cap(total + term)
        if total >= _CAP:
            break
        term = _cap(term * base)
    return total


def _cost(items, state, scoped, seen, icase=None):
    """(ways, work) for a sequence of parsed items at one start position.
    `icase` is whether (?i) is in force here. Raises _Refused for anything
    the model does not cover."""
    if icase is None:
        icase = bool(state.flags & re.IGNORECASE)
    items = list(items)
    ways, work = 1, 0
    for index, (op, arg) in enumerate(items):
        name = str(op)
        if name not in _ALLOWED:
            what = _REFUSED_NAMES.get(name, f"the construct {name.lower()}")
            raise _Refused(f"{what} is not allowed in a regex filter")
        if name in _ONE_CHAR:
            i_ways, i_work = 1, _char_cost((op, arg), icase)
        elif name == "AT":
            if str(arg) not in _ANCHORS:
                raise _Refused(f"the anchor {str(arg).lower()} is not allowed in a regex filter")
            i_ways, i_work = 1, 1
        elif name == "SUBPATTERN":
            _group, add_flags, del_flags, body = arg
            inner = (icase or bool(add_flags & re.IGNORECASE)) and not del_flags & re.IGNORECASE
            i_ways, i_work = _cost(body, state, scoped or bool(add_flags or del_flags), seen,
                                   inner)
        elif name == "BRANCH":
            i_ways, i_work = 0, 0
            for alt in arg[1]:
                a_ways, a_work = _cost(alt, state, scoped, seen, icase)
                i_ways, i_work = _cap(i_ways + a_ways), _cap(i_work + a_work)
            i_work = max(i_work, 1)
            if i_ways > 1:
                seen.add("branched")
        else:                           # MAX_REPEAT or MIN_REPEAT
            low, high, body = arg
            open_ended = high is _re_parser.MAXREPEAT
            if low > REGEX_MAX_COUNT or (not open_ended and high > REGEX_MAX_COUNT):
                raise _Refused(f"a repeat count may be at most {REGEX_MAX_COUNT}")
            if _re_parser.SubPattern(state, list(body)).getwidth()[0] == 0:
                raise _Refused("a repeat of something that can match nothing, such as "
                               "(?:)* or (a?)+, can take minutes to run")
            # Every round takes a character, so no repeat runs more rounds
            # than there are characters searched.
            top = REGEX_MAX_VALUE if open_ended else min(high, REGEX_MAX_VALUE)
            body = list(body)
            if len(body) == 1 and str(body[0][0]) in _ONE_CHAR:
                # One scan, which tests every character it takes before it
                # can leave: the first `low` always, each costing what one
                # test of this item costs (_char_cost). Then each way out runs
                # what follows, or one way only when the next character is
                # proved apart from this one, and the scan tests them all.
                span = max(top - low + 1, 0)
                per_char = _char_cost(body[0], icase)
                if _delimited(items, index, state, scoped):
                    i_ways, i_work = min(span, 1), _cap((top + 1) * per_char)
                else:
                    i_ways, i_work = span, _cap((min(low, top) + 1) * per_char)
            else:
                inner: set = set()
                b_ways, b_work = _cost(body, state, scoped, inner, icase)
                seen |= inner
                if b_ways > 1 and top > 1:
                    seen.add("nested")
                entries = _geometric(b_ways, 0, top - 1)
                i_work = _cap(entries * max(b_work, 1) + 1)
                i_ways = _geometric(b_ways, low, top)
                # Blamed only when the group itself can leave in more than
                # one way: (\d+\.){3} leaves in one and costs nothing extra.
                if "varying" in inner and i_ways > 1:
                    seen.add("grouped")
            if top - low >= 1:
                seen.add("varying")
        work = _cap(work + ways * i_work)
        ways = _cap(ways * i_ways)
    return ways, max(work, 1)


def regex_problem(pattern: Any) -> Optional[str]:
    """Why this `regex` pattern is refused, or None when it may be used.
    Never raises: a pattern the checks cannot handle is refused in words.
    The answer for a short string is remembered, as a filter is checked once
    for every entity it is tried on. A pattern over REGEX_MAX_PATTERN
    characters is refused before it is cached or parsed."""
    if not isinstance(pattern, str):
        return "a regex pattern must be a string"
    if len(pattern) > REGEX_MAX_PATTERN:
        return f"a regex pattern may be at most {REGEX_MAX_PATTERN} characters"
    return _cached_problem(pattern)


@functools.lru_cache(maxsize=_CACHE_ENTRIES)
def _cached_problem(pattern: str) -> Optional[str]:
    return _checked(pattern)


def _checked(pattern: Any) -> Optional[str]:
    try:
        return _regex_problem(pattern)
    except Exception:
        return _UNCHECKABLE


def _regex_problem(pattern: Any) -> Optional[str]:
    if not isinstance(pattern, str):
        return "a regex pattern must be a string"
    if len(pattern) > REGEX_MAX_PATTERN:
        return f"a regex pattern may be at most {REGEX_MAX_PATTERN} characters"
    try:
        tree = _re_parser.parse(pattern)
    except re.error as exc:
        return f"the regex pattern does not compile: {exc}"
    seen: set = set()
    try:
        _ways, work = _cost(tree, tree.state, False, seen)
    except _TooManySlowMembers as why:
        # The parser folds (a|b|c) into a class and leaves no trace of which
        # was written, so the reply goes by the text: a class, a choice, or,
        # when the pattern holds both a [ and a |, a reply that names both.
        if "|" not in pattern:
            return str(why)
        return _SLOW_EITHER if "[" in pattern else _SLOW_ALTERNATIVES
    except _Refused as why:
        return str(why)
    if work > REGEX_MAX_WORK:
        if "grouped" in seen:
            return _TOO_SLOW_GROUPED
        if "nested" in seen:
            return _TOO_SLOW_NESTED
        if "branched" in seen and "varying" not in seen:
            return _TOO_SLOW_BRANCHES
        return _TOO_SLOW_ROW
    # Compiled only once the pattern is known to be cheap, so a huge count
    # or a slow shape never reaches the compiler.
    try:
        re.compile(pattern)
    except re.error as exc:
        return f"the regex pattern does not compile: {exc}"
    return None


def check_conditions(conditions: Any, what: str = "state_filter") -> None:
    """Raise ValueError naming the problem when a `regex` condition is
    refused, so a tool can say so instead of matching nothing."""
    if not isinstance(conditions, dict):
        return
    for key, cond in conditions.items():
        if isinstance(cond, dict) and "regex" in cond:
            why = regex_problem(cond["regex"])
            if why:
                raise ValueError(f"{what} '{key}': {why}")


_ORDERING  = ("gt", "gte", "lt", "lte")
_OPERATORS = ("eq", "ne", *_ORDERING, "contains", "regex")
_AGO       = re.compile(r"-\s*([0-9]{1,6})\s*([smhdw])", re.IGNORECASE)
_AGO_UNITS = {"s": "seconds", "m": "minutes", "h": "hours", "d": "days", "w": "weeks"}


def _moment(value: Any, relative: bool = False) -> Optional[datetime]:
    """`value` as a time by this Mac's clock, or None: a datetime, ISO text,
    or with `relative` a while ago ("-10m", "-1h", "-2d")."""
    try:
        if isinstance(value, str):
            ago = _AGO.fullmatch(value.strip()) if relative else None
            if ago:
                return datetime.now() - timedelta(**{_AGO_UNITS[ago[2].lower()]: int(ago[1])})
            value = datetime.fromisoformat(value.strip())
        if not isinstance(value, datetime):
            return None
        return value.astimezone().replace(tzinfo=None) if value.tzinfo else value
    except (ValueError, OverflowError):
        return None


def _in_order(value: Any, expected: Any) -> Optional[Tuple[Any, Any]]:
    """The two as numbers, or else as times, ready to compare; None when they
    are neither. Indigo holds many figures as text ("72.5"), so numbers first."""
    try:
        return float(value), float(expected)
    except (TypeError, ValueError, OverflowError):
        pass
    when, limit = _moment(value), _moment(expected, relative=True)
    return None if when is None or limit is None else (when, limit)


def held(entity: Dict[str, Any], key: str) -> Tuple[bool, Any]:
    """(whether the device has it, its value): a property of that name, or
    else a state. An empty property does not hide a state of the same name.
    A filter and a list's `fields` both read through here."""
    states = entity["states"] if "states" in entity and entity["states"] else {}
    if key in entity and (entity[key] is not None or key not in states):
        return True, entity[key]
    return (True, states[key]) if key in states else (False, None)


def filter_problem(conditions: Any, what: str = "state_filter") -> Optional[str]:
    """Why a state_filter cannot be used, by name, or None. For the tools, which
    refuse it. A stored webhook goes through check_conditions alone: a
    condition that was accepted once must not switch a subscription off."""
    if not isinstance(conditions, dict):
        return f'{what} must be an object, such as {{"onState": true}}'
    for key, condition in conditions.items():
        if not isinstance(condition, dict):
            continue
        for operator, expected in condition.items():
            if operator not in _OPERATORS:
                return (f"{what} '{key}': '{operator}' is not an operator. Use "
                        f"{', '.join(_OPERATORS)}.")
            if operator in _ORDERING and _in_order(expected, expected) is None \
                    and _moment(expected, relative=True) is None:
                return (f"{what} '{key}': {operator} needs a number or a time (an ISO "
                        f"date-time, or a while ago such as -10m, -1h or -2d), got "
                        f"{expected!r}.")
    try:
        check_conditions(conditions, what)
    except ValueError as exc:
        return str(exc)
    return None


def not_comparable(entity: Dict[str, Any], key: str, condition: Any) -> str:
    """The operator of this condition that cannot be judged on this device's
    value, or "". A device without the value has nothing to compare."""
    if not isinstance(condition, dict):
        return ""
    value = held(entity, key)[1]
    if value is None:
        return ""
    return next((op for op, expected in condition.items()
                 if op in _ORDERING and _in_order(value, expected) is None), "")


def _tests_for_null(condition: Any) -> bool:
    """Whether a condition asks about null itself, so that an empty value is
    judged by it and is not one it could say nothing about."""
    if isinstance(condition, dict):
        return any(op in ("eq", "ne") and expected is None for op, expected in condition.items())
    return condition is None


def _name_words(name: str) -> set:
    split = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", name)
    return {w for w in re.findall(r"[a-z]{3,}", split.lower())} - _PLAIN_WORDS


# Words so common in state names that sharing one says nothing.
_PLAIN_WORDS = frozenset(("state", "status", "level", "value", "mode", "input", "off", "last",
                          "current", "display", "sensor", "device"))
_LIKELY_SHOWN = 5
# How many of the names in one filter are looked up so. Each is compared with
# every state name there is, and a caller may send hundreds.
_LIKELY_FOR = 5


def likely_names(key: str, devices: Iterable[Dict[str, Any]]) -> List[str]:
    """Up to five state names, of these devices, that may be what `key` meant."""
    counts: Counter = Counter()
    same = set()
    want = key.lower()
    for device in devices:
        states = [str(name) for name in (device.get("states") or {})]
        counts.update(name for name in states if "." not in name)
        same.update(name for name in (*states, *device)
                    if str(name).lower() == want and name != key)
    near = []
    for name, count in counts.items():
        low = name.lower()
        if name == key or name in same:
            continue
        if min(len(low), len(want)) >= 4 and (want in low or low in want):
            rank = 1
        elif _name_words(name) & _name_words(key):
            rank = 2
        elif SequenceMatcher(None, low, want).ratio() >= 0.85:
            rank = 3
        else:
            continue
        near.append((rank, -count, name))
    return [*sorted(same), *(name for _, _, name in sorted(near))][:_LIKELY_SHOWN]


def filter_report(devices: List[Dict[str, Any]], conditions: Dict[str, Any]) -> Dict[str, Any]:
    """What a state_filter could and could not judge on the devices it was put
    to, for the reply: {"state_filter_note": ...} and, when no device has a
    state that was named, {"state_not_found": [...]}. A device without the state
    is left out of the answer, and saying nothing made "nobody has it" read as
    "none are"."""
    if not devices or not conditions:
        return {}
    said, missing, looked_up = [], [], 0
    total = len(devices)
    for key, condition in conditions.items():
        # A name with nothing in it gives no reading, unless the condition is
        # about that: every device has a batteryLevel, and most have none.
        reads = [held(d, key) for d in devices]
        for_null = _tests_for_null(condition)
        without = [d for d, (there, value) in zip(devices, reads)
                   if not there or (value is None and not for_null)]
        have = total - len(without)
        empty = sum(1 for there, _ in reads if there) - have
        text = (f"{have} of {total} device{'' if total == 1 else 's'} "
                f"{'has' if total == 1 else 'have'} '{key}'")
        if without:
            text += ", and nothing was judged" if not have else "; the others were not judged"
            if empty and not have:
                text += f": it is there with no value on {empty}"
            likely = likely_names(key, without) if looked_up < _LIKELY_FOR else []
            looked_up += 1
            if likely:
                text += f" (names like it there: {', '.join(likely)})"
        if not have and not empty:
            missing.append(key)
        unread = [op for op in (not_comparable(d, key, condition) for d in devices) if op]
        if unread:
            text += (f". On {len(unread)} of them it is neither a number nor a time that "
                     f"{unread[0]} can compare, so those were not judged")
        said.append(text + ".")
        if key == "lastChanged":
            said.append("lastChanged moves on any state write, not only a change that matters.")
    if looked_up > _LIKELY_FOR:
        said.append(f"Names like it were looked for only for the first {_LIKELY_FOR} of these.")
    out: Dict[str, Any] = {"state_filter_note": " ".join(said)}
    if missing:
        out["state_not_found"] = missing
    return out


class StateFilter:
    """Shared state filtering logic for Indigo entities."""
    
    @staticmethod
    def filter_by_state(
        entities: List[Dict[str, Any]], 
        state_conditions: Dict[str, Any]
    ) -> List[Dict[str, Any]]:
        """
        Filter entities by Indigo state conditions.
        
        Args:
            entities: List of entity dictionaries
            state_conditions: State requirements using Indigo state names
                Examples:
                - {"onState": True} - devices that are on
                - {"brightnessLevel": {"gt": 50}} - brightness greater than 50
                - {"onState": False, "errorState": ""} - off devices with no errors
                
        Returns:
            Filtered list of entities matching state conditions
        """
        if not state_conditions:
            return entities
        check_conditions(state_conditions)

        filtered = []
        for entity in entities:
            if StateFilter.matches_state(entity, state_conditions):
                filtered.append(entity)
                
        return filtered
    
    @staticmethod
    def matches_state(entity: Dict[str, Any], conditions: Dict[str, Any]) -> bool:
        """
        Check if an entity matches state conditions.
        
        Args:
            entity: Entity dictionary with state information
            conditions: State conditions to match
            
        Returns:
            True if entity matches all conditions
        """
        # Check direct entity properties (like onState)
        for key, expected_value in conditions.items():
            # Handle nested state conditions
            if isinstance(expected_value, dict):
                if not StateFilter._matches_complex_condition(entity, key, expected_value):
                    return False
            else:
                # Simple equality check (numeric-aware — Indigo serialises many
                # states as strings like '72.5', so a raw == to a number misses).
                found, value = held(entity, key)
                if not found or not StateFilter._loose_eq(value, expected_value):
                    return False
                    
        return True
    
    @staticmethod
    def _loose_eq(a: Any, b: Any) -> bool:
        """Equality that treats a numeric string and a number as equal — Indigo
        stores many states as strings ('72.5', '20'), so a raw == to a numeric
        filter value would never match. Falls back to direct == for non-numerics
        (e.g. 'on' == 'on', True == True).

        A bool operand is handled before the numeric attempt: plenty of plugins
        publish a boolean state as the STRING 'true' or 'True', and float('true')
        raises, so eq:true against those never matched. An unrecognised string is
        NO MATCH rather than a default — 'sort of true' must fail the comparison,
        not inherit an answer."""
        _BOOL_WORDS = {"true": True, "1": True, "on": True, "yes": True,
                       "false": False, "0": False, "off": False, "no": False}
        if isinstance(a, bool) or isinstance(b, bool):
            flag, other = (a, b) if isinstance(a, bool) else (b, a)
            if isinstance(other, bool):
                return flag == other
            if isinstance(other, str):
                parsed = _BOOL_WORDS.get(other.strip().lower())
                return parsed is not None and parsed == flag
            if isinstance(other, (int, float)):
                return bool(other) == flag
            return False
        try:
            return float(a) == float(b)
        except (TypeError, ValueError):
            return a == b

    @staticmethod
    def _matches_complex_condition(
        entity: Dict[str, Any],
        key: str,
        condition: Dict[str, str]
    ) -> bool:
        """
        Handle complex conditions like greater than, less than, etc.
        
        Args:
            entity: Entity dictionary
            key: State key to check
            condition: Complex condition dict like {"gt": 50}
            
        Returns:
            True if condition is met
        """
        found, value = held(entity, key)
        if not found:
            return False
        if value is None:
            # Nothing is there to compare: str(None) once made "contains on"
            # match an empty state. Only a test for null itself is met.
            return all(operator == "eq" and expected is None
                       for operator, expected in condition.items())

        # Handle different operators.
        #
        # Each branch decides ONLY whether its own operator passed. Operator
        # identity and outcome are kept apart deliberately: an `elif op == "eq"
        # and not matched` style chain sends a PASSING eq to the final else,
        # which is how a fail-closed default breaks the happy path.
        for operator, expected in condition.items():
            if operator in _ORDERING:
                # As numbers, or as times. What is neither does not match,
                # rather than aborting the whole filter; the tools say so
                # (filter_report) and a webhook logs it.
                pair = _in_order(value, expected)
                if pair is None:
                    return False
                v, e = pair
                if operator == "gt" and not (v > e):
                    return False
                if operator == "gte" and not (v >= e):
                    return False
                if operator == "lt" and not (v < e):
                    return False
                if operator == "lte" and not (v <= e):
                    return False
            elif operator == "ne":
                if StateFilter._loose_eq(value, expected):
                    return False
            elif operator == "eq":
                if not StateFilter._loose_eq(value, expected):
                    return False
            elif operator == "contains":
                # str() both sides: {"contains": 5} raised TypeError ('in
                # <string>' requires string as left operand, not int).
                if str(expected) not in str(value):
                    return False
            elif operator == "regex":
                # Client-supplied pattern, so checked first (regex_problem): a
                # refused or malformed one matches nothing here; the tools
                # refuse it up front through check_conditions.
                if regex_problem(expected):
                    return False
                try:
                    if not re.search(expected, str(value)[:REGEX_MAX_VALUE]):
                        return False
                except re.error:
                    return False
            else:
                # FAIL CLOSED on an operator we do not implement. Ignoring it
                # left the condition with nothing to fail, so the trailing
                # `return True` matched EVERY entity carrying that state key —
                # a typo like "gte_" silently turned a filter into a no-op, and
                # a webhook condition into a permanent match.
                return False

        return True
    
    @staticmethod
    def has_state_keywords(query: str) -> bool:
        """
        Check if query contains state-related keywords.
        
        Args:
            query: Natural language search query
            
        Returns:
            True if state keywords are detected
        """
        query_lower = query.lower()
        state_keywords = [
            r'\bon\b', r'\boff\b', r'\bactive\b', r'\binactive\b', r'\benabled\b', r'\bdisabled\b',
            r'\bbright\b', r'\bdim\b', r'\bturned on\b', r'\bturned off\b',
            r'\berror\b', r'\bfault\b', r'\bhot\b', r'\bcold\b', r'\bwarm\b', r'\bcool\b',
            r'\bopen\b', r'\bclosed\b', r'\blocked\b', r'\bunlocked\b'
        ]
        
        return any(re.search(pattern, query_lower) for pattern in state_keywords)
