"""
State filtering utilities for Indigo entities.
"""

from typing import Dict, List, Any, Optional
import functools
import math
import re

try:                                    # Python 3.11 and later
    import re._parser as _re_parser
except ImportError:                     # pragma: no cover - older Pythons
    import sre_parse as _re_parser      # type: ignore[no-redef]

# The `regex` operator runs a pattern a client chose on the plugin's one web
# server thread, and Python's re has no time limit. So a pattern is checked
# before it is used: short, no repeat inside a repeat ("(a+)+") except inside a
# small bounded one whose rounds end in a fixed character ("(\d+\.){3}"), no repeated
# alternation ("(a|ab)*"), no back-reference, and a limit on how many ways its
# repeats can share out the text (below). Only the first REGEX_MAX_VALUE
# characters of a value are searched.
#
# The share-out limit (audit D4, 07-12-2026). A repeat whose length can vary
# (*, +, ?, {m,n} with m < n) is a choice the engine may have to revisit when
# a later part fails. Repeats in a row multiply: a{0,10} seven times then b
# offered 11**7 ways to split one value and took 3 s. So every such repeat
# counts for (span + 1), the number of lengths it can take, with two
# exceptions: the pattern's very last item counts for nothing (nothing after
# it can fail), and a repeat of one character kind followed by a character it
# can never match ("[a-z]+ ", "colou?r") counts for two, as it can end in only
# one place but still scans to find it. Alternatives count for their sum. A
# pattern whose product is above REGEX_MAX_SPLITS is refused (the product is
# also capped by the number of ways k lengths can sum to at most
# REGEX_MAX_VALUE, which only matters for long rows of short repeats). The
# limit is set by measurement, not proof from first principles:
# tests/test_regex_bound.py generates thousands of patterns inside the rule and
# times each against adversarial 200-character values, and none may take
# 50 ms. A sweep of 90,000 such patterns found the slowest at about 18 ms on a
# development Mac; at a limit of 1000 the slowest took 35 ms. In practice one .*
# in the middle of a pattern is allowed and two are not.
REGEX_MAX_PATTERN = 100
REGEX_MAX_VALUE = 200
REGEX_MAX_SPLITS = 500
_SMALL_OUTER = 16                       # (x){n,m} with m at most this may hold a delimited repeat
_UNCHECKABLE = ("the regex pattern could not be checked, so it is refused; write it "
                "without atomic groups or other rare constructs")

try:                                    # Python 3.11 and later
    import re._compiler as _re_compiler
except ImportError:                     # pragma: no cover - older Pythons
    import sre_compile as _re_compiler  # type: ignore[no-redef]


def _single_char_matcher(item, state):
    """A compiled pattern for one parsed item that matches one character
    (a literal, a class, a category), or None for anything else."""
    if str(item[0]) not in ("LITERAL", "NOT_LITERAL", "IN", "ANY"):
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
    followed in the same group by one character it can never match, as in
    (\\d+\\.){3}: each round then ends at a fixed place, so a small bounded
    outer repeat cannot make the search try every way of splitting the text.
    The rule must be sound: inside a group that changes flags ((?i:...),
    (?s:...)) or wherever the two cannot be proved apart, it is False."""
    if scoped:
        return False
    _op, (_low, _high, body) = items[index]
    if len(body) != 1 or index + 1 >= len(items):
        return False
    return _disjoint(body[0], items[index + 1], state)


def regex_problem(pattern: Any) -> Optional[str]:
    """Why this `regex` pattern is refused, or None when it may be used.
    Never raises: a pattern the checks cannot handle is refused in words.
    The answer for a string is remembered, as a filter is checked once for
    every entity it is tried on."""
    if isinstance(pattern, str):
        return _cached_problem(pattern)
    return _checked(pattern)


@functools.lru_cache(maxsize=256)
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
        re.compile(pattern)
    except re.error as exc:
        return f"the regex pattern does not compile: {exc}"
    except Exception:
        return _UNCHECKABLE
    state = tree.state
    nested = "a repeat inside a repeat, such as (a+)+, can take minutes to run"
    refused: List[str] = []

    def splits(prod: int, count: int) -> int:
        return min(prod, math.comb(REGEX_MAX_VALUE + count, count))

    # inside: False (no repeat around), "bounded" (only small bounded repeats
    # around, such as {3}), or True (an open-ended or large repeat around).
    # Returns (product of span+1, number of counted repeats) for the items.
    def walk(items, inside, top=False, scoped=False):
        items = list(items)
        prod, count = 1, 0
        for index, (op, arg) in enumerate(items):
            name = str(op)
            if refused:
                break
            if name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
                low, high, body = arg
                open_ended = high is _re_parser.MAXREPEAT
                many = open_ended or high > 1
                if many and inside is True:
                    refused.append(nested)
                    break
                delimited = _delimited(items, index, state, scoped)
                if many and inside == "bounded" and not delimited:
                    refused.append(nested)
                    break
                if not many:
                    child = inside
                elif inside == "bounded":
                    child = True        # nothing may repeat inside the delimited repeat
                elif not open_ended and high <= _SMALL_OUTER:
                    child = "bounded"
                else:
                    child = True
                b_prod, b_count = walk(body, child, scoped=scoped)
                top_high = REGEX_MAX_VALUE if open_ended else min(high, REGEX_MAX_VALUE)
                rounds = max(top_high, 1)
                r_prod = min(b_prod ** rounds, 10 ** 12)
                r_count = b_count * rounds
                variable = top_high > low
                last = top and index == len(items) - 1
                if variable and not last:
                    # A delimited repeat ends in one place on each path, but
                    # still scans to find it, so it counts double, not span.
                    factor = 2 if delimited else top_high - low + 1
                    r_prod = min(r_prod * factor, 10 ** 12)
                    r_count += 1
                prod, count = min(prod * r_prod, 10 ** 12), count + r_count
            elif name == "BRANCH":
                if inside:
                    refused.append("a repeated alternation, such as (a|ab)*, can take "
                                   "minutes to run")
                    break
                alt_prod, alt_count = 0, 0
                for alt in arg[1]:
                    a_prod, a_count = walk(alt, inside, scoped=scoped)
                    alt_prod, alt_count = alt_prod + a_prod, max(alt_count, a_count)
                prod, count = min(prod * alt_prod, 10 ** 12), count + alt_count
            elif name in ("GROUPREF", "GROUPREF_EXISTS"):
                refused.append("back-references are not allowed in a regex filter")
                break
            elif name in ("SUBPATTERN", "ATOMIC_GROUP", "ASSERT", "ASSERT_NOT"):
                # An atomic group's argument is the group's items themselves;
                # the others carry them last.
                body = arg if name == "ATOMIC_GROUP" else arg[-1]
                last = top and index == len(items) - 1 and name == "SUBPATTERN"
                # A group that adds or removes flags ((?i:...), (?s:...))
                # changes what its characters match, so nothing inside it is
                # treated as delimited.
                flagged = name == "SUBPATTERN" and bool(arg[1] or arg[2])
                g_prod, g_count = walk(body, inside, top=last, scoped=scoped or flagged)
                prod, count = min(prod * g_prod, 10 ** 12), count + g_count
        return prod, count

    prod, count = walk(tree, False, top=True)
    if refused:
        return refused[0]
    if splits(prod, count) > REGEX_MAX_SPLITS:
        return ("the regex pattern has too many repeats whose length can vary (*, +, ? "
                "or {m,n}) one after another, which can take seconds to run; use fewer, "
                "or anchor them with a fixed character after each, as in [a-z]+ ")
    return None


def check_conditions(conditions: Any) -> None:
    """Raise ValueError naming the problem when a `regex` condition is
    refused, so a tool can say so instead of matching nothing."""
    if not isinstance(conditions, dict):
        return
    for key, cond in conditions.items():
        if isinstance(cond, dict) and "regex" in cond:
            why = regex_problem(cond["regex"])
            if why:
                raise ValueError(f"state_filter '{key}': {why}")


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
                # First check direct property
                if key in entity:
                    if not StateFilter._loose_eq(entity[key], expected_value):
                        return False
                # Then check in states dictionary if present
                elif "states" in entity and key in entity["states"]:
                    if not StateFilter._loose_eq(entity["states"][key], expected_value):
                        return False
                else:
                    # State not found, condition fails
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
        # Get the value from entity or states
        value = None
        if key in entity:
            value = entity[key]
        elif "states" in entity and key in entity["states"]:
            value = entity["states"][key]
        else:
            return False
            
        # Handle different operators.
        #
        # Each branch decides ONLY whether its own operator passed. Operator
        # identity and outcome are kept apart deliberately: an `elif op == "eq"
        # and not matched` style chain sends a PASSING eq to the final else,
        # which is how a fail-closed default breaks the happy path.
        for operator, expected in condition.items():
            if operator in ("gt", "gte", "lt", "lte"):
                # Ordering operators: coerce both operands to float. Indigo
                # serialises many states as strings (e.g. '72.5') and some are
                # None — a raw str/None compared to a number raises TypeError in
                # Python 3.13. Treat a non-numeric operand as 'does not match'
                # (return False) rather than aborting the whole filter.
                try:
                    v = float(value)
                    e = float(expected)
                except (TypeError, ValueError):
                    return False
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
