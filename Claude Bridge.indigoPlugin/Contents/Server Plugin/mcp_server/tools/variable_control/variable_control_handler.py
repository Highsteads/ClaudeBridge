"""
Variable control handler for MCP server.
"""

import logging
from typing import Dict, Any, Optional, Union

from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...common.names import as_id
from ..base_handler import BaseToolHandler


def _preview(value: Any, limit: int = 40) -> str:
    """Truncate a value for the event log so a secret stored in a variable
    (tokens, API keys) is not echoed in full into a log that gets shared in
    support posts. The full value is still returned to the caller as normal."""
    s = str(value)
    return s if len(s) <= limit else f"{s[:limit]}…({len(s)} chars)"


class VariableControlHandler(BaseToolHandler):
    """Handler for variable control operations."""
    
    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None
    ):
        """
        Initialize the variable control handler.
        
        Args:
            data_provider: Data provider for variable operations
            logger: Optional logger instance
        """
        super().__init__(tool_name="variable_control", logger=logger)
        self.data_provider = data_provider
    
    def update(self, variable_id: int, value: Union[str, int, float, bool]) -> Dict[str, Any]:
        """
        Update a variable's value.

        Args:
            variable_id: The variable ID
            value: The new value (string, number, or boolean)

        Returns:
            Dictionary with operation results
        """
        try:
            # Coerce a digit-string id to int (the schema advertises anyOf
            # number|string, and MCP clients often send numeric IDs as strings)
            if isinstance(variable_id, str) and as_id(variable_id, signed=True) is not None:
                variable_id = int(variable_id.strip())
            # Validate variable_id. bool is checked FIRST because it subclasses
            # int, so a stray JSON true/false would otherwise pass as ID 1 or 0
            # and act on whatever variable holds that id.
            if isinstance(variable_id, bool) or not isinstance(variable_id, int):
                self.info_log("❌ Invalid variable_id type")
                return {"error": "variable_id must be an integer", "success": False}

            # Get variable name
            variable = self.data_provider.get_variable(variable_id)
            variable_name = variable.get('name', f'ID {variable_id}') if variable else f'ID {variable_id}'

            # Perform the update
            result = self.data_provider.update_variable(variable_id, value)

            if "error" in result:
                self.info_log(f"❌ {variable_name}: {result['error']}")
            else:
                prev = result.get('previous', '?')
                curr = result.get('current', value)
                self.info_log(f"📝 {variable_name}: {_preview(prev)} → {_preview(curr)}")

            return result

        except Exception as e:
            return self.handle_exception(e, f"updating variable ID {variable_id}")

    def create(
        self,
        name: str,
        value: str = "",
        folder_id: int = 0
    ) -> Dict[str, Any]:
        """
        Create a new variable.

        Args:
            name: The variable name (required)
            value: Initial value (default: empty string)
            folder_id: Folder ID for organization (default: 0 = root)

        Returns:
            Dictionary with operation results
        """
        try:
            # Validate name
            if not name or not isinstance(name, str):
                self.info_log("❌ Invalid or missing name")
                return {"error": "name is required and must be a string", "success": False}

            # Coerce a digit-string folder_id to int (schema declares number,
            # but clients may send it as a string)
            if isinstance(folder_id, str) and as_id(folder_id, signed=True) is not None:
                folder_id = int(folder_id.strip())
            # Validate folder_id
            if not isinstance(folder_id, int):
                self.info_log("❌ Invalid folder_id type")
                return {"error": "folder_id must be an integer", "success": False}

            # Perform the creation
            result = self.data_provider.create_variable(name, value, folder_id)

            if "error" in result:
                self.info_log(f"❌ {name}: {result['error']}")
            else:
                var_id = result.get('variable_id', '?')
                self.info_log(f"✅ Created variable '{name}' (ID: {var_id}) = '{_preview(value)}'")

            return result

        except Exception as e:
            return self.handle_exception(e, f"creating variable '{name}'")