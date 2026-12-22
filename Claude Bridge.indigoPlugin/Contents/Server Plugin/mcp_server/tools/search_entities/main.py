"""
Search entities handler for natural language search of Indigo entities.
"""

import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...common import names
from ...common.entity_index import EntityIndex
from ...common.indigo_device_types import DeviceClassifier
from ...common.state_filter import StateFilter, filter_report
from ...common.walk import count_of, read_counts
from ..base_handler import BaseToolHandler
from .automation_rows import LIVE_KINDS, read_live
from .query_parser import QueryParser
from .result_formatter import ResultFormatter, is_full_match

# The index is asked for every match. What to leave out is decided here, after
# the filters: a list cut first can lose every device the filter was for.
_EVERY_MATCH = 1_000_000

# Rows a filtered search may show, and how far near misses may fill a reply.
_FILTERED_LIMIT = 50
_NEAR_MISS_ROWS = 10

# How many to show when there is nothing but near misses.
_NEAR_MISSES_ALONE = 5

# Other matches named beside a single exact one.
_ALSO_SHOWN = 5


def _kind_of(hit: Dict[str, Any]) -> str:
    return f"{hit.get('_entity_type')}s"


def _counts(hits: List[Dict[str, Any]]) -> Dict[str, int]:
    out: Dict[str, int] = {}
    for hit in hits:
        out[_kind_of(hit)] = out.get(_kind_of(hit), 0) + 1
    return out


def _shared_out(hits: List[Dict[str, Any]], places: int, kinds: List[str]) -> List[Dict[str, Any]]:
    """The best hits for so many places. When several kinds were asked for,
    each takes a place in turn while it has hits left, so forty devices cannot
    hide the one trigger; the order stays the search's own."""
    if places <= 0 or len(hits) <= places or len(kinds) < 2:
        return hits[:max(0, places)]
    waiting = {kind: [h for h in hits if _kind_of(h) == kind] for kind in kinds}
    chosen: set = set()
    while len(chosen) < places and any(waiting.values()):
        for row in waiting.values():
            if row and len(chosen) < places:
                chosen.add(id(row.pop(0)))
    return [h for h in hits if id(h) in chosen]


class SearchEntitiesHandler(BaseToolHandler):
    """Handler for searching Indigo entities with semantic search."""
    
    def __init__(
        self, 
        data_provider: "IndigoDataProvider",
        entity_index: EntityIndex,
        logger: Optional[logging.Logger] = None,
        freshen: Optional[Callable[[], Any]] = None,
        ready: Optional[Callable[[], bool]] = None,
        missing: Optional[Callable[[], Dict[str, int]]] = None,
    ):
        """
        Initialize the search entities handler.
        
        Args:
            data_provider: Data provider for accessing entity data
            entity_index: In-memory entity index to search
            logger: Optional logger instance
            freshen: Called before every search; rebuilds the index when
                Indigo has reported an added, removed or renamed entity
                (EntityIndexManager.refresh_if_dirty)
            ready: True once the index has loaded at least once. Until then
                an empty index would answer 'Nothing matched' for a device
                that exists, so search refuses instead.
            missing: {kind: how many objects the index is without, because
                they could not be read} (EntityIndexManager.unreadable)
        """
        super().__init__(tool_name="search_entities", logger=logger)
        self.data_provider = data_provider
        self.entity_index = entity_index
        self._freshen = freshen
        self._ready = ready
        self._missing = missing
        self.query_parser = QueryParser()
        self.result_formatter = ResultFormatter()
    
    def search(
        self,
        query: str,
        device_types: Optional[List[str]] = None,
        entity_types: Optional[List[str]] = None,
        state_filter: Optional[Dict[str, Any]] = None,
        detail: str = "slim",
        top_k: Optional[int] = None,
    ) -> Dict[str, Any]:
        """
        Search for Indigo entities using natural language with optional filtering.
        
        Args:
            query: Natural language search query
            device_types: Optional list of device types to filter by
            entity_types: Optional list of entity types to search
            state_filter: Optional state conditions to apply after semantic search
            top_k: Set when a NAME is being looked up: the most hits to
                return, whatever the words in it suggest, near misses
                included, since any of them can make the name ambiguous.
            
        Returns:
            Dictionary with formatted search results
        """
        try:
            # Every search and every by-name tool comes through here.
            if not str(query or "").strip():
                return {"success": False,
                        "error": ("query is required: a name or a few words. To list "
                                  "everything, use list_devices or list_variables.")}
            refusal = names.too_long(query)
            if refusal:
                return {"success": False, "error": refusal}

            # An EMPTY device_types list means "no filter", as it does in the
            # wrapper and in QueryParser, which both test truthiness. This method
            # tested `is not None`, so an empty list skipped the validation and
            # the top_k over-fetch yet still reached the filter — where matching
            # nothing discarded every device from the results.
            if not device_types:
                device_types = None
            if not state_filter:
                state_filter = None

            # Concise query logging
            query_short = query[:50] + "..." if len(query) > 50 else query
            self.debug_log(f"Searching: '{query_short}'")

            # Rebuild first if Indigo has told us the index is out of date.
            if self._freshen is not None:
                self._freshen()

            if self._ready is not None and not self._ready():
                return {"success": False, "index_ready": False,
                        "error": ("The search index has not finished loading since Claude "
                                  "Bridge started, so a search now could miss things that "
                                  "exist. Try again in a few seconds, or use list_devices "
                                  "or list_variables, which read Indigo directly.")}

            # Parse query to determine search parameters
            search_params = self.query_parser.parse(query, device_types, entity_types)
            limit = search_params["top_k"]
            if state_filter is not None:
                limit = max(limit, _FILTERED_LIMIT)
            if top_k is not None:
                limit = max(1, int(top_k))

            # Triggers, schedules and control pages are read from Indigo now,
            # not from the index (see automation_rows).
            live_kinds = [k for k in search_params["entity_types"] if k in LIVE_KINDS]
            extra, unreadable = read_live(live_kinds) if live_kinds else ({}, [])
            left_out = {**(self._missing() if self._missing is not None else {}),
                        **read_counts(**extra)}
            left_out = {k: n for k, n in left_out.items() if k in search_params["entity_types"]}

            # Text search works best with the original query — LLM expansion
            # turns "conservatory lamp" into long descriptions that break substring matching
            index_args: Dict[str, Any] = {"extra": extra} if extra else {}
            if top_k is not None:
                index_args["by_name"] = True
            hits, _ = self.entity_index.search(
                query=query,
                entity_types=search_params["entity_types"],
                top_k=_EVERY_MATCH,
                similarity_threshold=search_params["threshold"],
                **index_args,
            )

            if device_types is not None and "devices" in search_params["entity_types"]:
                hits = self._filter_devices_by_type(hits, device_types)

            # The index finds WHICH entities match; what they say now comes
            # from Indigo. The index is rebuilt on renames and once an hour, so
            # its copy of a light's state or a variable's value is an old one.
            # A state filter judges the live value, so it reads every match
            # first; otherwise only the rows to be shown are read.
            full = [h for h in hits if is_full_match(h)]
            near = [h for h in hits if not is_full_match(h)]
            judged: List[Dict[str, Any]] = []
            not_judged = 0
            if state_filter is not None and "devices" in search_params["entity_types"]:
                # The filter justifies a hit, but not one that shares only a
                # word with the question while others hold all of it.
                if any(h.get("_entity_type") == "device" for h in full):
                    near = [h for h in near if h.get("_entity_type") != "device"]
                full, full_judged, full_unread = self._filter_by_state(full, state_filter)
                near, near_judged, near_unread = self._filter_by_state(near, state_filter)
                judged = full_judged + near_judged
                not_judged = full_unread + near_unread

            if top_k is not None:
                shown = (full + near)[:limit]
            else:
                kinds = search_params["entity_types"] if entity_types else []
                shown = _shared_out(full, limit, kinds)
                places = (min(limit, _NEAR_MISS_ROWS) - len(shown) if full
                          else min(limit, _NEAR_MISSES_ALONE))
                shown = shown + _shared_out(near, places, kinds)
            if state_filter is None:
                shown = self._with_live_values(shown)

            # One thing is called exactly what was asked for: return just that,
            # and say what else matched, or "front door" would hide that there
            # is a Front Door Lock. Only for a name that EQUALS the query: any
            # name merely containing it also scores 1.0, so an older ">= 0.95"
            # test made "kitchen" return one of fourteen kitchen devices.
            exact = self._exact_name_matches(shown, query)
            also: List[Dict[str, Any]] = []
            not_shown: Dict[str, int] = {}
            if device_types is None and state_filter is None and len(exact) == 1:
                only = exact[0]
                also = [h for h in full
                        if (h.get("_entity_type"), h.get("id"))
                        != (only.get("_entity_type"), only.get("id"))]
                shown, total = exact, 1
            else:
                # Several share the name, or a filter was given: keep them
                # all, the exact ones first.
                exact_ids = {id(r) for r in exact}
                shown.sort(key=lambda r: id(r) not in exact_ids)
                total = len(full) if len(full) > len(shown) else len(shown)
                if not full:
                    total = max(total, len(near))
                here = _counts([h for h in shown if is_full_match(h)] if full else shown)
                not_shown = {kind: n - here.get(kind, 0)
                             for kind, n in _counts(full or near).items()
                             if n > here.get(kind, 0)}
            search_metadata = {"total_found": total, "total_returned": len(shown),
                               "truncated": total > len(shown)}

            not_read = _counts([h for h in shown if h.get("_not_read_now")])

            # Group results by entity type
            grouped_results = self._group_results_by_type(shown, live_kinds)

            # Log results summary
            device_count = len(grouped_results.get("devices", []))
            variable_count = len(grouped_results.get("variables", []))
            action_count = len(grouped_results.get("actions", []))
            self.debug_log(f"\t✅ Found: {device_count} devices, {variable_count} variables, {action_count} actions")

            # slim by default; full only when explicitly requested
            use_minimal = (detail != "full")

            # Format results
            formatted_results = self.result_formatter.format_search_results(
                grouped_results,
                query,
                minimal_fields=use_minimal,
                search_metadata=search_metadata,
                state_detected=search_params.get("state_detected", False),
                state_filtered=(state_filter is not None
                                and "devices" in search_params["entity_types"]),
                folders=self._folder_names() if grouped_results.get("devices") else {},
                states=list(state_filter or ()),
                searched=search_params["entity_types"],
            )
            if not_shown:
                formatted_results["not_shown"] = not_shown

            if also:
                formatted_results["also_matching"] = {
                    "count": len(also),
                    "first": [{"id": h.get("id"), "name": h.get("name"),
                               "type": h.get("_entity_type")} for h in also[:_ALSO_SHOWN]]}
                formatted_results["summary"] += (
                    f"; the only one called exactly that, {len(also)} more matched "
                    f"(see also_matching)")
            if judged and not formatted_results["results"].get("devices"):
                formatted_results["note"] = (
                    f"{len(judged)} device(s) matched '{query}', and none of them met "
                    f"the state filter.")
            formatted_results.update(filter_report(judged, state_filter or {}))
            if state_filter is not None and any(
                    rows for kind, rows in formatted_results["results"].items()
                    if kind != "devices"):
                formatted_results["state_filter_note"] = (
                    formatted_results.get("state_filter_note", "") +
                    " state_filter narrows devices only; the other kinds here were not "
                    "filtered.").strip()
            if device_types is not None and "devices" not in search_params["entity_types"]:
                formatted_results["device_types_note"] = (
                    "device_types narrows devices only, and entity_types left devices out, "
                    "so it changed nothing.")
            if live_kinds:
                # Read from Indigo for this search, and so never cached.
                formatted_results["read_live"] = live_kinds
            self._say_unread(formatted_results, unreadable, left_out, not_read, not_judged)
            return formatted_results

        except Exception as e:
            return self.handle_exception(e, f"searching for '{query}'")
    
    @staticmethod
    def _say_unread(reply: Dict[str, Any], kinds: List[str], left_out: Dict[str, int],
                    not_read: Dict[str, int], not_judged: int = 0) -> None:
        """Say in a reply what Indigo would not show: whole kinds, single
        objects that were not searched, devices a state filter could not judge,
        and hits shown as the index holds them.
        `unreadable` also keeps the reply out of the cache."""
        said = []
        if kinds:
            said.append(f"Indigo's {', '.join(k.replace('_', ' ') for k in kinds)} could not be "
                        f"read, so they were not searched.")
        for kind, number in left_out.items():
            said.append(f"{count_of(number, kind.rstrip('s').replace('_', ' '))} could not be "
                        f"read and {'was' if number == 1 else 'were'} not searched.")
        if not_judged:
            said.append(f"{count_of(not_judged, 'device')} could not be read, so "
                        f"{'it was' if not_judged == 1 else 'they were'} not judged by the "
                        f"state filter.")
        if said:
            reply.pop("no_match", None)
            reply.pop("note", None)
            said.append("A missing hit there proves nothing.")
        if not_read:
            said.append("A row marked out_of_date could not be read just now: its values are "
                        "from the last time the search index was built.")
        if said:
            reply["unreadable"] = list(dict.fromkeys(
                [*kinds, *left_out, *not_read, *(["devices"] if not_judged else [])]))
            reply["unreadable_note"] = " ".join(said)

    def _folder_names(self) -> Dict[Any, str]:
        """{device folder id: name}; a row goes without when they cannot be read."""
        try:
            names_now = self.data_provider.device_folder_names()
            return names_now if isinstance(names_now, dict) else {}
        except Exception:                                          # noqa: BLE001
            return {}

    def _filter_by_state(self, hits: List[Dict[str, Any]],
                         state_filter: Dict[str, Any]
                         ) -> Tuple[List[Dict[str, Any]], List[Dict[str, Any]], int]:
        """(hits without the devices whose state, read now, fails the filter,
        the devices that were judged, how many could not be read to judge).
        The index's old copy of a state is no ground for a yes or a no. Other
        kinds have no states and stay."""
        live = self._with_live_values(hits)
        devices = [h for h in live if h.get("_entity_type") == "device"]
        if not devices:
            return live, [], 0
        judged = [h for h in devices if not h.get("_not_read_now")]
        passed = {id(h) for h in StateFilter.filter_by_state(judged, state_filter)}
        return ([h for h in live if h.get("_entity_type") != "device" or id(h) in passed],
                judged, len(devices) - len(judged))

    def _with_live_values(self, raw_results: List[Dict[str, Any]]) -> List[Dict[str, Any]]:
        """Replace each hit's indexed data with Indigo's current data, keeping
        the search's own bookkeeping keys. A hit Indigo no longer has (deleted
        since the last rebuild) is dropped rather than reported as present."""
        live: List[Dict[str, Any]] = []
        why = None
        for hit in raw_results:
            kind = hit.get("_entity_type")
            keep = {k: v for k, v in hit.items() if k.startswith("_")}
            try:
                if kind == "device":
                    fresh = self.data_provider.get_device(hit.get("id"))
                    if fresh is None:
                        continue
                    live.append({**fresh, **keep} if isinstance(fresh, dict) else hit)
                elif kind == "variable":
                    fresh = self.data_provider.get_variable(hit.get("id"))
                    if fresh is None:
                        continue
                    live.append({**hit, "value": fresh.get("value", hit.get("value")), **keep}
                                if isinstance(fresh, dict) else hit)
                else:
                    live.append(hit)
            except Exception as exc:                               # noqa: BLE001
                # A failed read keeps the indexed copy, marked, and never loses the hit.
                live.append({**hit, "_not_read_now": True})
                why = why or exc.__cause__ or exc
        if why:
            self.error_log(f"some of what was found could not be read just now: {why!r}")
        return live

    @staticmethod
    def _exact_name_matches(raw_results: List[Dict[str, Any]], query: str) -> List[Dict[str, Any]]:
        """Results whose name equals the query, ignoring case and outer spaces."""
        q = (query or "").strip().lower()
        if not q:
            return []
        return [r for r in raw_results
                if str(r.get("name", "")).strip().lower() == q]

    def _group_results_by_type(self, raw_results: List[Dict[str, Any]],
                               live_kinds: Optional[List[str]] = None) -> Dict[str, List[Dict[str, Any]]]:
        """
        Group search results by entity type.
        
        Args:
            raw_results: Flat list of search results from the entity index
            
        Returns:
            Dictionary with entity types as keys and lists of entities as values
        """
        grouped = {
            "devices": [],
            "variables": [],
            "actions": []
        }
        # The other kinds appear only when they were searched, so a reply to
        # an ordinary search keeps its shape.
        for kind in live_kinds or ():
            grouped[kind] = []
        
        for result in raw_results:
            # Extract entity type from result
            entity_type = result.pop("_entity_type", "")
            
            # Map singular to plural
            if entity_type == "device":
                grouped["devices"].append(result)
            elif entity_type == "variable":
                grouped["variables"].append(result)
            elif entity_type == "action":
                grouped["actions"].append(result)
            elif f"{entity_type}s" in grouped and f"{entity_type}s" in LIVE_KINDS:
                grouped[f"{entity_type}s"].append(result)
            else:
                # Log unknown entity type but don't fail
                self.warning_log(f"Unknown entity type: {entity_type}")
        
        return grouped
    
    def _filter_devices_by_type(self, raw_results: List[Dict[str, Any]], device_types: List[str]) -> List[Dict[str, Any]]:
        """
        Filter device results by device type.
        
        Args:
            raw_results: Raw search results from the entity index
            device_types: List of device types to filter by
            
        Returns:
            Filtered results containing only devices matching the specified types
        """
        filtered_results = []
        device_type_set = set(device_types)
        
        for result in raw_results:
            # Only filter device entities
            if result.get("_entity_type") == "device":
                # Use the classifier to determine the logical device type
                classified_type = DeviceClassifier.classify_device(result)
                if classified_type in device_type_set:
                    filtered_results.append(result)
            else:
                # Keep non-device entities unchanged
                filtered_results.append(result)
        
        return filtered_results
    
