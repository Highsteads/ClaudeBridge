"""
Base handler class for MCP server tools with standardized logging and common functionality.
"""

import logging
from typing import Any, Callable, Optional

from ..common.refusals import CallerError, failure_reply, interface_refusal
from ..common.text_safety import MAX_FAULT_CHARS, MAX_LINE_CHARS, short_label

__all__ = ["BaseToolHandler", "CallerError", "interface_refusal"]


class BaseToolHandler:
    """Base class for all MCP tool handlers with standardized logging."""

    # handle_exception contexts whose Indigo call was measured to send nothing
    # when its interface is turned off (see interface_refusal). Empty here; a
    # handler names its own measured methods.
    SENT_NOTHING_MEASURED: frozenset = frozenset()

    def __init__(
        self,
        tool_name: str,
        logger: Optional[logging.Logger] = None
    ):
        """
        Initialize the base tool handler.
        
        Args:
            tool_name: Name of the tool (used for logging)
            logger: Optional logger instance
        """
        self.tool_name = tool_name
        if logger is not None:
            self.logger = logger
        else:
            # Fall back to the shared 'Plugin' logger, but make the missing
            # wiring visible — a handler built without the plugin's configured
            # logger won't carry its timestamp/format filter.
            self.logger = logging.getLogger("Plugin")
            self.logger.warning(
                f"[{tool_name}] constructed without a logger — using the shared "
                f"'Plugin' logger (timestamp formatting may differ)"
            )
    
    def _line(self, message: str, limit: int = MAX_LINE_CHARS) -> str:
        """One log line, however long the names and values a caller sent."""
        return f"[{self.tool_name}]: {short_label(message, limit)}"

    def info_log(self, message: str) -> None:
        """
        Log an info message with standardized format.
        
        Args:
            message: The message to log
        """
        self.logger.info(self._line(message))
    
    def debug_log(self, message: str) -> None:
        """
        Log a debug message with standardized format.

        Args:
            message: The message to log
        """
        self.logger.debug(self._line(message))
    
    def warning_log(self, message: str) -> None:
        """
        Log a warning message with standardized format.
        
        Args:
            message: The message to log
        """
        self.logger.warning(self._line(message))
    
    def error_log(self, message: str) -> None:
        """
        Log an error message with standardized format.
        
        Args:
            message: The message to log
        """
        self.logger.error(self._line(message, MAX_FAULT_CHARS))
    
    @staticmethod
    def name_for_log(read: Callable[[Any], Optional[dict]], object_id: Any) -> str:
        """The name of what a command acts on, for its log line and its reply,
        by `read` (the data provider's get_device and its fellows), or "ID n".
        A name that cannot be read is no reason to leave a lamp on or a group
        not run: the command itself says what went wrong."""
        try:
            return (read(object_id) or {}).get("name") or f"ID {object_id}"
        except Exception:                                          # noqa: BLE001
            return f"ID {object_id}"

    def handle_exception(self, e: Exception, context: str = "") -> dict:
        """
        Handle exceptions with standardized error reporting.
        
        Args:
            e: The exception that occurred
            context: Additional context about when the error occurred
            
        Returns:
            Dictionary with error information
        """
        where = f"{self.tool_name} ({context})" if context else self.tool_name
        reply = failure_reply(e, self.logger, where,
                              sent_nothing=context in self.SENT_NOTHING_MEASURED)
        return {**reply, "tool": self.tool_name, "context": context}
    
    def log_incoming_request(self, operation: str, params: dict = None) -> None:
        """
        Log an incoming tool request (concise).

        Args:
            operation: The operation being performed
            params: Optional parameters for the request (not logged for brevity)
        """
        # Concise logging - parameters will be shown in outcome if needed
        pass
    
    def log_delete(self, tool: str, reply: dict) -> None:
        """A delete's one line in the log: a warning, but not a failure, when
        what was deleted was not seen to go."""
        if reply["confirmed"]:
            self.log_tool_outcome(tool, True, reply["message"])
        else:
            self.logger.warning(self._line(f"{tool}: {reply['message']}"))

    def log_tool_outcome(self, operation: str, success: bool, details: str = "", count: int = None,
                         query_info: dict = None, level: Optional[int] = None) -> None:
        """
        Log the outcome of a tool operation with enhanced context and emojis.

        Levels (3.0.2), following the house rule that INFO says what changed
        and an Error means something is wrong with the plugin:
          * success -> DEBUG. A read changed nothing, and a command's effect is
            logged by Indigo itself ("sent ... on").
          * failure -> WARNING. Most failures are a caller asking for something
            that cannot be done (unknown id, bad argument). They used to be red
            Errors, and Log_Error_Watch triaged 32 of them as faults.
          * `level` overrides both, e.g. DEBUG for a caller's own code raising
            inside execute_indigo_python. Genuine faults still reach ERROR
            through handle_exception().

        Args:
            operation: The operation that was performed
            success: Whether the operation succeeded
            details: Optional additional details about the outcome
            count: Optional count of items returned/affected
            query_info: Optional dictionary with query context (filters, types, etc.)
            level: Optional logging level to use instead of the default
        """
        status = "completed successfully" if success else "failed"
        
        # Add emoji based on operation type
        emoji = self._get_operation_emoji(operation)
        message = f"{operation} {status}"
        
        if count is not None:
            message += f" - {count} item{'s' if count != 1 else ''}"
        
        # Add query specifics if provided
        if query_info:
            query_details = self._format_query_info(query_info)
            if query_details:
                message += f" ({query_details})"
        
        if details:
            message += f" - {details}"
        
        # Add emoji at the end for visual appeal
        if emoji:
            message = f"{emoji} {message}"
        
        if level is None:
            level = logging.DEBUG if success else logging.WARNING
        self.logger.log(level, self._line(message))
    
    def _get_operation_emoji(self, operation: str) -> str:
        """
        Get an appropriate emoji for the operation type.
        
        Args:
            operation: The operation name
            
        Returns:
            Emoji string or empty string if no match
        """
        emoji_map = {
            # Device operations
            "list_devices": "💡",
            "turn_on": "🟢", 
            "turn_off": "🔴",
            "set_brightness": "🔆",
            
            # Variable operations  
            "list_variables": "📊",
            "update": "📝",
            
            # Action operations
            "list_action_groups": "🎬",
            "execute": "▶️",
            
            # Search operations
            "search": "🔍",
            "search_devices": "🔍",
            "search_variables": "🔍", 
            "search_actions": "🔍",
        }
        
        return emoji_map.get(operation, "")
    
    def _format_query_info(self, query_info: dict) -> str:
        """
        Format query information for logging with appropriate emojis.
        
        Args:
            query_info: Dictionary containing query context
            
        Returns:
            Formatted string with query details
        """
        if not query_info:
            return ""
        
        parts = []
        
        # Handle state filters
        if "state_filter" in query_info and query_info["state_filter"]:
            state_filter = query_info["state_filter"]
            if isinstance(state_filter, dict):
                state_parts = []
                for key, value in state_filter.items():
                    if key == "onState":
                        emoji = "🟢" if value else "🔴"
                        state_parts.append(f"{emoji} {key}={value}")
                    elif "brightness" in key.lower():
                        state_parts.append(f"🔆 {key}={value}")
                    elif "temperature" in key.lower():
                        state_parts.append(f"🌡️ {key}={value}")
                    else:
                        state_parts.append(f"{key}={value}")
                
                if state_parts:
                    parts.append(f"states: {', '.join(state_parts)}")
        
        # Handle device types
        if "device_types" in query_info and query_info["device_types"]:
            device_types = query_info["device_types"]
            type_parts = []
            
            for device_type in device_types:
                emoji = self._get_device_type_emoji(device_type)
                if emoji:
                    type_parts.append(f"{emoji} {device_type}")
                else:
                    type_parts.append(device_type)
            
            if type_parts:
                parts.append(f"types: {', '.join(type_parts)}")
        
        # Handle search query
        if "search_query" in query_info and query_info["search_query"]:
            parts.append(f"query: '{query_info['search_query']}'")
        
        return ", ".join(parts)
    
    def _get_device_type_emoji(self, device_type: str) -> str:
        """
        Get an emoji for a device type.
        
        Args:
            device_type: The device type name
            
        Returns:
            Emoji string or empty string if no match
        """
        type_emoji_map = {
            "dimmer": "💡",
            "relay": "🔌", 
            "sensor": "📡",
            "thermostat": "🌡️",
            "sprinkler": "💧",
            "io": "🔗",
            "multiio": "🔗",
            "speedcontrol": "⚙️",
            "device": "📱",
        }
        
        return type_emoji_map.get(device_type, "")
