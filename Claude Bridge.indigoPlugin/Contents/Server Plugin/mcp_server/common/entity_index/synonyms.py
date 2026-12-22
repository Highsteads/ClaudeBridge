#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    synonyms.py
# Description: Word-level synonym groups for the search store. Complements
#              type_aliases.py (deviceTypeId -> vocabulary) with QUERY-time
#              expansion: when a query word belongs to a group, its siblings
#              are tried against entity text too — so "telly" finds the Sony
#              TV Plug, "lounge" finds Living Room devices, and "rad" finds
#              the TRVs. The synonym-recall benefit of semantic search with
#              no embeddings, no network calls, no dependencies.
#              Vocabulary freshly authored for this estate (UK-flavoured);
#              growing it is a one-line edit — tune on real miss patterns.
# Author:      CliveS & Claude Opus 4.8
# Date:        23-07-2026
# Version:     1.0

from typing import List, Set, Tuple

from ..words import fold_plural

# Groups of interchangeable words/phrases. Multi-word phrases allowed —
# matching is on space-normalised lower-case text. Keep groups TIGHT: an
# over-broad group ("kitchen" ~ "cooking") costs precision estate-wide.
SYNONYM_GROUPS: Tuple[Set[str], ...] = (
    # Rooms / places (estate folder + naming reality: Living Room, En Suite,
    # Conservatory, Drive, Garage, Hall, Study, Loft, Utility)
    {"lounge", "living room", "sitting room", "front room"},
    {"bathroom", "washroom"},
    {"en suite", "ensuite"},            # a room of its own, not the bathroom
    {"toilet", "loo", "wc", "cloakroom"},
    {"garden", "outside", "outdoor", "exterior", "yard"},
    {"hallway", "hall", "corridor"},    # not the landing, which is upstairs
    {"study", "office", "den"},
    {"loft", "attic"},
    {"conservatory", "sunroom"},
    {"driveway", "drive"},
    {"utility", "laundry"},

    # Heating / climate
    {"radiator", "trv", "rad"},
    {"boiler", "central heating"},
    {"thermostat", "stat"},
    {"hot water", "cylinder", "immersion"},

    # Lighting
    {"lamp", "light", "bulb"},
    {"spotlight", "spots", "downlight", "downlighter"},
    {"strip", "led strip", "lightstrip"},

    # Media / appliances
    {"tv", "telly", "television"},
    {"fridge", "refrigerator"},
    {"washing machine", "washer"},
    {"tumble dryer", "dryer"},
    {"hoover", "vacuum"},

    # Openings / security
    {"curtains", "blinds", "shades", "shutters"},
    {"doorbell", "bell", "chime"},
    {"cctv", "camera", "cam"},
    {"alarm", "siren", "sounder"},
    {"lock", "locked", "unlocked"},

    # Power / energy
    {"socket", "plug", "outlet", "power point"},
    {"meter", "consumption", "usage"},
    {"solar", "pv", "panels"},
    {"battery", "batteries", "soc"},
    {"inverter", "sigen", "sigenergy"},

    # Water / outdoors
    {"leak", "flood", "moisture"},
    {"weather", "ecowitt"},

    # Occupancy
    {"presence", "occupancy", "motion", "pir"},

    # Vehicles (Qashqai lives on the hub as a favourite)
    {"car", "qashqai", "vehicle"},
)


# Each variant is scored against every entity, so a question full of these
# words must not multiply the work without limit.
MAX_VARIANTS = 20

# (group's phrases in a fixed order, each with its words folded to the singular)
_GROUPS = tuple(
    tuple((term, tuple(fold_plural(w) for w in term.split())) for term in sorted(group))
    for group in SYNONYM_GROUPS)


def variants_for_query(query: str) -> List[str]:
    """
    Alternative query strings implied by synonym membership.

    For each group containing a word (or phrase) of the query, singular or
    plural, produce one variant per sibling with that word swapped: "telly in
    the lounge" gives "tv in the lounge", "television in the lounge", "telly in
    the living room" and so on. The query itself is not included, and at most
    MAX_VARIANTS come back. Deterministic order (group order, sorted siblings)
    so scoring is stable. Empty list when nothing matches, the common case.
    """
    words = [w.strip("?!.,;:\"()") for w in str(query).casefold().split()]
    words = [w for w in words if w]
    folded = [fold_plural(w) for w in words]
    normalised = " ".join(words)

    variants: List[str] = []
    seen: Set[str] = {normalised}
    for group in _GROUPS:
        for _term, wanted in group:
            size = len(wanted)
            at = [i for i in range(len(folded) - size + 1)
                  if tuple(folded[i:i + size]) == wanted]
            if not at:
                continue
            for sibling, other in group:
                if other == wanted:
                    continue
                out, i = [], 0
                while i < len(words):
                    if i in at:
                        out.append(sibling)
                        i += size
                    else:
                        out.append(words[i])
                        i += 1
                variant = " ".join(out)
                if variant not in seen:
                    seen.add(variant)
                    variants.append(variant)
                    if len(variants) >= MAX_VARIANTS:
                        return variants
    return variants
