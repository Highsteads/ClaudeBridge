#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    history_reads.py
# Description: The SQL Logger reads made for one answer about what switched a
#              device: its own history and that of up to a dozen devices its
#              triggers watch. They share one time budget, because the web
#              server waits for the whole answer, and nothing is read twice.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import time
from typing import Any, Callable, Dict, List, Optional, Tuple

SECONDS = 6.0            # for every read of one answer together
_TOO_LITTLE = 0.05       # less than this left is none

OUT_OF_TIME = {"success": False, "ran_out_of_time": True,
               "error": "The time allowed for reading history ran out."}


class HistoryReads:
    """One answer's reads. Each may take half of what is left, so a slow one
    cannot use up the time of all the others."""

    def __init__(self, reader: Callable[..., Dict[str, Any]], seconds: float = SECONDS,
                 variables: Optional[Callable[..., Dict[str, Any]]] = None):
        self._reader = reader            # (device_id, hours, columns, seconds) -> reply
        self._variables = variables      # (variable_id, hours, seconds) -> reply
        self._seconds = seconds
        self._until: Optional[float] = None
        self._kept: Dict[Tuple[Any, ...], Dict[str, Any]] = {}

    def read(self, device_id: int, hours: int, columns: List[str]) -> Dict[str, Any]:
        """The reader's reply, or a refusal of the same shape."""
        key = (device_id, hours, tuple(columns))
        if key not in self._kept:
            self._kept[key] = self._read(device_id, hours, columns)
        return self._kept[key]

    def read_variable(self, variable_id: int, hours: int) -> Dict[str, Any]:
        """The same for a variable. Each row holds its "value"."""
        key = ("variable", variable_id, hours)
        if key not in self._kept:
            self._kept[key] = self._within(self._variables, variable_id, hours)
        return self._kept[key]

    def _read(self, device_id: int, hours: int, columns: List[str]) -> Dict[str, Any]:
        return self._within(self._reader, device_id, hours, columns)

    def _within(self, reader: Optional[Callable[..., Dict[str, Any]]], *what: Any
                ) -> Dict[str, Any]:
        if reader is None:
            return {"success": False, "error": "There is no reader for it."}
        now = time.monotonic()
        if self._until is None:
            self._until = now + self._seconds
        left = self._until - now
        if left < _TOO_LITTLE:
            return OUT_OF_TIME
        try:
            reply = reader(*what, left / 2)
        except Exception as exc:
            return {"success": False, "error": str(exc)}
        return reply if isinstance(reply, dict) else {"success": False}
