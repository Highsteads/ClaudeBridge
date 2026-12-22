"""
Result formatter for search results.
"""

from typing import Dict, Any, Iterable, List, Optional, Sequence
from ...common.device_props import MASK, VARIABLE_HIDDEN
from ...common.device_rows import search_row


# A score at or above this means the name, description or device type matches
# what was asked (see EntityIndex._score); below it, only some words do.
STRONG_MATCH = 0.6


def is_full_match(hit: Dict[str, Any]) -> bool:
    """Whether an index hit holds everything that was asked for. A name that
    only looks alike does not, whatever its score."""
    return ((hit.get("_similarity_score") or 0) >= STRONG_MATCH
            and hit.get("_match_kind") != "fuzzy")


# For each kind a search can look among: the tool that lists them all, and the
# one that takes an id.
_KINDS = {"devices": ("list_devices", "get_device_by_id"),
          "variables": ("list_variables", "get_variable_by_id"),
          "actions": ("list_action_groups", "get_automation"),
          "triggers": ("list_triggers", "get_automation"),
          "schedules": ("list_schedules", "get_automation"),
          "control_pages": ("control_pages", "control_pages")}
_BY_DEFAULT = ("devices", "variables", "actions")


def _where_searched(query: str, kinds: Sequence[str]) -> str:
    """What a search of these kinds looked at, and where to look for what it
    does not."""
    tools = [_KINDS[kind] for kind in kinds if kind in _KINDS]
    if "devices" in kinds:
        text = ("Names, descriptions, kinds of device and device folders were searched. "
                "list_devices takes a folder, a plugin, part of a name or a state.")
    else:
        text = (f"Only names and descriptions were searched. To see them all: "
                f"{', '.join(lists for lists, _ in tools)}.")
    if query.strip().lstrip("-").isdigit():
        by_id = dict.fromkeys(takes_id for _, takes_id in tools)
        text += f" An id is not searched for: use {' or '.join(by_id)}."
    return text


class ResultFormatter:
    """Formats search results for different output requirements."""
    
    def format_search_results(
        self, 
        results: Dict[str, List[Dict]], 
        query: str,
        minimal_fields: bool = False,
        search_metadata: Optional[Dict[str, Any]] = None,
        state_detected: bool = False,
        state_filtered: bool = False,
        folders: Optional[Dict[Any, str]] = None,
        states: Iterable[str] = (),
        searched: Sequence[str] = _BY_DEFAULT
    ) -> Dict[str, Any]:
        """
        Format search results for output.
        
        Args:
            results: Raw search results from the entity index
            query: Original search query
            minimal_fields: Whether to use minimal fields for devices
            search_metadata: Metadata from the entity index search
            state_filtered: Whether the devices here passed a state filter
            folders: {device folder id: name}, for the short rows
            states: State names a filter used, shown in the short rows
            searched: The kinds that were looked among, as the index names them
            
        Returns:
            Formatted results dictionary
        """
        # Count total results
        total_count = sum(len(entities) for entities in results.values())
        
        # Create summary with metadata information
        summary = self._create_summary(results, total_count, minimal_fields, search_metadata, state_detected)
        
        # Format individual results
        formatted = {
            "query": query,
            "summary": summary,
            "total_count": total_count,
            "results": {}
        }
        
        # Add state query suggestion if appropriate
        if state_detected and search_metadata and search_metadata.get("truncated", False):
            formatted["suggestion"] = "State-based query detected with truncated results. Consider using list_devices(state_filter={...}) for complete state information."
        
        # Add results for each entity type
        for entity_type, entities in results.items():
            formatted["results"][entity_type] = self._format_entity_list(
                entity_type, entities, minimal_fields, folders or {}, states)

        # Honest "not found" (3.12.0). A hit scoring under STRONG_MATCH shares
        # only some of the query's words: "kitchen lamp" finds every kitchen
        # device at 0.25. A name that only looks like the query ('Bedroom 3
        # Lamp' for 'Bedroom 2 Lamp' scores 0.93) is a near miss too, whatever
        # its score. When near misses are all there is, say so rather than
        # present the best of them as the answer. A state filter changes the
        # wording only: what passed it still shares no more than a word.
        # A state WORD in the query applies no filter, so it changes nothing.
        strong = 0
        for entries in formatted["results"].values():
            for entry in entries:
                if entry.pop("_fuzzy", False) \
                        or (entry.get("relevance_score") or 0) < STRONG_MATCH:
                    entry["partial_match"] = True
                else:
                    strong += 1
        if strong == 0:
            formatted["no_match"] = True
            if not total_count:
                said = f"Nothing matched '{query}'" + (
                    " and met the state filter." if state_filtered else ".")
            elif state_filtered:
                said = (f"Nothing that met the state filter is named or described as "
                        f"'{query}'. These share only some of its words, so they are near "
                        f"misses, not answers. Check with the user before acting on one.")
            else:
                said = (f"Nothing is named or described as '{query}'. These share only some "
                        f"of its words, so they are near misses, not answers. Check with the "
                        f"user before acting on one.")
            formatted["note"] = f"{said} {_where_searched(query, searched)}"

        return formatted
    
    def _create_summary(
        self, 
        results: Dict[str, List[Dict]], 
        total_count: int, 
        minimal_fields: bool = False,
        search_metadata: Optional[Dict[str, Any]] = None,
        state_detected: bool = False
    ) -> str:
        """Create a summary text for the search results."""
        summary = []
        for entity_type, entities in results.items():
            if entities:
                summary.append(f"{len(entities)} {entity_type}")

        # Base summary
        if search_metadata and search_metadata.get("truncated", False):
            # Results were truncated by top_k
            total_found = search_metadata.get("total_found", total_count)
            summary_text = f"Found {total_found} entities (showing top {total_count}"
            if minimal_fields:
                summary_text += " with minimal fields"
            summary_text += " - use more specific query for additional results)"
        else:
            # All results shown
            summary_text = f"Found {total_count} entities"
            if minimal_fields:
                summary_text += " (minimal fields)"

        if summary:
            summary_text += f" ({', '.join(summary)})"

        return summary_text
    
    def _format_entity_list(self, entity_type: str, entities: List[Dict],
                            minimal_fields: bool = False,
                            folders: Optional[Dict[Any, str]] = None,
                            states: Iterable[str] = ()) -> List[Dict[str, Any]]:
        """Format a list of entities for a specific type."""
        formatted_entities = []
        
        for entity in entities:
            # Extract similarity score
            score = entity.pop("_similarity_score", 0.0)
            kind = entity.pop("_match_kind", None)
            how = entity.pop("_matched_as", None)
            stale = entity.pop("_not_read_now", False)
            
            # Create base formatted entry
            formatted_entry = {
                "id": entity.get("id"),
                "name": entity.get("name", "Unknown"),
                "relevance_score": round(score, 3)
            }
            
            # Add type-specific fields
            if entity_type == "devices":
                formatted_entry.update(self._format_device_fields(
                    entity, minimal_fields, folders or {}, states))
            elif entity_type == "variables":
                formatted_entry.update(self._format_variable_fields(entity))
            elif entity_type == "actions":
                formatted_entry.update(self._format_action_fields(entity))
            elif entity_type in ("triggers", "schedules", "control_pages"):
                formatted_entry.update(self._format_automation_fields(entity))
            
            if how:
                formatted_entry["matched_as"] = how
            if stale:
                formatted_entry["out_of_date"] = True
            if kind == "fuzzy":
                formatted_entry["_fuzzy"] = True
            formatted_entities.append(formatted_entry)
        
        return formatted_entities
    
    def _format_device_fields(self, device: Dict[str, Any], minimal_fields: bool,
                              folders: Dict[Any, str],
                              states: Iterable[str]) -> Dict[str, Any]:
        """Format device-specific fields - return all or minimal properties except internal ones."""
        if minimal_fields:
            return search_row(device, folders.get(device.get("folderId")), states)
        else:
            # Return all device properties except internal ones (starting with _)
            return {k: v for k, v in device.items() if not k.startswith('_')}
    
    def _format_variable_fields(self, variable: Dict[str, Any]) -> Dict[str, Any]:
        """Format variable-specific fields. A hidden value says how to see it:
        an empty-looking answer would be taken for the variable's own."""
        value = variable.get("value", "")
        out = {
            "value": value,
            "folder_id": variable.get("folderId", 0),
            "read_only": variable.get("readOnly", False)
        }
        if MASK in str(value):
            out["masked_note"] = VARIABLE_HIDDEN
        return out
    
    @staticmethod
    def _format_automation_fields(row: Dict[str, Any]) -> Dict[str, Any]:
        """A trigger, schedule or control page: its folder and description,
        plus whatever else automation_rows read (enabled, trigger type, next
        run), under snake_case names."""
        out = {"folder_id": row.get("folderId", 0),
               "description": row.get("description", "")}
        for key, name in (("enabled", "enabled"), ("trigger_type", "trigger_type"),
                          ("pluginId", "plugin_id"), ("pluginTypeId", "plugin_type_id"),
                          ("next_execution", "next_execution")):
            if key in row and row[key] is not None:
                out[name] = row[key]
        return out

    def _format_action_fields(self, action: Dict[str, Any]) -> Dict[str, Any]:
        """Format action-specific fields."""
        return {
            "folder_id": action.get("folderId", 0),
            "description": action.get("description", "")
        }