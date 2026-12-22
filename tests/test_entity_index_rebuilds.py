#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_entity_index_rebuilds.py
# Description: Search-index rebuilds run one at a time, so the one that read
#              Indigo last is the one that loads last, a queued rebuild that a
#              later one already covered is skipped, and any failed rebuild
#              leaves the index marked dirty so the next search retries.
# Author:      CliveS & Claude Opus 5.5
# Date:        24-09-2026
# Version:     1.0

import logging
import threading
import time
from types import SimpleNamespace

import pytest

from conftest import dispatch_tool
from mcp_server.common.entity_index import EntityIndexManager
from mcp_server.common.entity_index.entity_index_manager import CLEAN_FOR_SECONDS

_LOG = logging.getLogger("test-entity-index-rebuilds")


class _Provider:
    """Hands out snapshots in order. The first read blocks until released,
    standing in for a slow IOM walk that another rebuild overtakes."""

    def __init__(self):
        self.calls = 0
        self.release = threading.Event()
        self.first_entered = threading.Event()
        self.fail = False

    def get_all_entities_for_index(self):
        self.calls += 1
        n = self.calls
        if self.fail:
            raise RuntimeError("IOM walk failed")
        if n == 1:
            self.first_entered.set()
            self.release.wait(5)
        return {"devices": [{"id": n, "name": f"snapshot {n}"}], "variables": [], "actions": []}

    def device_folder_names(self):
        return None


class _Index:
    def __init__(self):
        self.loaded = []

    def load_entities(self, devices, variables, actions, folders=None):
        self.loaded.append(devices[0]["name"])

    def close(self):
        pass


def _manager(provider):
    m = EntityIndexManager(data_provider=provider, logger=_LOG, update_interval=0)
    m.entity_index = _Index()
    return m


def test_an_overtaken_rebuild_cannot_load_older_data_last():
    provider = _Provider()
    m = _manager(provider)
    slow = threading.Thread(target=m.update_now)
    slow.start()
    assert provider.first_entered.wait(5)
    fast = threading.Thread(target=m.update_now)     # asked while the slow one reads
    fast.start()
    time.sleep(0.3)                                   # an unserialised rebuild would finish now
    provider.release.set()
    slow.join(5)
    fast.join(5)
    assert m.entity_index.loaded == ["snapshot 1", "snapshot 2"], \
        "the older snapshot was loaded after the newer one"


def test_two_requests_queued_behind_one_rebuild_share_the_next():
    """Both asked while rebuild 1 was reading. Whichever runs next (rebuild 2)
    started after both asked, so the other has nothing left to do."""
    provider = _Provider()
    m = _manager(provider)
    first = threading.Thread(target=m.update_now)
    first.start()
    assert provider.first_entered.wait(5)
    queued = [threading.Thread(target=m.update_now) for _ in range(2)]
    for t in queued:
        t.start()
    time.sleep(0.2)
    provider.release.set()
    for t in [first, *queued]:
        t.join(5)
    assert provider.calls == 2, f"expected 2 IOM walks, got {provider.calls}"
    assert m.entity_index.loaded == ["snapshot 1", "snapshot 2"]


def test_a_dirty_index_is_rebuilt_even_when_covered():
    provider = _Provider()
    provider.release.set()
    m = _manager(provider)
    m.update_now()
    m.mark_dirty()
    before = provider.calls
    m.update_now()
    assert provider.calls == before + 1 and not m.is_dirty


def test_a_failed_rebuild_leaves_the_index_dirty():
    provider = _Provider()
    provider.release.set()
    provider.fail = True
    m = _manager(provider)
    assert not m.is_dirty
    with pytest.raises(RuntimeError):
        m.update_now()
    assert m.is_dirty, "a failed rebuild was trusted as current"


# ── One rebuild for a change, by the next search ────────────────────────────

def test_a_tool_that_renames_marks_the_index_and_the_next_search_rebuilds_once(tmp_path):
    provider = _Provider()
    provider.release.set()
    m = _manager(provider)
    m._running = True
    m.update_now()
    ext = SimpleNamespace(rename_device=lambda device_id, new_name: {"success": True})
    data = SimpleNamespace(get_device=lambda device_id: {"id": device_id})
    reply = dispatch_tool(tmp_path, "rename_device", {"device_id": 1, "new_name": "Hall"},
                          entity_index_manager=m, extended_tools_handler=ext, data_provider=data)
    assert reply["success"] is True and m.is_dirty, "the tool did not mark the index itself"
    m.mark_dirty()                              # Indigo's own callback for the same change
    assert m.is_dirty and provider.calls == 1   # nothing read yet, on any thread
    assert m.refresh_if_dirty() and not m.refresh_if_dirty()
    assert provider.calls == 2


def test_a_search_waits_for_a_rebuild_that_is_reading_the_change_in():
    provider = _Provider()
    m = _manager(provider)
    m._running = True
    m.mark_dirty()
    first = threading.Thread(target=m.refresh_if_dirty)
    first.start()
    assert provider.first_entered.wait(5) and not m.is_dirty
    done = threading.Event()
    second = threading.Thread(target=lambda: (m.refresh_if_dirty(), done.set()))
    second.start()
    assert not done.wait(0.2), "a search went on with the index from before the change"
    provider.release.set()
    assert done.wait(5)
    first.join(5)
    assert m.entity_index.loaded == ["snapshot 1"]


def test_a_search_does_not_wait_for_a_rebuild_nothing_asked_for():
    provider = _Provider()
    provider.release.set()
    m = _manager(provider)
    m._running = True
    m.mark_dirty()
    assert m.refresh_if_dirty()
    done = threading.Event()
    with m._rebuild_lock:                        # the hourly rebuild, reading the house
        search = threading.Thread(target=lambda: (m.refresh_if_dirty(), done.set()))
        search.start()
        waited = not done.wait(3)
    search.join(5)
    assert not waited, "a search waited although the index was right"


@pytest.mark.parametrize("due, rebuilds", [(False, 0), (True, 1)])
def test_the_timed_loop_rebuilds_only_when_it_is_due(monkeypatch, due, rebuilds):
    m = _manager(_Provider())
    done = []
    rounds = iter((False, True))                 # one round, then the stop signal
    monkeypatch.setattr(m, "_stop_updates", SimpleNamespace(
        is_set=lambda: False, wait=lambda timeout: next(rounds)))
    monkeypatch.setattr(m, "_due", lambda: due)
    monkeypatch.setattr(m, "update_now", lambda: done.append(1))
    m._background_update_loop()
    assert len(done) == rebuilds


def test_the_periodic_check_leaves_an_untouched_index_alone(monkeypatch):
    provider = _Provider()
    provider.release.set()
    m = _manager(provider)
    m.entity_index.last_update = 1
    monkeypatch.setattr(m, "is_ready", lambda: True)
    m.update_now()
    assert not m._due()
    m._loaded_at -= CLEAN_FOR_SECONDS
    assert m._due()
    m.update_now()
    m.mark_dirty()
    assert m._due()
    m.update_now()
    m.unreadable = {"devices": 1}
    assert m._due()


def test_a_whole_read_that_fails_keeps_the_old_index_and_tries_again():
    provider = _Provider()
    provider.release.set()
    m = _manager(provider)
    m._running = True
    m.update_now()
    provider.fail = True
    m.mark_dirty()
    assert m.refresh_if_dirty() is False and m.is_dirty
    assert m.entity_index.loaded == ["snapshot 1"]


def test_a_change_that_lands_during_the_covering_rebuild_is_still_read():
    provider = _Provider()
    m = _manager(provider)
    read = provider.get_all_entities_for_index

    def changed_while_reading():
        entities = read()
        if provider.calls == 2:
            m.mark_dirty()          # something changed after the second read began
        return entities
    provider.get_all_entities_for_index = changed_while_reading
    first = threading.Thread(target=m.update_now)
    first.start()
    assert provider.first_entered.wait(5)
    queued = [threading.Thread(target=m.update_now) for _ in range(2)]
    for t in queued:
        t.start()
    time.sleep(0.2)
    provider.release.set()
    for t in [first, *queued]:
        t.join(5)
    assert provider.calls == 3 and not m.is_dirty


# ── The manager as the plugin runs it ────────────────────────────────────────

class _FailsFirst:
    """Fails this many whole reads, then answers."""

    def __init__(self, failures):
        self.left, self.done = failures, threading.Event()
        self.folders = None

    def get_all_entities_for_index(self):
        if self.left:
            self.left -= 1
            raise RuntimeError("IOM walk failed")
        self.done.set()
        return {"devices": [], "variables": [], "actions": [], "folders": self.folders}

    def device_folder_names(self):
        return self.folders


def test_a_first_read_that_fails_is_tried_again_until_one_succeeds():
    provider = _FailsFirst(2)         # the warm-up, then the first timed try
    m = EntityIndexManager(data_provider=provider, logger=_LOG, update_interval=0.01)
    m.start_async()
    try:
        assert provider.done.wait(2)
    finally:
        m.stop()


def test_a_manager_started_again_after_a_stop_fills_its_index():
    provider = _FailsFirst(0)
    m = EntityIndexManager(data_provider=provider, logger=_LOG, update_interval=0)
    m.start_async()
    assert provider.done.wait(2)
    m.stop()
    provider.done.clear()
    m.start_async()
    try:
        assert provider.done.wait(1)
    finally:
        m.stop()


def test_a_folder_renamed_after_a_change_was_read_in_is_still_seen():
    provider = _FailsFirst(0)
    provider.folders = {1: "Hall"}
    m = EntityIndexManager(data_provider=provider, logger=_LOG, update_interval=0)
    m.start_async()
    m._warmup_thread.join(2)
    try:
        m.mark_dirty()
        assert m.refresh_if_dirty() is True
        provider.folders = {1: "Porch"}
        assert m.refresh_if_dirty() is True
    finally:
        m.stop()
