"""
Get devices by type handler for retrieving all devices of a specific type.
"""

import logging
from typing import Dict, Any, Optional

from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...common.indigo_device_types import IndigoDeviceType, DeviceClassifier, DeviceTypeResolver
from ...common.device_rows import slim_rows
from ...common.walk import Rows, unreadable_in
from ..base_handler import BaseToolHandler


class GetDevicesByTypeHandler(BaseToolHandler):
    """Handler for retrieving all devices of a specific type."""
    
    def __init__(
        self, 
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None
    ):
        """
        Initialize the get devices by type handler.
        
        Args:
            data_provider: Data provider for accessing entity data
            logger: Optional logger instance
        """
        super().__init__(tool_name="get_devices_by_type", logger=logger)
        self.data_provider = data_provider
    
    def get_devices(self, device_type: str, limit: int = 200,
                    detail: str = "slim") -> Dict[str, Any]:
        """
        Get all devices of a specific type.

        Args:
            device_type: The device type to filter by (dimmer, relay, sensor, etc.)
            limit: Max devices to return (default 200) — bounds the response size
                   on a large estate. Excess is reported via 'truncated'.
            detail: "slim" (default) returns the same short rows as the other
                   listings; "full" returns every property, as it always did
                   before 3.0.1 — a whole-estate dump of every plugin's props.

        Returns:
            Dictionary with list of devices and metadata
        """
        try:
            # Resolve device type using alias system
            resolved_device_type = DeviceTypeResolver.resolve_device_type(device_type)
            if not resolved_device_type:
                # Generate helpful error message with suggestions
                error_parts = [f"Invalid device type: {device_type}"]
                error_parts.append(f"Valid types: {IndigoDeviceType.get_all_types()}")

                # Add suggestions
                suggestions = DeviceTypeResolver.get_suggestions_for_invalid_type(device_type)
                if suggestions:
                    error_parts.append(f"Did you mean: {', '.join(suggestions)}")

                return {
                    "error": " | ".join(error_parts),
                    "success": False
                }

            # Use the resolved device type
            device_type = resolved_device_type

            # Get all devices
            all_devices = self.data_provider.get_all_devices_unfiltered()

            # Filter by device type using the new classifier
            filtered_devices = DeviceClassifier.filter_devices_by_type(all_devices, device_type)

            # Sort by name for consistent output
            filtered_devices = list(filtered_devices)
            filtered_devices.sort(key=lambda d: d.get("name", "").lower())

            # Bound the response size on a big estate.
            try:
                limit = max(1, int(limit))
            except (TypeError, ValueError):
                limit = 200
            total_matched = len(filtered_devices)
            truncated = total_matched > limit
            if truncated:
                filtered_devices = filtered_devices[:limit]
            if detail != "full":
                filtered_devices = slim_rows(filtered_devices)

            self.info_log(f"💡 Found {total_matched} '{device_type}' devices"
                          + (f" (returning first {limit})" if truncated else ""))

            return {
                "device_type": device_type,
                "count": len(filtered_devices),
                "total_matched": total_matched,
                "truncated": truncated,
                "limit": limit,
                "detail": "full" if detail == "full" else "slim",
                "devices": Rows(filtered_devices, unreadable_in(all_devices)),
                "success": True
            }
            
        except Exception as e:
            return self.handle_exception(e, f"retrieving devices of type '{device_type}'")