#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    words.py
# Description: Names and queries as whole words. Search and every by-name tool
#              used to ask "is this run of letters anywhere in the name", so
#              "Socket 1 Pump" switched "Socket 12 Pump" and "battery" (soc)
#              listed every Socket. Here a text is split into words, and a
#              query is held by a name only when each of its words is one of
#              the name's words, with each number after the same word.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import re
import unicodedata
from functools import lru_cache
from typing import Dict, FrozenSet, List, Optional, Tuple

_APOSTROPHES = str.maketrans("", "", "'\u2018\u2019\u02bc`")

# The most words joined when comparing "En Suite" with "ensuite".
_LONGEST_RUN = 6

# Dropped from a SEARCH (never from a name to switch), and only once the whole
# phrase has been tried, since any of them can be part of a name.
FILLER = frozenset((
    "a an the all any every my our is are was were be do does did have has there "
    "this that still now currently "
    "what which where who how many much some few in on at of to for from and or "
    "with me please show find list tell get").split())

# One unbroken run of letters and digits. Marks between two digits, and a point or
# a minus sign in front of the first, are part of a number: 1.5 is not 1.05 or
# 1/5, and "Zone 1" is not "Zone 1.2".
_RUN = re.compile(r"(?:(?<!\S)[.-](?=\d))?[^\W_]+(?:(?<=\d)[^\w\s]+(?=\d)[^\W_]+)*")

# A mark written in numbers and addresses, with more of one straight after it.
_MARKED = re.compile(r"[.,:/][^\W_]")

# Punctuation people add or leave out without meaning anything by it.
_PLAIN_MARKS = frozenset("-_/\\.,:;?!\"()[]{}&|'\u2018\u2019\u02bc`\u2013\u2014\u201c\u201d")


class Words:
    """One text as words. `atoms` are the smallest pieces: split at anything
    that is not a letter or digit, at a change of case and between letters and
    digits. `chunk` numbers the unbroken run each came from, so "Lamp2" is
    lamp + 2 in one chunk. `glued` marks a piece that follows the one before
    it across a letter/digit join, as the 2 of "Lamp2" does. `typed` holds, for
    a number standing by itself, its digits as written ("01", whose atom is
    "1"), and None for everything else."""

    __slots__ = ("atoms", "chunk", "glued", "typed", "digit", "runs", "starts", "phrase")

    def __init__(self, atoms, chunk, glued, typed):
        self.atoms: Tuple[str, ...] = tuple(atoms)
        self.chunk = tuple(chunk)
        self.glued = tuple(glued)
        self.typed: Tuple[Optional[str], ...] = tuple(typed)
        self.digit = tuple(is_number(a) for a in self.atoms)
        self.phrase = f" {' '.join(self.atoms)} "
        # text -> [(start, end, chunks)] for each word and each joined run
        self.runs: Dict[str, List[Tuple[int, int, int]]] = {}
        # start -> [(end, text, chunks)], the same the other way round
        self.starts: List[List[Tuple[int, str, int]]] = []
        for i in range(len(self.atoms)):
            row, text = [], ""
            for j in range(i, min(i + _LONGEST_RUN, len(self.atoms))):
                chunks = self.chunk[j] - self.chunk[i] + 1
                # Two words may be joined, no more; and never two numbers, or
                # "1 2" would be 12.
                if chunks > 2 or (j > i and self.digit[j] and self.digit[j - 1]):
                    break
                text += self.typed[j] or self.atoms[j]
                keys = [text]
                if j == i and self.typed[i]:
                    # Two numbers match as written, or without their leading
                    # zeros when both stand by themselves.
                    keys.append(f"#{self.atoms[i]}")
                for key in keys:
                    row.append((j + 1, key, chunks))
                    self.runs.setdefault(key, []).append((i, j + 1, chunks))
            self.starts.append(row)

    def __len__(self):
        return len(self.atoms)


def is_number(piece: str) -> bool:
    """Whether an atom is a number. Only its end tells: "-18" and ".5" are."""
    return bool(piece) and not piece[-1].isalpha()


def _pieces(chunk: str) -> List[Tuple[str, bool]]:
    """[(piece, glued)] of one unbroken run of letters and digits."""
    out, start, glued = [], 0, False
    for i in range(1, len(chunk)):
        before, here = chunk[i - 1], chunk[i]
        if before.isalpha() != here.isalpha():             # a mark goes with its digits
            join = True
        elif before.islower() and here.isupper():
            join = False                                   # livingRoom
        elif (before.isupper() and here.isupper() and chunk[i + 1:i + 2].islower()
              and not re.match(r"s(?![^\W\d_])", chunk[i + 1:])):
            join = False                                   # TVPlug, but not TVs
        else:
            continue
        out.append((chunk[start:i], glued))
        start, glued = i, join
    out.append((chunk[start:], glued))
    return out


def fold_plural(word: str) -> str:
    """One form for a word and its simple plural: windows -> window,
    batteries -> battery, switches -> switch. Short words and those ending
    -ss, -us or -is (glass, status) are left alone. Only ever compare a folded
    word with another folded word."""
    if len(word) <= 3:
        return word
    if len(word) > 4 and word.endswith("ies"):
        return word[:-3] + "y"
    if len(word) > 4 and word.endswith("ie"):
        return word[:-2] + "y"                             # movie, as movies gives
    if word.endswith(("ches", "shes", "xes", "sses", "zzes")):
        return word[:-2]
    if word.endswith("s") and not word.endswith(("ss", "us", "is")):
        return word[:-1]
    return word


@lru_cache(maxsize=8192)
def split_words(text: str) -> Words:
    """`text` as Words, without case or apostrophes."""
    text = unicodedata.normalize("NFC", text).translate(_APOSTROPHES)
    atoms, chunk, glued, typed = [], [], [], []
    places = list(_RUN.finditer(text))
    found = [place.group() for place in places]
    for number, run in enumerate(found):
        # "Light 01" is Light 1, but only when the zero can mean nothing: not in
        # a code (A01B2), a longer number (1.05), after a mark that numbers and
        # addresses are written with, or beside another number.
        alone = (run.isdigit()
                 and not _MARKED.search(text, max(0, places[number].start() - 1),
                                        places[number].end() + 2)
                 and not (number and found[number - 1][-1].isdigit())
                 and not (number + 1 < len(found) and found[number + 1].lstrip(".-")[:1].isdigit()))
        for piece, join in _pieces(run):
            atoms.append((piece.lstrip("0") or "0") if alone else piece.casefold())
            chunk.append(number)
            glued.append(join)
            typed.append(piece if alone else None)
    return Words(atoms, chunk, glued, typed)


@lru_cache(maxsize=8192)
def split_folded(text: str) -> Words:
    """split_words with every word through fold_plural. For search only."""
    plain = split_words(text)
    return Words([fold_plural(a) for a in plain.atoms], plain.chunk, plain.glued, plain.typed)


def without_filler(text: str) -> str:
    """`text` without its filler words, or unchanged if nothing else is left."""
    kept = [w for w in text.split()
            if w.strip("?!.,;:\"()").casefold() not in FILLER]
    return " ".join(kept) if kept else text


def marks_in(text: str) -> FrozenSet[str]:
    """Marks in a query that tell names apart, so the name must have them too:
    "Volume +" is not "Volume -". A mark standing alone counts whatever it is;
    otherwise ordinary punctuation is ignored."""
    alone = {w for w in text.split()
             if not any(c.isalnum() for c in w) and w.strip("?!.")}
    return frozenset(alone | {c for c in text
                              if not (c.isalnum() or c.isspace() or c in _PLAIN_MARKS)})


def holds(name: Words, query: Words, whole_codes: bool = True) -> Optional[bool]:
    """Whether `name` has every word of `query` as a whole word of its own.

    None when it does not. Otherwise True when they stand together and in the
    same order, False when they are spread about or in another order. Two
    neighbouring words match one joined word and the reverse ("En Suite" and
    "ensuite"). A number must follow the same word in both, so "Bedroom 2
    Lamp" is not "Bedroom 1 Lamp 2". With whole_codes, part of a code such as
    "Vent400S" or "06P1" does not stand for the whole of it.
    """
    size, last = len(name), len(query)
    if not size or not last:
        return None
    # word of the query -> {(where its last match ended, the next must follow
    #                        straight on, all together so far)}
    reached: List[set] = [set() for _ in range(last + 1)]
    furthest = 0
    for i in range(last):
        if i > furthest:
            return None
        if i and not reached[i]:
            continue
        for q_end, text, q_chunks in query.starts[i]:
            for start, end, n_chunks in name.runs.get(text, ()):
                if q_chunks > 1 and n_chunks > 1:
                    continue
                cut_before = whole_codes and name.glued[start]
                cut_after = whole_codes and end < size and name.glued[end]
                if i == 0:
                    if cut_before:
                        continue
                    # A leading number has no word before it to agree with, so
                    # the word after it must.
                    leading = query.digit[0] and start > 0 and q_end == 1 and last > 1
                    reached[q_end].add((end, cut_after or leading, True))
                    furthest = max(furthest, q_end)
                    continue
                for before, follow, together in reached[i]:
                    beside = start == before
                    if not beside and (follow or cut_before or query.digit[i]
                                       or query.glued[i]):
                        continue
                    reached[q_end].add((end, cut_after, together and beside))
                    furthest = max(furthest, q_end)
    done = [together for _, follow, together in reached[last] if not follow]
    if not done:
        return None
    return any(done)


def names_holding(names, query: str) -> List[int]:
    """Positions in `names` of those holding every word of `query` whole."""
    asked, marks = split_words(query), marks_in(query)
    return [i for i, name in enumerate(names)
            if holds(split_words(name), asked) is not None
            and all(m in name for m in marks)]
