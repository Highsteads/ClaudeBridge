"""
Shared handlers for listing Indigo entities.
Used by both MCP tools and resources for consistent behavior.
"""

import logging
from typing import Any, Callable, Dict, List, Optional, Tuple

from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ..adapters.indigo_data_provider import IndigoDataProvider
from ..common import device_fields, names
from ..common import folders as folder_names
from ..common.device_rows import slim_rows
from ..common.state_filter import StateFilter, filter_report
from ..common.indigo_device_types import DeviceClassifier
from ..common.walk import ReadFailed, Rows, unreadable_in
from ..tools.base_handler import BaseToolHandler
from ..tools.plugin_control.plugin_scanner import find_plugin


class ListHandlers(BaseToolHandler):
    """Shared handlers for listing entities."""
    
    def __init__(
        self, 
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None
    ):
        """
        Initialize the list handlers.
        
        Args:
            data_provider: Data provider for accessing entity data
            logger: Optional logger instance
        """
        super().__init__(tool_name="list_handlers", logger=logger)
        self.data_provider = data_provider
    
    def list_all_devices(
        self, 
        state_filter: Optional[Dict[str, Any]] = None,
        device_types: Optional[List[str]] = None
    ) -> List[Dict[str, Any]]:
        """
        Get all devices, optionally filtered by state and/or type.
        
        Args:
            state_filter: Optional state conditions to filter by
            device_types: Optional list of device types to filter by
            
        Returns:
            List of device dictionaries
        """
        try:
            # Get all devices
            devices = self.data_provider.get_all_devices()
            unreadable = unreadable_in(devices)
            
            # Apply device type filtering if specified
            if device_types:
                filtered_devices = []
                device_type_set = set(device_types)
                
                for device in devices:
                    classified_type = DeviceClassifier.classify_device(device)
                    if classified_type in device_type_set:
                        filtered_devices.append(device)
                
                devices = filtered_devices
            
            # Apply state filtering if specified
            if state_filter:
                devices = StateFilter.filter_by_state(devices, state_filter)
                self.debug_log(f"Filtered to {len(devices)} devices by state conditions: {state_filter}")
            
            # Create query info for logging
            query_info = {}
            if state_filter:
                query_info["state_filter"] = state_filter
            if device_types:
                query_info["device_types"] = device_types
            
            self.log_tool_outcome("list_devices", True, count=len(devices), query_info=query_info)
            return Rows(devices, unreadable)
            
        except Exception as e:
            self.error_log(f"Error listing devices: {e}")
            raise
    
    def list_all_variables(self) -> List[Dict[str, Any]]:
        """
        Get all variables.
        
        Returns:
            List of variable dictionaries
        """
        try:
            variables = self.data_provider.get_all_variables()
            self.log_tool_outcome("list_variables", True, count=len(variables), query_info={})
            return variables
            
        except Exception as e:
            self.error_log(f"Error listing variables: {e}")
            raise
    
    def list_all_action_groups(self) -> List[Dict[str, Any]]:
        """
        Get all action groups.
        
        Returns:
            List of action group dictionaries
        """
        try:
            actions = self.data_provider.get_all_actions()
            self.log_tool_outcome("list_action_groups", True, count=len(actions), query_info={})
            return actions
            
        except Exception as e:
            self.error_log(f"Error listing action groups: {e}")
            raise
    
    def get_devices_by_state(
        self,
        state_conditions: Dict[str, Any],
        device_types: Optional[List[str]] = None
    ) -> Dict[str, Any]:
        """
        Get devices matching specific state conditions.
        
        Args:
            state_conditions: State requirements using Indigo state names
            device_types: Optional list of device types to filter
            
        Returns:
            Dictionary with matching devices and summary
        """
        try:
            # Use full (unfiltered) device data so state properties are available for matching
            all_devices = self.data_provider.get_all_devices_unfiltered()
            unreadable = unreadable_in(all_devices)

            # Apply device type filtering if specified
            if device_types:
                type_set = set(device_types)
                all_devices = [d for d in all_devices if DeviceClassifier.classify_device(d) in type_set]

            # Filter by state using full data, then return slim rows
            devices = StateFilter.filter_by_state(all_devices, state_conditions)
            devices = Rows(slim_rows(devices), unreadable)
            
            # Create summary
            summary = f"Found {len(devices)} devices matching state conditions"
            if device_types:
                summary += f" (types: {', '.join(device_types)})"
            
            return {
                "devices": devices,
                "count": len(devices),
                "state_conditions": state_conditions,
                "device_types": device_types,
                "summary": summary,
                **filter_report(all_devices, state_conditions),
            }
            
        except Exception as e:
            self.logger.error(f"Error getting devices by state: {e}")
            raise

    def resolve_device_folder(self, folder: Any):
        """A device folder given by id or name -> (folder_id, None) or (None, error).

        A name matches exactly first, then ignoring case; digits that are no
        folder's id are tried as a name too. An unknown folder is
        an error naming the folders that do exist, never an empty list — an
        empty list would read as "that folder holds no devices".
        """
        try:
            folders = self.data_provider.get_device_folders()
        except Exception as exc:                                   # noqa: BLE001
            self.logger.error(f"Error reading the device folders: {exc}")
            return None, (f"The device folders could not be read from Indigo "
                          f"({type(exc).__name__}), so '{folder}' was not looked up. Try again.")
        text = str(folder).strip()
        if text in ("0", "0.0"):
            return 0, None                                 # the top level
        found = names.find_folder(folders, folder, "device folder")
        if found.obj is not None:
            return found.obj["id"], None
        if found.several:
            return None, found.why
        return None, f"No device folder '{text}'. {folder_names.listing(folders, 'device')}"

    @staticmethod
    def resolve_plugin(devices: List[Dict[str, Any]], wanted: str,
                       installed: Callable[[], List[Dict[str, Any]]]) -> Tuple[Optional[str], str]:
        """The bundle id a plugin_id argument means: (id, "") or (None, why).

        The id of a plugin that owns a device is taken as it stands. Anything
        else is looked up as every plugin tool does (find_plugin) among the
        installed plugins and the ones only a device still names."""
        owners = {str(d.get("pluginId") or "") for d in devices} - {""}
        if wanted in owners:
            return wanted, ""
        try:
            plugins = list(installed())
        except Exception as exc:                                   # noqa: BLE001
            return None, (f"No device belongs to '{wanted}', and the installed plugins could "
                          f"not be read to look it up as a name ({type(exc).__name__}). Give "
                          f"the bundle id.")
        known = {p.get("id") for p in plugins}
        plugins += [{"id": owner, "name": owner, "path": ""}
                    for owner in sorted(owners - known)]
        entry, why = find_plugin(plugins, wanted)
        return (entry["id"], "") if entry else (None, why)

    def read_ids(self, ids: List[int]) -> Tuple[Rows, List[int], List[int]]:
        """(devices, ids Indigo has no device for, ids that could not be read)."""
        rows, missing, failed, why = Rows(), [], [], None
        for device_id in ids:
            try:
                device = self.data_provider.get_device(device_id)
            except ReadFailed as exc:
                failed.append(device_id)
                why = why or exc.__cause__
                continue
            if device is None:
                missing.append(device_id)
            else:
                rows.append(device)
        if failed:
            self.logger.error(f"{len(failed)} of the {len(ids)} devices asked for by id "
                              f"could not be read: {why!r}")
        rows.unreadable = len(failed)
        return rows, missing, failed

    def list_devices_filtered(
        self,
        device_types: Optional[List[str]] = None,
        state_filter: Optional[Dict[str, Any]] = None,
        plugin_id: Optional[str] = None,
        folder_id: Optional[int] = None,
        fields: Optional[List[str]] = None,
        limit: int = 200,
        ids: Optional[List[int]] = None,
        name_contains: Optional[str] = None,
        installed: Callable[[], List[Dict[str, Any]]] = list,
    ) -> Dict[str, Any]:
        """Devices narrowed by any mix of id, name, type, owning plugin, folder
        and state, sorted by name, as slim rows or just the fields asked for.
        `installed` lists the installed plugins, for a plugin given by name."""
        result: Dict[str, Any] = {}
        if ids is not None:
            devices, missing_ids, failed = self.read_ids(ids)
            result["not_found"] = missing_ids
            if failed:
                result["could_not_read"] = failed
        else:
            devices = self.data_provider.get_all_devices_unfiltered()
        unreadable = unreadable_in(devices)
        if plugin_id is not None:
            found, why = self.resolve_plugin(devices, plugin_id, installed)
            if found is None:
                return {"success": False, "error": why}
            result["plugin_id"] = found
            devices = [d for d in devices if (d.get("pluginId") or "") == found]
        if device_types:
            type_set = set(device_types)
            result["device_types"] = device_types
            devices = [d for d in devices if DeviceClassifier.classify_device(d) in type_set]
        if folder_id is not None:
            devices = [d for d in devices if d.get("folderId") == folder_id]
        if name_contains is not None:
            part = name_contains.casefold()
            devices = [d for d in devices if part in str(d.get("name") or "").casefold()]
        if state_filter:
            result.update(filter_report(devices, state_filter))
            devices = StateFilter.filter_by_state(devices, state_filter)
        devices = sorted(devices, key=lambda d: str(d.get("name", "")).lower())

        total = len(devices)
        devices = devices[:limit]
        if fields:
            folders = None
            if "folder" in fields:
                folders = self.folder_names()
            rows, missing = device_fields.pick(devices, fields, folders)
            if missing and rows:
                result["fields_not_found"] = missing
                result["note"] = device_fields.not_found_note(missing)
        else:
            rows = slim_rows(devices)
        if not rows:
            result["note"] = "No device matched."
        result["devices"] = Rows(rows, unreadable)
        result.update(count=len(rows), total_matched=total,
                      truncated=total > limit, limit=limit)
        return result

    def folder_names(self) -> Optional[Dict[int, str]]:
        """{device folder id: name}, or None when they could not be read."""
        try:
            return {f["id"]: f["name"] for f in self.data_provider.get_device_folders()}
        except Exception as exc:                                   # noqa: BLE001
            self.logger.error(f"Error reading the device folders: {exc}")
            return None

    def list_variable_folders(self) -> Dict[str, Any]:
        """
        Get all variable folders.

        Returns:
            Dictionary with folder list and count
        """
        try:
            # Get all variable folders
            folders = self.data_provider.get_variable_folders()

            # Create summary
            summary = f"Found {len(folders)} variable folders"

            return {
                "folders": folders,
                "count": len(folders),
                "summary": summary
            }

        except Exception as e:                                     # noqa: BLE001
            self.logger.error(f"Error listing variable folders: {e}")
            return {"success": False,
                    "error": (f"The variable folders could not be read from Indigo "
                              f"({type(e).__name__}). Try again.")}
