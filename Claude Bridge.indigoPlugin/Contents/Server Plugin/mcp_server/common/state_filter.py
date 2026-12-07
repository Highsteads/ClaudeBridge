"""
State filtering utilities for Indigo entities.
"""

from typing import Dict, List, Any, Optional
import re

try:                                    # Python 3.11 and later
    import re._parser as _re_parser
except ImportError:                     # pragma: no cover - older Pythons
    import sre_parse as _re_parser      # type: ignore[no-redef]

# The `regex` operator runs a pattern a client chose on the plugin's one web
# server thread, and Python's re has no time limit. So a pattern is checked
# before it is used: short, no repeat inside a repeat ("(a+)+") except inside a
# small bounded one whose rounds end in a fixed character ("(\d+\.){3}"), no repeated
# alternation ("(a|ab)*"), no back-reference, at most two wide repeats, and
# only the first REGEX_MAX_VALUE characters of a value are searched. That
# keeps the worst case to about a millisecond a device.
REGEX_MAX_PATTERN = 100
REGEX_MAX_VALUE = 200
REGEX_MAX_WIDE_REPEATS = 2
_WIDE = 10                              # a repeat allowing more than this is "wide"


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


def _delimited(items, index, state) -> bool:
    """True when the repeat at items[index] repeats one character kind and is
    followed in the same group by one character it can never match, as in
    (\\d+\\.){3}: each round then ends at a fixed place, so a small bounded
    outer repeat cannot make the search try every way of splitting the text."""
    _op, (_low, _high, body) = items[index]
    if len(body) != 1 or index + 1 >= len(items):
        return False
    inner = _single_char_matcher(body[0], state)
    after = _single_char_matcher(items[index + 1], state)
    if inner is None or after is None:
        return False
    return not any(inner.match(c) and after.match(c) for c in map(chr, range(256)))


def regex_problem(pattern: Any) -> Optional[str]:
    """Why this `regex` pattern is refused, or None when it may be used.
    Never raises: a pattern the checks cannot handle is refused in words."""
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
    wide = [0]
    nested = "a repeat inside a repeat, such as (a+)+, can take minutes to run"

    # inside: False (no repeat around), "bounded" (only small bounded repeats
    # around, such as {3}), or True (an open-ended or large repeat around).
    def walk(items, inside):
        items = list(items)
        for index, (op, arg) in enumerate(items):
            name = str(op)
            if name in ("MAX_REPEAT", "MIN_REPEAT", "POSSESSIVE_REPEAT"):
                low, high, body = arg
                open_ended = high is _re_parser.MAXREPEAT
                many = open_ended or high > 1
                if many and inside is True:
                    return nested
                if many and inside == "bounded" and not _delimited(items, index, state):
                    return nested
                if open_ended or high > _WIDE:
                    wide[0] += 1
                if not many:
                    child = inside
                elif inside == "bounded":
                    child = True        # nothing may repeat inside the delimited repeat
                elif not open_ended and high <= _SMALL_OUTER:
                    child = "bounded"
                else:
                    child = True
                why = walk(body, child)
                if why:
                    return why
            elif name == "BRANCH":
                if inside:
                    return "a repeated alternation, such as (a|ab)*, can take minutes to run"
                for alt in arg[1]:
                    why = walk(alt, inside)
                    if why:
                        return why
            elif name in ("GROUPREF", "GROUPREF_EXISTS"):
                return "back-references are not allowed in a regex filter"
            elif name in ("SUBPATTERN", "ATOMIC_GROUP", "ASSERT", "ASSERT_NOT"):
                # An atomic group's argument is the group's items themselves;
                # the others carry them last.
                body = arg if name == "ATOMIC_GROUP" else arg[-1]
                why = walk(body, inside)
                if why:
                    return why
        return None

    why = walk(tree, False)
    if why:
        return why
    if wide[0] > REGEX_MAX_WIDE_REPEATS:
        return (f"a regex pattern may have at most {REGEX_MAX_WIDE_REPEATS} open-ended "
                f"repeats such as .* or +")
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
