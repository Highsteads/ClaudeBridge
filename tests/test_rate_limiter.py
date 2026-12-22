#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_rate_limiter.py
# Description: Behavioural tests for the sliding-window RateLimiter: the
#              per-minute cap, the admin-scope multiplier, per-key isolation,
#              reset_session, and the RateLimitExceeded retry hint.
# Author:      CliveS & Claude Fable 5
# Date:        10-06-2026
# Version:     1.0

import json
import logging

import pytest

import small_house as house
from mcp_server.security import RateLimiter, RateLimitExceeded, ScopeManager

_LOGGER = logging.getLogger("test-ratelimit")


def _limiter(per_minute=3, admin_multiplier=1.0):
    return RateLimiter(per_minute=per_minute, per_day=5_000,
                       admin_multiplier=admin_multiplier, logger=_LOGGER)


def test_minute_cap_enforced_with_retry_hint():
    rl = _limiter(per_minute=3)
    for _ in range(3):
        rl.check("token-a", {"read"})
    with pytest.raises(RateLimitExceeded) as exc:
        rl.check("token-a", {"read"})
    assert exc.value.window == "per_minute"
    assert exc.value.limit == 3
    assert exc.value.retry_after > 0


def test_admin_scope_gets_multiplied_allowance():
    rl = _limiter(per_minute=2, admin_multiplier=10.0)
    # Non-admin trips after 2…
    rl.check("plain", {"read"})
    rl.check("plain", {"read"})
    with pytest.raises(RateLimitExceeded):
        rl.check("plain", {"read"})
    # …admin sails past 2 (cap is 20).
    for _ in range(10):
        rl.check("boss", {"read", "write", "admin"})


def test_keys_are_isolated():
    rl = _limiter(per_minute=1)
    rl.check("token-a", {"read"})
    rl.check("token-b", {"read"})            # different key, fresh allowance
    with pytest.raises(RateLimitExceeded):
        rl.check("token-a", {"read"})


def test_reset_session_clears_the_bucket():
    rl = _limiter(per_minute=1)
    rl.check("token-a", {"read"})
    with pytest.raises(RateLimitExceeded):
        rl.check("token-a", {"read"})
    rl.reset_session("token-a")
    rl.check("token-a", {"read"})            # allowance restored


_LOG = logging.getLogger("test-v210")


# ── H3: /health must not expose raw bearer tokens ────────────────────────────

def test_rate_limiter_snapshot_masks_bearer_tokens():
    from mcp_server.security import RateLimiter
    rl = RateLimiter(per_minute=100, per_day=5000, logger=_LOG)
    secret = "sk-live-SUPERSECRETTOKEN-abcdef"
    rl.check(secret, {"read"})
    snap = rl.snapshot()
    # The raw token must NOT appear as a key…
    assert secret not in snap
    # …but a stable, non-reversible label must, carrying the counts.
    assert len(snap) == 1
    (masked_key, counts), = snap.items()
    assert masked_key.startswith("token-")
    assert secret[:8] not in masked_key
    assert counts["minute"] == 1


def test_rate_limiter_snapshot_keeps_anonymous_readable():
    from mcp_server.security import RateLimiter
    rl = RateLimiter(per_minute=100, per_day=5000, logger=_LOG)
    rl.check("anonymous", {"read"})
    assert "anonymous" in rl.snapshot()


# ── The limits reported are the limits applied ──────────────────────────────

def test_effective_limits_include_the_admin_multiplier():
    rl = RateLimiter(per_minute=120, per_day=5_000, logger=_LOG)
    assert rl.effective_limits() == {
        "admin":         {"per_minute": 1_200, "per_day": 50_000},
        "read_or_write": {"per_minute": 120,   "per_day": 5_000},
    }


def test_snapshot_gives_each_key_the_limits_it_is_held_to():
    rl = RateLimiter(per_minute=2, per_day=10, logger=_LOG)
    rl.check("admin-key", {"read", "write", "admin"})
    rl.check("phone-key", {"read"})
    snap = {v["admin"]: v for v in rl.snapshot().values()}
    assert snap[True]["limit_per_minute"] == 20 and snap[True]["limit_per_day"] == 100
    assert snap[False]["limit_per_minute"] == 2 and snap[False]["limit_per_day"] == 10
    # And the reported figure is the one enforced: the admin key really does
    # get 20 calls a minute.
    for _ in range(19):
        rl.check("admin-key", {"read", "write", "admin"})
    with pytest.raises(RateLimitExceeded) as exc:
        rl.check("admin-key", {"read", "write", "admin"})
    assert exc.value.limit == 20 and exc.value.scope == "admin"


def test_the_snapshot_counts_the_last_minute_and_the_last_day_as_of_now(monkeypatch):
    from mcp_server.security import rate_limiter as mod
    clock = [1_000_000.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    rl = RateLimiter(per_minute=100, per_day=5000, logger=_LOG)
    for wait in (0, 30, 40):                      # calls at 0 s, 30 s and 70 s
        clock[0] += wait
        rl.check("phone-key", {"read"})

    def counts():
        return [(v["minute"], v["day"]) for v in rl.snapshot().values()]

    assert counts() == [(2, 3)]
    clock[0] += 45                                # no call since: only time has passed
    assert counts() == [(1, 3)]
    clock[0] += 3600
    assert counts() == [(0, 3)]
    clock[0] += 86_400
    assert counts() == [], "a key with no call in the last day is left out"


def test_a_call_exactly_a_minute_old_is_counted_as_the_limit_counts_it(monkeypatch):
    from mcp_server.security import rate_limiter as mod
    clock = [1_000_000.0]
    monkeypatch.setattr(mod.time, "monotonic", lambda: clock[0])
    rl = RateLimiter(per_minute=1, logger=_LOG)
    rl.check("phone-key", {"read"})
    clock[0] += 60
    assert [v["minute"] for v in rl.snapshot().values()] == [1]
    with pytest.raises(RateLimitExceeded):
        rl.check("phone-key", {"read"})
    clock[0] += 0.001
    assert [v["minute"] for v in rl.snapshot().values()] == [0]
    rl.check("phone-key", {"read"})


def test_the_count_is_per_key_not_per_session(tmp_path):
    """A client that opens a new session keeps its key's count: the dispatcher
    keys on the bearer, so two sessions with one key share one allowance."""
    from test_dispatch import _make_handler, _tool
    h = _make_handler(tmp_path, tools={"ping_tool": _tool(lambda **kw: "ok")}, per_minute=2)

    def _call(session):
        return h._handle_tools_call(1, {"name": "ping_tool", "arguments": {}},
                                    {"authorization": "Bearer same-key",
                                     "mcp-session-id": session})
    assert "result" in _call("session-1")
    assert "result" in _call("session-2")
    assert _call("session-3")["error"]["code"] == -32099


# ── Through the handler: each key is counted on its own ──────────────────────

@pytest.fixture()
def desk(monkeypatch, tmp_path):
    yield from house.whole(monkeypatch, tmp_path)


def test_one_keys_calls_do_not_use_up_another_keys_allowance(desk, tmp_path):
    keys = tmp_path / "two-keys.json"
    keys.write_text(json.dumps({"tokens": {
        key: {"name": key, "scopes": ["read"]} for key in ("phone-key", "desk-key")}}),
        encoding="utf-8")
    keys.chmod(0o600)
    desk.h.scope_manager = ScopeManager(scopes_file=str(keys), logger=desk.h.logger)
    desk.h.rate_limiter = RateLimiter(per_minute=1, per_day=100, admin_multiplier=1.0,
                                      logger=desk.h.logger)

    def ask(key):
        return desk.h._handle_tools_call(
            1, {"name": "list_variables", "arguments": {}},
            headers={"authorization": f"Bearer {key}"})

    assert ask("phone-key")["result"]["isError"] is False
    assert "Rate limit exceeded" in ask("phone-key")["error"]["message"]
    assert ask("desk-key")["result"]["isError"] is False
