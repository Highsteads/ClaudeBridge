"""
Action control handler for MCP server.
"""

import logging
from typing import Dict, Any, Optional, Union

try:
    import indigo
except ImportError:
    pass

from typing import TYPE_CHECKING

if TYPE_CHECKING:   # type hint only — importing it here would be circular
    from ...adapters.indigo_data_provider import IndigoDataProvider
from ..base_handler import BaseToolHandler
from ...common import names
from ...common.outcome import succeeded


class ActionControlHandler(BaseToolHandler):
    """Handler for action group control operations."""
    
    def __init__(
        self,
        data_provider: "IndigoDataProvider",
        logger: Optional[logging.Logger] = None
    ):
        """
        Initialize the action control handler.
        
        Args:
            data_provider: Data provider for action operations
            logger: Optional logger instance
        """
        super().__init__(tool_name="action_control", logger=logger)
        self.data_provider = data_provider
    
    def execute(self, action_group_id: Union[int, str]) -> Dict[str, Any]:
        """
        Ask Indigo to run an action group, given by id or exact name.

        Indigo says nothing about what the group's steps did, so the reply
        claims only that the group was asked to run.
        """
        try:
            group, why = names.resolve(indigo.actionGroups, action_group_id, "action group")
            if group is None:
                self.info_log(f"❌ {why}")
                return {"success": False, "error": why}
            result = self.data_provider.execute_action_group(group.id)
            if not succeeded(result):
                self.info_log(f"❌ {group.name}: {result.get('error', 'unknown error')}")
                return result
            self.info_log(f"▶️ {group.name}")
            return {"success": True, "action_group_id": group.id, "name": group.name,
                    "message": (f"Action group '{group.name}' (ID {group.id}) was asked to run. "
                                f"What it does was not checked: read the devices it acts on to "
                                f"see the result.")}

        except Exception as e:
            return self.handle_exception(e, f"executing action group ID {action_group_id}")
