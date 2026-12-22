#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_tasks_extension.py
# Description: MCP tasks (extension io.modelcontextprotocol/tasks) for a long
#              execute_indigo_python or run_script, through handle_request: a
#              client that names the extension, one that does not, and the
#              older protocol. No Indigo.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0

import builtins
import json
import logging
import re
import threading
import time
from datetime import datetime
from types import SimpleNamespace

import pytest

import indigo  # the conftest stub
from mcp_server import protocol_era as era
from mcp_server.common import exec_lock
from mcp_server.security import RateLimiter, ScopeManager
from mcp_server.tools.script_tools.script_tools_handler import ScriptToolsHandler
from mcp_server.tools.scripting_shell.scripting_shell_handler import ScriptingShellHandler
from test_protocol_handle_request import _initialize, _make_handler, _post

LOG = logging.getLogger("test-tasks")
V = "2026-07-28"
SECRET = "swordfish-not-a-real-one"
GATED = "import builtins\nbuiltins._cb_gate.wait(5)\n"
PLAIN = {"roots": {}}
TASKS = {"extensions": {era.TASKS_EXTENSION: {}}}


class _Log:
    """Stands in for the change log and keeps what it is given."""
    def __init__(self):
        self.calls, self.ends = [], []

    def record(self, **kw):
        self.calls.append(kw)

    def record_job_finished(self, **kw):
        self.ends.append(kw)


@pytest.fixture()
def server(tmp_path, monkeypatch):
    install = tmp_path / "Indigo 2025.2"
    install.mkdir()
    (tmp_path / "Python Scripts").mkdir()
    monkeypatch.setattr(indigo.server, "getInstallFolderPath", lambda: str(install),
                        raising=False)
    gate = threading.Event()
    monkeypatch.setattr(builtins, "_cb_gate", gate, raising=False)
    exec_lock.reset_for_tests()
    scopes = tmp_path / "scopes.json"
    scopes.write_text(json.dumps({"tokens": {
        "one": {"name": "desk", "scopes": ["read", "write", "admin"]},
        "two": {"name": "phone", "scopes": ["read", "write", "admin"]}}}), encoding="utf-8")
    scopes.chmod(0o600)
    h = _make_handler(tmp_path)
    h.logger = LOG
    h.scope_manager = ScopeManager(scopes_file=str(scopes), logger=LOG)
    h.entity_index_manager = h.external_tools = None
    h.change_log = _Log()
    h.scripting_shell_handler = ScriptingShellHandler(None, LOG)
    h.script_tools_handler = ScriptToolsHandler(None, LOG)
    h._secret_redactor = SimpleNamespace(load=lambda: {SECRET: "TEST_KEY"})
    h._tools = h._build_tools()
    h.gate, h.scripts, h.scopes_path = gate, tmp_path / "Python Scripts", scopes
    exec_lock.set_finish_listener(h._on_exec_job_finished)
    yield h
    exec_lock.set_finish_listener(None)
    gate.set()
    _until(lambda: exec_lock.status()["running"] is None)
    exec_lock.reset_for_tests()


def _until(ready, seconds=5):
    deadline = time.monotonic() + seconds
    while not ready() and time.monotonic() < deadline:
        time.sleep(0.01)
    return ready()


def ask(h, method, params, caps=TASKS, key="one", name=None):
    """(HTTP status, body) of one 2026-07-28 request."""
    headers = {"authorization": f"Bearer {key}", "mcp-protocol-version": V, "mcp-method": method,
               "mcp-name": name or str(params.get("name") or params.get("taskId") or "")}
    params = {**params, "_meta": {era.META_PROTOCOL_VERSION: V,
                                  era.META_CLIENT_CAPABILITIES: caps}}
    resp = _post(h, {"jsonrpc": "2.0", "id": 5, "method": method, "params": params}, headers)
    return resp["status"], json.loads(resp["content"])


def run(h, code=GATED, caps=TASKS, key="one", **args):
    return ask(h, "tools/call", {"name": "execute_indigo_python",
                                 "arguments": {"code": code, "wait_seconds": 0, **args}},
               caps, key)[1]


def get(h, task, **kw):
    return ask(h, "tasks/get", {"taskId": task}, **kw)[1]


def finish(h):
    h.gate.set()
    assert _until(lambda: exec_lock.status()["running"] is None)


# ── a client that names the extension ────────────────────────────────────────

def test_the_whole_exchange(server):
    made = run(server, GATED + "print('done')\n")["result"]
    assert made["resultType"] == "task" and made["status"] == "working"
    assert made["pollIntervalMs"] == 2000 and made["ttlMs"] == 600_000
    assert "content" not in made and "isError" not in made
    for field in ("createdAt", "lastUpdatedAt"):
        assert re.fullmatch(r"\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ", made[field])
    assert abs(datetime.fromisoformat(made["createdAt"]).timestamp() - time.time()) < 30
    assert len(made["taskId"]) >= 40

    working = get(server, made["taskId"])["result"]
    assert working["resultType"] == "complete" and working["status"] == "working"
    assert working["taskId"] == made["taskId"] and "result" not in working
    assert working["createdAt"] == made["createdAt"]

    finish(server)
    done = get(server, made["taskId"])["result"]
    assert done["status"] == "completed"
    assert done["result"]["isError"] is False
    said = json.loads(done["result"]["content"][0]["text"])
    assert said["success"] is True and said["stdout"] == "done\n"
    again = get(server, made["taskId"])["result"]
    assert again["result"]["content"] == done["result"]["content"], "asked twice, given twice"


def test_the_result_is_what_the_call_would_have_returned(server):
    """Hidden, cut, counted and recorded as for a client with no tasks."""
    code = f"\nprint('x' * 20_000)\nraise ValueError('the key is {SECRET}')\n"
    task = run(server, GATED + code)["result"]["taskId"]
    finish(server)
    calls = len(server._tool_call_log)
    done = get(server, task)["result"]
    assert done["status"] == "completed", "completed, though the code failed"
    direct = run(server, GATED + code, caps=PLAIN, wait_seconds=5)["result"]
    assert done["result"]["isError"] is direct["isError"] is True
    a, b = (json.loads(r["content"][0]["text"]) for r in (done["result"], direct))
    assert a == b and SECRET not in str(a) and a["stdout_truncated"]["total"] == 20_001
    assert set(done["result"]) == set(direct)
    assert server._tool_call_log[calls]["name"] == "execute_indigo_python"
    assert server._tool_call_log[calls]["ok"] is False


def test_the_change_log_has_the_start_and_the_end_once(server):
    task = run(server)["result"]["taskId"]
    finish(server)
    assert _until(lambda: server.change_log.ends)
    for _ in range(3):
        get(server, task)
    assert [c["outcome"] for c in server.change_log.calls] == ["running"]
    assert [e["job_id"] for e in server.change_log.ends] == [server.change_log.calls[0]["job_id"]]
    assert task not in str(server.change_log.calls) + str(server.change_log.ends)


def test_a_script_becomes_a_task_too(server):
    (server.scripts / "Slow.py").write_text(GATED + "print('slept')\n")
    made = ask(server, "tools/call", {"name": "run_script", "arguments": {
        "name": "Slow", "wait_seconds": 0}})[1]["result"]
    assert made["resultType"] == "task"
    finish(server)
    said = get(server, made["taskId"])["result"]["result"]["content"][0]["text"]
    assert json.loads(said)["stdout"] == "slept\n"


def test_a_quick_run_is_an_ordinary_result(server):
    out = run(server, "print(1)", wait_seconds=5)["result"]
    assert out["resultType"] == "complete" and "taskId" not in out
    assert json.loads(out["content"][0]["text"])["stdout"] == "1\n"


def test_a_refused_run_is_an_ordinary_result(server):
    run(server)
    out = run(server, "print(2)")["result"]
    assert out["resultType"] == "complete" and out["isError"] is True


@pytest.mark.parametrize("caps,given,waited", [
    (TASKS, {}, 1.5), (TASKS, {"wait_seconds": None}, 1.5), (TASKS, {"wait_seconds": 4}, 4.0),
    (PLAIN, {}, 3.0), (PLAIN, {"wait_seconds": 4}, 4.0)])
def test_how_long_a_call_waits_first(server, monkeypatch, caps, given, waited):
    asked = []
    monkeypatch.setattr(exec_lock.threading.Event, "wait",
                        lambda self, timeout=None: asked.append(timeout))
    ask(server, "tools/call", {"name": "execute_indigo_python",
                               "arguments": {"code": "print(1)", **given}}, caps)
    assert waited in asked


def test_asking_after_a_task_never_waits(server, monkeypatch):
    task = run(server)["result"]["taskId"]
    monkeypatch.setattr(exec_lock, "wait", None)        # a call would raise
    assert get(server, task)["result"]["status"] == "working"


def test_a_cancel_is_acknowledged_and_the_run_goes_on(server):
    task = run(server, GATED + "print('to the end')\n")["result"]["taskId"]
    status, body = ask(server, "tasks/cancel", {"taskId": task})
    assert status == 200 and body["result"]["resultType"] == "complete"
    assert "taskId" not in body["result"]
    now = get(server, task)["result"]
    assert now["status"] == "working" and "cannot be stopped" in now["statusMessage"]
    finish(server)
    done = get(server, task)["result"]
    assert done["status"] == "completed" and "to the end" in str(done["result"])
    exec_lock.job_for_task(task).updated_at = 0
    assert ask(server, "tasks/cancel", {"taskId": task})[1]["result"]
    late = get(server, task)["result"]
    assert late["statusMessage"] == done["statusMessage"]
    assert late["lastUpdatedAt"].startswith("1970"), "a run that has ended is not changed"


def test_when_a_task_last_changed_is_told(server):
    task = run(server)["result"]["taskId"]
    job = exec_lock.job_for_task(task)
    job.updated_at = 0
    assert get(server, task)["result"]["lastUpdatedAt"].startswith("1970")
    ask(server, "tasks/cancel", {"taskId": task})
    assert not get(server, task)["result"]["lastUpdatedAt"].startswith("1970"), "the cancel"
    job.updated_at = 0
    finish(server)
    assert not get(server, task)["result"]["lastUpdatedAt"].startswith("1970"), "the end"


def test_an_error_after_the_run_went_on_is_still_an_error(server, monkeypatch):
    route = server._route_shared

    def fails(msg_id, *args):
        route(msg_id, *args)
        return server._json_error(msg_id, -32603, "the reply could not be made")
    monkeypatch.setattr(server, "_route_shared", fails)
    body = run(server)
    assert "result" not in body and body["error"]["code"] == -32603
    assert exec_lock.status()["running"], "the run did start"


def test_an_update_is_acknowledged_and_changes_nothing(server):
    task = run(server)["result"]["taskId"]
    before = get(server, task)["result"]
    body = ask(server, "tasks/update", {"taskId": task, "inputResponses": {"a": 1}})[1]
    assert body["result"]["resultType"] == "complete"
    assert get(server, task)["result"] == before


def test_a_run_that_will_not_end_stays_working_and_says_so(server, monkeypatch):
    task = run(server)["result"]["taskId"]
    monkeypatch.setattr(exec_lock, "HARD_CEILING_SECONDS", -1)
    now = get(server, task)["result"]
    assert now["status"] == "working" and "Indigo Plugins menu" in now["statusMessage"]


# ── what is refused ──────────────────────────────────────────────────────────

def test_unknown_expired_and_another_keys_tasks_look_the_same(server, monkeypatch):
    task = run(server)["result"]["taskId"]
    answers = [get(server, task, key="two"), get(server, "no-such-task"),
               get(server, "caf\u00e9", name="=?base64?Y2Fmw6k=?="),
               ask(server, "tasks/cancel", {"taskId": task}, key="two")[1],
               ask(server, "tasks/update", {"taskId": task}, key="two")[1],
               ask(server, "tasks/get", {"taskId": 7}, name="7")[1]]
    assert "cannot be stopped" not in get(server, task)["result"]["statusMessage"]
    finish(server)
    now = exec_lock._now()
    monkeypatch.setattr(exec_lock, "_now", lambda: now + exec_lock.RESULT_TTL_SECONDS + 1)
    answers.append(get(server, task))
    assert {json.dumps(a["error"]) for a in answers} == {json.dumps(answers[0]["error"])}
    assert answers[0]["error"]["code"] == -32602 and task not in str(answers)


def test_a_request_with_no_task_id_is_an_unknown_task(server):
    resp = _post(server, {"jsonrpc": "2.0", "id": 5, "method": "tasks/get", "params": {
        "_meta": {era.META_PROTOCOL_VERSION: V, era.META_CLIENT_CAPABILITIES: TASKS}}},
        {"authorization": "Bearer one", "mcp-protocol-version": V, "mcp-method": "tasks/get"})
    assert json.loads(resp["content"])["error"]["code"] == -32602


def test_a_task_is_kept_as_long_as_its_time_to_live_says(server, monkeypatch):
    now = [exec_lock._now()]
    monkeypatch.setattr(exec_lock, "_now", lambda: now[0])
    task = run(server)["result"]["taskId"]
    now[0] += 900
    assert get(server, task)["result"]["ttlMs"] == 1_500_000
    finish(server)
    now[0] += exec_lock.RESULT_TTL_SECONDS
    assert get(server, task)["result"]["ttlMs"] == 1_500_000, "15 minutes' run and 10 kept"


@pytest.mark.parametrize("method", era.TASK_METHODS)
@pytest.mark.parametrize("caps", [PLAIN, {}, {"extensions": None}, {"extensions": ["x"]},
                                  {"extensions": {"io.modelcontextprotocol/ui": {}}},
                                  {"extensions": {era.TASKS_EXTENSION: None}}])
def test_a_client_that_did_not_name_the_extension_is_told_so(server, method, caps):
    task = run(server)["result"]["taskId"]
    status, body = ask(server, method, {"taskId": task}, caps)
    assert status == 400 and body["error"]["code"] == -32021
    assert body["error"]["data"] == {"requiredCapabilities": TASKS}


def test_a_client_without_the_extension_never_gets_a_task(server):
    out = run(server, caps=PLAIN)["result"]
    assert out["resultType"] == "complete"
    said = json.loads(out["content"][0]["text"])
    assert said["status"] == "running"
    # The job is the same one for every client: collected by its job_id.
    finish(server)
    got = ask(server, "tools/call", {"name": "execute_indigo_python",
                                     "arguments": {"job_id": said["job_id"]}}, PLAIN)[1]["result"]
    assert json.loads(got["content"][0]["text"])["success"] is True


def test_collecting_a_run_that_still_goes_on_gives_its_task(server):
    job = json.loads(run(server, caps=PLAIN)["result"]["content"][0]["text"])["job_id"]
    ids = {ask(server, "tools/call", {"name": "execute_indigo_python", "arguments": {
        "job_id": job, "wait_seconds": 0}})[1]["result"]["taskId"] for _ in range(2)}
    assert len(ids) == 1


@pytest.mark.parametrize("name", [None, "another"])
def test_the_name_header_must_be_the_task_id(server, caplog, name):
    task = run(server)["result"]["taskId"]
    headers = {"authorization": "Bearer one", "mcp-protocol-version": V, "mcp-method": "tasks/get"}
    if name:
        headers["mcp-name"] = name
    with caplog.at_level(logging.DEBUG):
        resp = _post(server, {"jsonrpc": "2.0", "id": 5, "method": "tasks/get", "params": {
            "taskId": task, "_meta": {era.META_PROTOCOL_VERSION: V,
                                      era.META_CLIENT_CAPABILITIES: TASKS}}}, headers)
    assert resp["status"] == 400
    assert json.loads(resp["content"])["error"]["code"] == era.HEADER_MISMATCH
    assert task not in caplog.text + resp["content"]


def test_a_task_id_is_never_logged(server, caplog):
    with caplog.at_level(logging.DEBUG):
        task = run(server)["result"]["taskId"]
        for method in era.TASK_METHODS:
            ask(server, method, {"taskId": task})
            ask(server, method, {"taskId": task}, key="two")
            ask(server, method, {"taskId": task}, name="wrong")
        finish(server)
        get(server, task)
    assert task not in caplog.text


def test_a_key_that_lost_the_scope_may_not_follow_its_run(server):
    task = run(server)["result"]["taskId"]
    server.scopes_path.write_text(json.dumps({"tokens": {
        "one": {"name": "desk", "scopes": ["read"]}}}), encoding="utf-8")
    server.scope_manager = ScopeManager(scopes_file=str(server.scopes_path), logger=LOG)
    body = get(server, task)
    assert "result" not in body and body["error"]["code"] == -32600


def test_asking_after_tasks_counts_against_the_keys_limit(server):
    task = run(server)["result"]["taskId"]
    server.rate_limiter = RateLimiter(per_minute=2, per_day=100, admin_multiplier=1.0, logger=LOG)
    answers = [get(server, task) for _ in range(3)]
    assert "result" in answers[1] and "Rate limit" in answers[2]["error"]["message"]


# ── the older protocol ───────────────────────────────────────────────────────

def test_the_older_protocol_knows_nothing_of_tasks(server):
    headers = {"authorization": "Bearer one", "mcp-session-id": _initialize(server)}

    def old(method, params):
        return json.loads(_post(server, {"jsonrpc": "2.0", "id": 6, "method": method,
                                         "params": params}, headers)["content"])
    out = old("tools/call", {"name": "execute_indigo_python",
                             "arguments": {"code": GATED, "wait_seconds": 0},
                             "_meta": {era.META_CLIENT_CAPABILITIES: TASKS}})["result"]
    assert "resultType" not in out
    assert json.loads(out["content"][0]["text"])["status"] == "running"
    for method in era.TASK_METHODS:
        assert old(method, {"taskId": "x"})["error"]["code"] == -32601


def test_the_go_between_sends_the_task_id_as_the_name():
    import indigo_mcp_proxy as proxy
    for method in era.TASK_METHODS:
        headers = proxy._build_headers({"method": method, "params": {
            "taskId": "abc", "_meta": {era.META_PROTOCOL_VERSION: V}}})
        assert headers["Mcp-Name"] == "abc"
    assert proxy._MCP_NAME_FIELD == era.NAME_FIELD
