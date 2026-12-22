#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    outcome.py
# Description: One answer to "did it work?" for a tool's reply. A tool reports
#              a failure in its reply instead of raising, so the dispatcher, a
#              background job's record and the toolsets all read it here.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import json
from typing import Any


def succeeded(reply: Any) -> bool:
    """False for a reply that says success false, and for one that carries an
    error without saying success true. `reply` is the dict or its JSON text;
    anything else (plain text, a list) is not a report of failure."""
    if isinstance(reply, str):
        if not reply.lstrip().startswith("{"):
            return True
        try:
            reply = json.loads(reply)
        except (ValueError, TypeError):
            return True
    if not isinstance(reply, dict):
        return True
    if reply.get("success") is False:
        return False
    return "error" not in reply or reply.get("success") is True
