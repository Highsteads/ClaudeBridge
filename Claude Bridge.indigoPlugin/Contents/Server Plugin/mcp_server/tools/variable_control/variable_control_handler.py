"""
Variable control handler for MCP server.
"""

import logging
from typing import Dict, Any, Optional, Union

from typing import TYPE_CHECKING

try:
    import indigo
except ImportError:
    indigo = None

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ...common import folders
from ...common.device_props import shown_variable_value
from ...common.names import whole_id
from ...common.text_safety import short_label
from ...common.timed_commands import add_note
from ..base_handler import BaseToolHandler


def _preview(value: Any, limit: int = 40) -> str:
    """Truncate a value for the event log so a secret stored in a variable
    (tokens, API keys) is not echoed in full into a log that gets shared in
    support posts. The full value is still returned to the caller as normal."""
    s = short_label(value, len(str(value)))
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
            if isinstance(variable_id, str) and whole_id(variable_id, signed=True) is not None:
                variable_id = int(variable_id.strip())
            # Validate variable_id. bool is checked FIRST because it subclasses
            # int, so a stray JSON true/false would otherwise pass as ID 1 or 0
            # and act on whatever variable holds that id.
            if isinstance(variable_id, bool) or not isinstance(variable_id, int):
                self.info_log("❌ Invalid variable_id type")
                return {"error": "variable_id must be an integer", "success": False}

            # Get variable name
            variable_name = self.name_for_log(self.data_provider.get_variable, variable_id)

            # Perform the update
            result = self.data_provider.update_variable(variable_id, value)

            if "error" in result:
                self.info_log(f"❌ {variable_name}: {result['error']}")
            else:
                prev = result.get('previous', '?')
                curr = result.get('current', shown_variable_value(variable_name, value))
                self.info_log(f"📝 {variable_name}: {_preview(prev)} → {_preview(curr)}")

            return result

        except Exception as e:
            return self.handle_exception(e, f"updating variable ID {variable_id}")

    def create(
        self,
        name: str,
        value: str = "",
        folder_id: Any = 0
    ) -> Dict[str, Any]:
        """
        Create a new variable.

        Args:
            name: The variable name (required)
            value: Initial value (default: empty string)
            folder_id: Variable folder, by id or name (default: 0 = top level)

        Returns:
            Dictionary with operation results
        """
        try:
            # Validate name
            if not name or not isinstance(name, str):
                self.info_log("❌ Invalid or missing name")
                return {"error": "name is required and must be a string", "success": False}

            # Before anything is created: a folder of another kind, or one
            # that is not there, left the variable where nobody would look.
            folder_id, why = folders.resolve(indigo.variables, folder_id, "variable",
                                             "nothing was created")
            if why:
                self.info_log(f"❌ {why}")
                return {"error": why, "success": False}

            # Perform the creation
            result = self.data_provider.create_variable(name, value, folder_id)

            if "error" in result:
                self.info_log(f"❌ {short_label(name)}: {result['error']}")
            else:
                var_id = result.get('variable_id', '?')
                # What the reply shows: a list or an object is stored, and so
                # searched for a login, as JSON text.
                shown = _preview(result.get('value', shown_variable_value(name, value)))
                self.info_log(f"✅ Created variable '{short_label(name)}' (ID: {var_id}) = '{shown}'")
                landed = result.get("folder_id")
                if landed is not None and landed != folder_id:
                    add_note(result, f"The variable was created, but Indigo reports it in "
                                     f"folder {landed}, not {folder_id}.")

            return result

        except Exception as e:
            return self.handle_exception(e, f"creating variable '{name}'")