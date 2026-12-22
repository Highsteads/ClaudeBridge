"""
In-memory entity index for Indigo devices, variables and action groups.

Plain fuzzy text search with difflib — no embeddings, no model and no
database. The package was called "vector_store" until the September 2026
spring clean, a name left over from the LanceDB store it replaced.
"""

import logging
import re
from difflib import SequenceMatcher
from typing import Any, Dict, Iterable, List, Optional, Tuple

from ..words import (Words, holds, is_number, marks_in, split_folded, split_words,
                     without_filler)
from .synonyms import variants_for_query
from .type_aliases import aliases_for

# A synonym-variant match scores this fraction of the direct-query score, so
# a literal hit on what the user actually typed always outranks an expansion
# ("telly" scoring the TV Plug just below a device literally named telly).
_SYNONYM_DISCOUNT = 0.9

# What each kind of match scores. The order matters in three places: a device
# is switched by name only at 0.95 or more (toolsets/devices.py), a reply marks
# a hit under 0.6 a near miss (result_formatter.py), and a hit at 0.5 or more
# is a rival that stops a name being acted on, so the near misses below that
# could be mistaken for the device meant stay at 0.5.
_ALL_LOOSE    = 0.94     # every word, but only as part of a code ("vent", Vent400S)
_ALL_PLURAL   = 0.93     # every word once plurals are folded
_ALL_FILLER   = 0.92     # every word that says something
_TOGETHER     = 0.8      # every word, between name, type, folder and description
_DESCRIPTION  = 0.75     # the phrase is in the description or model
_ALIAS_ONLY   = 0.7      # its kind of device, not its name
_FOLDER_ONLY  = 0.65     # in the folder asked for, and nothing of its own matches
_LOOKALIKE    = (0.5, 0.65)   # by how alike the letters are
_WRONG_NUMBER = 0.55     # the most a look-alike with other numbers can score
_ALL_INSIDE   = 0.55     # every word, some only as part of a longer one
_SOME_WORDS   = 0.5      # times the share of the words found
_ALIKE_FROM   = 0.6      # SequenceMatcher ratio that counts as a look-alike

# Words of a deviceTypeId that say nothing about what the device is.
_TYPE_NOISE = frozenset(("type", "device", "custom", "plugin", "indigo"))


# How the reply names a full match that is not by the entity's name.
_FOUND_BY = {"alias": "type", "folder": "folder", "description": "description"}

_NO_WORDS: frozenset = frozenset()


def _bag(*texts: Words) -> set:
    return {word for text in texts for word in (*text.atoms, *text.runs)}


class _Entity:
    """The words of one entity, worked out once when the index is loaded."""

    __slots__ = ("lower", "plain", "folded", "about", "own", "folder", "any",
                 "letters", "numbers", "long_numbers", "phrases")

    def __init__(self, entity: Dict[str, Any], folder: str = ""):
        name = str(entity.get("name") or "")
        about = f"{entity.get('description') or ''} . {entity.get('model') or ''}"
        kind = [w for w in split_folded(str(entity.get("deviceTypeId") or "")).atoms
                if len(w) >= 4 and w not in _TYPE_NOISE]
        self.lower = name.strip().casefold()
        self.plain = split_words(name)
        self.folded = split_folded(name)
        self.about = split_folded(about)
        self.own = _bag(self.folded)
        self.any = (self.own | _bag(self.about, split_folded(aliases_for(entity)))
                    | set(kind))
        in_folder = split_folded(folder)
        self.folder = _bag(in_folder)
        self.letters = " " + " ".join(sorted(self.any))
        self.numbers = {a for a, digit in zip(self.plain.atoms, self.plain.digit) if digit}
        # Those written with marks in them, such as 1.05 or an address.
        self.long_numbers = " ".join(a for a in (*self.plain.atoms, *self.about.atoms)
                                     if not a.isalnum())
        self.phrases = self.folded.phrase + self.about.phrase + in_folder.phrase


class _Query:
    """The same for one query, or one synonym variant of it. With `by_name` a
    name is being looked up, and the folder a device sits in is no part of its
    name: counted, it made every "... 1" in the kitchen a rival for "Kitchen
    Light 1"."""

    __slots__ = ("by_name", "lower", "plain", "folded", "core", "marks", "numbers", "matcher")

    def __init__(self, text: str, by_name: bool = False):
        self.by_name = by_name
        self.lower = text.strip().casefold()
        self.plain = split_words(text)
        self.folded = split_folded(text)
        self.core = split_folded(without_filler(text))
        self.marks = marks_in(text)
        self.numbers = {a for a, digit in zip(self.plain.atoms, self.plain.digit) if digit}
        self.matcher = SequenceMatcher(None, "", self.lower)


class EntityIndex:
    """Lightweight in-memory entity index with fuzzy text search."""

    def __init__(self, logger: Optional[logging.Logger] = None):
        self.logger  = logger or logging.getLogger("Plugin")
        self._store: Dict[str, List[Dict[str, Any]]] = {
            "devices":   [],
            "variables": [],
            "actions":   [],
        }
        # kind -> [(entity, its words)]. Replaced whole on a reload, so a search
        # running meanwhile sees one load or the other, never half of each.
        self._rows: Dict[str, List[Tuple[Dict[str, Any], _Entity]]] = {}
        self.logger.debug("Entity index initialised")

    # ------------------------------------------------------------------
    # Population
    # ------------------------------------------------------------------

    def load_entities(
        self,
        devices:   List[Dict[str, Any]],
        variables: List[Dict[str, Any]],
        actions:   List[Dict[str, Any]],
        folders:   Optional[Dict[Any, str]] = None,
    ) -> None:
        """Store entity lists for search. Called by EntityIndexManager.
        `folders` is {device folder id: name}, so "kitchen lamp" can find a
        lamp that only its folder places in the kitchen."""
        folders = folders or {}
        store = {"devices": list(devices), "variables": list(variables),
                 "actions": list(actions)}
        self._rows = {kind: [(e, _Entity(e, folders.get(e.get("folderId"), "")
                                         if kind == "devices" else "")) for e in rows]
                      for kind, rows in store.items()}
        self._store = store
        self.logger.debug(
            f"Store updated: {len(devices)} devices, "
            f"{len(variables)} variables, {len(actions)} actions"
        )

    # ------------------------------------------------------------------
    # Scoring
    # ------------------------------------------------------------------

    def _score(self, query: str, entity: Dict[str, Any]) -> float:
        """Return a 0.0-1.0 relevance score for an entity against a query."""
        return self._score_kind(query, entity)[0]

    def _score_kind(self, query: str, entity: Dict[str, Any]) -> Tuple[float, str]:
        """(score, kind of match) for one entity and one query as typed."""
        asked, held = _Query(query), _Entity(entity)
        score, kind = self._full_match(asked, held)
        return (score, kind) if score else self._near_miss(asked, held)

    @staticmethod
    def _full_match(q: _Query, e: _Entity) -> Tuple[float, str]:
        """Every word that was asked for is there, as a whole word: name, words,
        plural, filler, together, description, alias or folder. Else (0, "none").
        Only `name` and a strict `words` reach the score a device is switched
        at (see words.holds)."""
        if q.lower and q.lower == e.lower:
            return 1.0, "name"
        if not q.plain.atoms:
            return 0.0, "none"
        same_marks = all(mark in e.lower for mark in q.marks)
        if same_marks:
            whole = holds(e.plain, q.plain)
            if whole is not None:
                return (1.0, "name") if whole else (0.95, "words")
            if holds(e.plain, q.plain, whole_codes=False) is not None:
                return _ALL_LOOSE, "words"
            if holds(e.folded, q.folded, whole_codes=False) is not None:
                return _ALL_PLURAL, "plural"
            if (q.core.atoms != q.folded.atoms
                    and not ("on" in q.folded.atoms and "off" in e.own)
                    and holds(e.folded, q.core, whole_codes=False) is not None):
                return _ALL_FILLER, "filler"

        # "on" is dropped as filler, but "Lights Off" is no answer to "lights on".
        if "on" in q.folded.atoms and "off" in e.own and "on" not in e.own:
            return 0.0, "none"

        in_name, in_folder = False, False
        if EntityIndex._numbers_in_place(q.core, e):
            folder = _NO_WORDS if q.by_name else e.folder
            for word in EntityIndex._wanted(q.core, e, folder):
                if word in e.own:
                    in_name = same_marks
                elif word in e.any:
                    pass
                elif word in folder:
                    in_folder = True
                else:
                    break
            else:
                if in_folder:
                    return (_TOGETHER if in_name else _FOLDER_ONLY), "folder"
                if in_name:
                    return _TOGETHER, "together"
                if q.folded.phrase in e.about.phrase or q.core.phrase in e.about.phrase:
                    return _DESCRIPTION, "description"
                return _ALIAS_ONLY, "alias"
        return 0.0, "none"

    @staticmethod
    def _wanted(q: Words, e: _Entity, folder: Iterable[str]) -> Iterable[str]:
        """The words of a query, two of them joined where only the joined word
        is known ("en suite" for an Ensuite Lamp)."""
        i = 0
        while i < len(q.atoms):
            word = q.atoms[i]
            pair = word + q.atoms[i + 1] if i + 1 < len(q.atoms) else ""
            if pair and word not in e.any and word not in folder \
                    and (pair in e.any or pair in folder):
                yield pair
                i += 2
            else:
                yield word
                i += 1

    @staticmethod
    def _numbers_in_place(q: Words, e: _Entity) -> bool:
        """Whether each number asked for follows the same word it follows in
        the entity's own text."""
        for i, digit in enumerate(q.digit):
            if digit:
                before = f"{q.atoms[i - 1]} " if i else ""
                if f" {before}{q.atoms[i]} " not in e.phrases:
                    return False
        return True

    @staticmethod
    def _near_miss(q: _Query, e: _Entity) -> Tuple[float, str]:
        """Part of what was asked: inside (every word, some only as part of a
        longer one), partial (some words, or a number after another word) or
        fuzzy (a name with similar letters). The reply marks all three. A
        look-alike can be a different device altogether ('Bedroom 3 Lamp' for
        'Bedroom 2 Lamp' is 93% alike), so it never outranks a full match."""
        if not q.plain.atoms:
            return (_ALL_INSIDE, "inside") if q.lower and q.lower in e.lower else (0.0, "none")
        folder = _NO_WORDS if q.by_name else e.folder
        wanted = list(EntityIndex._wanted(q.core, e, folder))
        whole = parts = cut_numbers = 0
        for word in wanted:
            if word in e.any or word in folder:
                whole += 1
            elif is_number(word):
                # "1.68" of a longer number is worth showing, never "inside".
                if e.long_numbers and re.search(
                        rf"(?<!\d){re.escape(word)}(?!\d)", e.long_numbers):
                    cut_numbers += 1
            elif ((len(word) >= 2 and f" {word}" in e.letters)
                  or (len(word) >= 3 and word in e.letters)
                  or any(len(own) >= 4 and word.startswith(own) for own in e.own)):
                parts += 1
        if whole + parts == len(wanted):
            in_place = EntityIndex._numbers_in_place(q.core, e)
            score, kind = ((_ALL_INSIDE, "inside") if parts and in_place
                           else (_SOME_WORDS, "partial"))
        else:
            score = _SOME_WORDS * (whole + (parts + cut_numbers) / 2) / len(wanted)
            kind = "partial" if score else "none"

        # Last, because it is slow: the two cheap bounds rule out most names.
        matcher = q.matcher
        matcher.set_seq1(e.lower)
        if (matcher.real_quick_ratio() >= _ALIKE_FROM
                and matcher.quick_ratio() >= _ALIKE_FROM):
            ratio = matcher.ratio()
            if ratio >= _ALIKE_FROM:
                low, high = _LOOKALIKE
                alike = low + (high - low) * (ratio - _ALIKE_FROM) / (1 - _ALIKE_FROM)
                if q.numbers != e.numbers:
                    alike = min(alike, _WRONG_NUMBER)
                if alike > score:
                    score, kind = alike, "fuzzy"
        return score, kind

    # ------------------------------------------------------------------
    # Search
    # ------------------------------------------------------------------

    def search(
        self,
        query:                str,
        entity_types:         Optional[List[str]] = None,
        top_k:                int   = 10,
        similarity_threshold: float = 0.3,
        extra:                Optional[Dict[str, List[Dict[str, Any]]]] = None,
        by_name:              bool = False,
    ) -> Tuple[List[Dict[str, Any]], Dict[str, Any]]:
        """
        Search entities using fuzzy text matching.

        Args:
            query:                Natural language search query
            entity_types:         Entity types to search ('devices', 'variables',
                                  'actions', and any key of `extra`)
            top_k:                Maximum results to return
            similarity_threshold: Minimum score (0-1) to include a result
            extra:                Lists read fresh by the caller and scored the
                                  same way as the stored ones ('triggers',
                                  'schedules', 'control_pages'). They are not
                                  kept: Indigo tells the plugin nothing when one
                                  of them is renamed, so a stored copy could be
                                  out of date.
            by_name:              A name is being looked up, so the folder a
                                  device sits in counts for nothing.

        Returns:
            (results, metadata) — metadata carries total_found,
            total_returned and truncated
        """
        if entity_types is None:
            entity_types = ["devices", "variables", "actions"]

        # Query-time synonym expansion: "telly" also tries "tv"/"television",
        # "lounge" also tries "living room". Computed ONCE per search; each
        # variant scores with a small discount so literal matches win.
        asked = _Query(query, by_name)
        variants = [_Query(v, by_name) for v in variants_for_query(query)]

        results = []
        extra = extra or {}
        loaded = self._rows
        for et in entity_types:
            if et in extra:
                rows = [(e, _Entity(e)) for e in extra[et]]
            elif et in loaded:
                rows = loaded[et]
            else:
                continue
            for entity, text in rows:
                score, kind = self._full_match(asked, text)
                swapped = False
                for variant in variants:
                    if score >= _SYNONYM_DISCOUNT:
                        break  # no synonym can beat it
                    variant_score, variant_kind = self._full_match(variant, text)
                    variant_score *= _SYNONYM_DISCOUNT
                    if variant_score > score:
                        score, kind, swapped = variant_score, variant_kind, True
                if not score:
                    score, kind = self._near_miss(asked, text)
                if score >= similarity_threshold:
                    item = dict(entity)
                    item["_similarity_score"] = score
                    item["_match_kind"]       = kind
                    # Not by a word of its own that was typed: say by what.
                    how = "synonym" if swapped else _FOUND_BY.get(kind)
                    if how:
                        item["_matched_as"]   = how
                    item["_entity_type"]      = et.rstrip("s")  # 'devices' -> 'device'
                    results.append(item)

        # What is called exactly that comes first, so no cut can lose it;
        # equal scores keep Indigo's order.
        results.sort(key=lambda x: (str(x.get("name") or "").strip().casefold() != asked.lower,
                                    -x["_similarity_score"]))
        limited  = results[:top_k]
        total    = len(results)
        metadata = {
            "total_found":    total,
            "total_returned": len(limited),
            "truncated":      total > top_k,
        }
        return limited, metadata

    # ------------------------------------------------------------------
    # Stats / lifecycle
    # ------------------------------------------------------------------

    def get_stats(self) -> Dict[str, Any]:
        return {
            "tables": {k: len(v) for k, v in self._store.items()},
        }

    def close(self) -> None:
        self._store = {"devices": [], "variables": [], "actions": []}
        self._rows = {}
        self.logger.debug("Entity index closed")
