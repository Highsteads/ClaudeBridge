#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    exec_lock.py
# Description: Background jobs for the two tools that swap the PROCESS-GLOBAL
#              sys.stdout/stderr (execute_indigo_python and run_script): one
#              run at a time, and a long run no longer holds the request thread.
# Author:      CliveS & Claude Opus 5.5
# Date:        23-09-2026 (3.0 rewrite; the lock itself dates from 25-07-2026)
# Version:     2.2 (07-12-2026: a thread's traceback reaches the reply; pool tasks
#              routed by who submitted them. 2.1: per-thread capture; a job
#              belongs to its key)

"""
Why these two tools are serialised
----------------------------------
Both capture their output. Until 07-12-2026 they did it by swapping the
process-wide sys.stdout / sys.stderr for a StringIO, which also caught what
every other thread of the plugin host printed while a job ran. Now
sys.stdout and sys.stderr are, once installed, a stream that sends a write
from a job's own worker thread to that job's buffer and every other write to
the stream it replaced (captured_output below). A thread the job's code starts
(threading.Thread, a ThreadPoolExecutor's workers, and threads those start)
inherits the job's route, so what it prints, and the traceback if it raises,
reaches the job's buffer too. Work handed to a ThreadPoolExecutor is routed
by the thread that handed it in, task by task, so a pool kept between runs
sends each run's work to that run, and host work never reaches a reply. A
thread that is still running when the job ends prints to the host's own
output from then on. Threads the rest of the host starts are not touched.
One run at a time is still the rule (the "slot" below), so the jobs and their
buffers stay simple.

Whose job it is
---------------
A job belongs to the access key that started it (set_caller, called by the
dispatcher). Only that key can collect it; another key that is refused while
it runs is told to wait, not to collect it, so it cannot take the first
key's result.

Why they run as jobs (3.0)
--------------------------
Indigo dispatches every IWS request and every plugin callback on the plugin's
one MainThread, and the web server shares it. Measured 23-09-2026: while a
10-second execute_indigo_python ran, a static /public request stalled 9.9 s —
a long exec froze every dashboard. 85 of 1,576 calls in ten weeks ran longer
than 10 s.

So the code runs in a worker thread and the caller waits at most wait_seconds
(default 3, clamped to 0-20). A run that finishes in time is returned exactly
as before. One that does not is left running in the background and the caller
gets {"status": "running", "job_id": ...} at once, which frees the request
thread. Calling the tool again with that job_id waits a little longer and then
hands back the finished result or the running status.

One thing it cannot bound: on Indigo, code that calls into another plugin and
waits for it holds every thread of this one until that call ends (measured: a
4 s action held the reply 4,022 ms with wait_seconds=0, a 4 s sleep 8 ms).

The rules
---------
* The slot is held from start until the worker FINISHES. A second run while it
  is held is refused at once, naming the running job and how long it has run —
  never queued, never blocking.
* The slot is released by the worker itself, as its last act, whatever the
  run did. Nothing waits on a lock, so the old failure — every later call
  blocking its whole budget on a lock an abandoned worker would never release —
  cannot happen.
* The result of a run whose first call came back "running" is kept
  RESULT_TTL_SECONDS (10 minutes) after it finishes, however often it is
  collected, and then dropped. Two sessions may share one key, and the first
  to collect must not take it from the other. It does not hold the slot: the
  worker's capture ended when it finished, so a new run is safe at once.
* A client that knows MCP tasks is given a task instead of the job_id
  (offering_tasks). The task is the same job under a long random id of its own.
* A worker still running after HARD_CEILING_SECONDS (30 minutes) is reported as
  wedged. Python cannot kill a thread, so it keeps the slot (its buffer is still
  live) and the advice is a plugin reload from the Indigo Plugins menu.
* Nothing is restored when a worker finishes: sys.stdout and sys.stderr stay
  the routing streams, so a late finisher cannot clobber a healthy stdout. If
  something else replaces sys.stdout while a run is going, what the run prints
  after that goes to the replacement, not to the run's buffer.
"""

import concurrent.futures
import contextlib
import contextvars
import hashlib
import io
import secrets
import sys
import threading
import time
import traceback
from typing import Any, Callable, Dict, Iterator, Optional, Tuple

from .output_clip import clip_into, without_secrets
from .text_safety import exception_text, short_label, whole_text

# The request thread is Indigo's web server thread too, so every second spent
# waiting here is a second every dashboard stands still (measured live 24-09-2026:
# a collect that waited 4 s held a /public request 3.7 s). Keep both short.
DEFAULT_WAIT_SECONDS = 3
MAX_WAIT_SECONDS = 20
# For a client that will be given a task: it polls, so it need not be held.
TASK_WAIT_SECONDS = 1.5
RESULT_TTL_SECONDS = 600
HARD_CEILING_SECONDS = 1800
# How much of what a run prints is kept, for each of stdout and stderr. A reply
# shows a few thousand characters, but a loop that prints for ever used to fill
# the plugin host's memory. The rest is counted, not kept.
MAX_KEPT_CHARS = 1024 * 1024
# How much of an exception's own text is kept when a run dies outside the code
# it was given (common/run_host.py cuts the rest).
MAX_ERROR_CHARS = 2000

RELOAD_ADVICE = ("Python cannot kill a running thread, so clearing this needs a plugin "
                 "reload from the Indigo Plugins menu (do NOT restart Claude Bridge from "
                 "an MCP tool).")

_now = time.monotonic   # indirection so tests can move the clock

# The key making the current tool call, as a hash (never the key itself). The
# dispatcher sets it around each call; None for a call made in-process.
_CALLER: "contextvars.ContextVar[Optional[str]]" = contextvars.ContextVar("cb_caller",
                                                                         default=None)


def set_caller(bearer: Optional[str]) -> "contextvars.Token":
    """Note which key is calling; returns the token to pass to reset_caller."""
    owner = hashlib.sha256((bearer or "").encode("utf-8")).hexdigest()
    return _CALLER.set(owner)


def reset_caller(token: "contextvars.Token") -> None:
    _CALLER.reset(token)


class TaskOffer:
    """Set round a tool call whose client can take a task. A call that answers
    "running" leaves its job here."""
    job: Optional["Job"] = None


_OFFER: "contextvars.ContextVar[Optional[TaskOffer]]" = contextvars.ContextVar("cb_task_offer",
                                                                               default=None)


@contextlib.contextmanager
def offering_tasks() -> Iterator[TaskOffer]:
    offer = TaskOffer()
    token = _OFFER.set(offer)
    try:
        yield offer
    finally:
        _OFFER.reset(token)


# ── Per-thread output capture ───────────────────────────────────────────────

_ROUTES = threading.local()
_INSTALL_LOCK = threading.Lock()


class BoundedText:
    """A text buffer that keeps the first `limit` characters written to it and
    counts the rest. Written by the run's own threads at once, so every write
    takes the lock.

    The lock is one the same thread may take again. Python can tidy away an
    object in the middle of a write, and if that object's clean-up prints, the
    print comes back in here on the same thread; with a plain lock the run
    would wait for itself for ever. Such a print may take the text a little
    past the limit, which does no harm."""

    def __init__(self, limit: Optional[int] = None):
        self._limit = MAX_KEPT_CHARS if limit is None else limit
        self._kept = io.StringIO()
        self._room = self._limit
        self._total = 0
        self._guard = threading.RLock()

    def write(self, text: str) -> int:
        if not isinstance(text, str):       # as io.StringIO does
            raise TypeError(f"string argument expected, got {type(text).__name__!r}")
        size = len(text)
        with self._guard:
            self._total += size
            if self._room > 0:
                part = text[:self._room]
                taken = len(part)
                self._room -= taken
                self._kept.write(part)
        return size

    def writelines(self, lines) -> None:
        for line in lines:
            self.write(line)

    def flush(self) -> None:
        """Nothing is held back, so there is nothing to flush."""

    def getvalue(self) -> str:
        with self._guard:
            return self._kept.getvalue()

    @property
    def total(self) -> int:
        """Every character written, kept or not. Read without the lock, so that
        /health, on the web server's thread, never waits for a run's thread."""
        return self._total


class _Route:
    """Where one job's output goes. Shared by the job's worker and every
    thread it starts; closed when the job ends, so a thread that outlives the
    job falls back to the host's output instead of writing into a buffer
    nobody will read."""

    __slots__ = ("out", "err", "live")

    def __init__(self, out: Any, err: Any):
        self.out, self.err, self.live = out, err, True


def _route_buffer(which: str) -> Any:
    route = getattr(_ROUTES, "route", None)
    if route is None or not route.live:
        return None
    return route.out if which == "out" else route.err


class _ThreadRoutedStream:
    """Stands in for sys.stdout or sys.stderr. A write from a thread that is
    running a job goes to that job's buffer; any other write goes to the
    stream this one replaced, as if it were not here."""

    def __init__(self, fallback: Any, which: str):
        self._cb_fallback = fallback
        self._cb_which = which

    def _cb_target(self) -> Any:
        buf = _route_buffer(self._cb_which)
        return buf if buf is not None else self._cb_fallback

    def write(self, text: str) -> int:
        buf = _route_buffer(self._cb_which)
        if buf is not None:
            return buf.write(text)
        if self._cb_fallback is None:       # a host with no stdout at all
            return len(text)
        # The host's own output can end up in Indigo's log, which half a
        # character would bring down.
        return self._cb_fallback.write(whole_text(text))

    def writelines(self, lines) -> None:
        for line in lines:
            self.write(line)

    def flush(self) -> None:
        target = self._cb_target()
        if target is not None and hasattr(target, "flush"):
            target.flush()

    def __getattr__(self, name: str) -> Any:
        return getattr(self._cb_fallback, name)


def _install_routing() -> None:
    """Put the routing streams in place, once (again if something replaced
    them since)."""
    with _INSTALL_LOCK:
        if not isinstance(sys.stdout, _ThreadRoutedStream):
            sys.stdout = _ThreadRoutedStream(sys.stdout, "out")
        if not isinstance(sys.stderr, _ThreadRoutedStream):
            sys.stderr = _ThreadRoutedStream(sys.stderr, "err")
        _install_thread_inheritance()
        _install_pool_routing()


def _install_thread_inheritance() -> None:
    """Wrap threading.Thread.start once so a thread started by a thread that
    holds a route gets the same route for as long as it runs. A thread started
    by any other thread is started exactly as before, at the cost of one
    attribute read. Idempotent: a second call, or a plugin reload that loads
    this module afresh, replaces the wrapper (keeping the original start)
    rather than wrapping it again. Call with _INSTALL_LOCK held.

    The route is not cleared when run() ends: Thread._bootstrap_inner calls
    threading.excepthook on the same thread after run() raises, and the
    traceback it writes must reach the run's reply (audit D1). The route is
    thread-local, so it goes with the thread; the run closes it (live False,
    buffers dropped) when it ends, so a thread that outlives its run writes
    to the host from then on.

    A pool's worker thread is the exception: it is started inside
    ThreadPoolExecutor.submit (no_inherit is set there) and never takes a
    route of its own. Each task carries the route of whoever submitted it
    instead (_install_pool_routing), so a pool kept between runs, or a host
    pool first started during a run, routes every task by who handed it in."""
    current = threading.Thread.start
    if getattr(current, "_cb_routes", None) is _ROUTES:
        return
    original = getattr(current, "_cb_original_start", current)

    def start(self, *args, **kwargs):
        route = getattr(_ROUTES, "route", None)
        if route is not None and route.live and not getattr(_ROUTES, "no_inherit", False):
            run = self.run

            def _routed_run():
                _ROUTES.route = route
                run()

            self.run = _routed_run
        return original(self, *args, **kwargs)

    start._cb_routes = _ROUTES
    start._cb_original_start = original
    threading.Thread.start = start


def _install_pool_routing() -> None:
    """Wrap ThreadPoolExecutor.submit once (map and asyncio.to_thread go
    through it) so a task runs under the route of the thread that submitted
    it, for that task alone, and the worker's own route is put back after.
    A task submitted by a thread with no live route runs with none, so host
    work never reaches a reply. A task that raises while its route is live
    has its traceback written to the run's error output as well as stored in
    its future: an unread future would otherwise lose it without a trace.
    Idempotent across a reload, as for Thread.start. Call with _INSTALL_LOCK
    held."""
    executor = concurrent.futures.ThreadPoolExecutor
    current = executor.submit
    if getattr(current, "_cb_routes", None) is _ROUTES:
        return
    original = getattr(current, "_cb_original_submit", current)

    def submit(self, fn, /, *args, **kwargs):
        route = getattr(_ROUTES, "route", None)
        if route is not None and not route.live:
            route = None

        def _routed_task(*a, **k):
            previous = getattr(_ROUTES, "route", None)
            _ROUTES.route = route
            try:
                return fn(*a, **k)
            except BaseException:
                # The run can end between any two reads here and drop its
                # buffers, so the buffer is read once and a failed write is
                # ignored: the task's own exception must always be the one
                # its future holds (audit E7).
                err = route.err if route is not None else None
                if err is not None and route.live:
                    try:
                        err.write("A task handed to a thread pool raised:\n"
                                  + traceback.format_exc())
                    except Exception:
                        pass
                raise
            finally:
                _ROUTES.route = previous

        before = getattr(_ROUTES, "no_inherit", False)
        _ROUTES.no_inherit = True
        try:
            return original(self, _routed_task, *args, **kwargs)
        finally:
            _ROUTES.no_inherit = before

    submit._cb_routes = _ROUTES
    submit._cb_original_submit = original
    executor.submit = submit


def current_route() -> Any:
    """The route of the job this thread belongs to (its worker, or a thread
    it started), or None. Compare with `is` to tell a job's threads apart."""
    route = getattr(_ROUTES, "route", None)
    return route if route is not None and route.live else None


@contextlib.contextmanager
def captured_output() -> Iterator[Tuple[BoundedText, BoundedText]]:
    """(stdout buffer, stderr buffer) for what THIS thread prints inside the
    block, the first MAX_KEPT_CHARS of each. Nothing else in the process is affected, and nothing is put back
    afterwards that another thread could be relying on."""
    out, err = BoundedText(), BoundedText()
    job = _running
    if job is not None and job.thread is threading.current_thread():
        job.output = (out, err)             # so status() can say how much it has printed
    _install_routing()
    route = _Route(out, err)
    _ROUTES.route = route
    try:
        yield out, err
    finally:
        route.live = False
        # A thread or pool worker that outlives the run keeps a reference to
        # the route; drop the buffers so the run's output is freed with it.
        route.out = route.err = None
        _ROUTES.route = None


class Job:
    """One background run of execute_indigo_python or run_script."""

    def __init__(self, tool: str, label: str, first_line: str = ""):
        self.job_id = secrets.token_hex(4)
        self.tool = tool
        self.label = label
        # So that a session sharing the key can tell whose run it is.
        self.first_line = first_line
        # The caller has been given the job_id, so the result must be kept.
        self.handed_out = False
        self.collected = False
        # The id a client that knows MCP tasks has for this run (task_id_for).
        self.task_id: Optional[str] = None
        self.cancel_asked = False
        # By the clock on the wall, for that client.
        self.created_at = self.updated_at = time.time()
        self.started = _now()
        self.started_local = time.strftime("%Y-%m-%d %H:%M:%S")
        self.thread: Optional[threading.Thread] = None
        self.began = False          # set by the worker, as its first act
        self.done = threading.Event()
        self.result: Optional[Dict[str, Any]] = None
        self.finished_at: Optional[float] = None
        # The run's two buffers while it goes on; dropped when it ends.
        self.output: Optional[Tuple[BoundedText, BoundedText]] = None
        # The key that started it (a hash), or None for an in-process call.
        self.owner: Optional[str] = _CALLER.get()

    def owned_by_caller(self) -> bool:
        """True when the key calling now started this job (or either side is
        an in-process call, which has no key)."""
        caller = _CALLER.get()
        return self.owner is None or caller is None or caller == self.owner

    def elapsed(self) -> float:
        end = self.finished_at if self.finished_at is not None else _now()
        return round(end - self.started, 1)

    def printed(self) -> int:
        """How many characters the run has printed so far, kept or not."""
        output = self.output
        return sum(buf.total for buf in output) if output is not None else 0

    def describe(self) -> str:
        return f"{self.tool}" + (f" {self.label}" if self.label else "")


_lock = threading.Lock()
_running: Optional[Job] = None
_finished: Dict[str, Job] = {}

# Called with the Job each time a worker finishes, outside the lock. The MCP
# handler sets it to clear the read cache: a run that outlives its call can
# change anything, and the {"*"} invalidation at call return has already
# happened by then, so a list_devices in between would otherwise be cached
# from before the job's changes and served for the whole TTL.
_on_finished: Optional[Callable[[Job], None]] = None


def set_finish_listener(listener: Optional[Callable[[Job], None]]) -> None:
    """Register (or with None, remove) the one finish listener."""
    global _on_finished
    _on_finished = listener


def clamp_wait(value: Any, default: float = DEFAULT_WAIT_SECONDS) -> float:
    """wait_seconds as a number in 0..MAX_WAIT_SECONDS; junk means the default."""
    if value is None or isinstance(value, bool):
        return float(default)
    try:
        return max(0.0, min(float(value), float(MAX_WAIT_SECONDS)))
    except (TypeError, ValueError):
        return float(default)


def _sweep_locked() -> None:
    """Drop results older than RESULT_TTL_SECONDS, and free the slot if its
    worker has died without saying so."""
    job = _running
    # Only a worker that has begun can have died: for a moment while a thread
    # starts it has an id and does not yet count as alive.
    if job is not None and job.began and not job.thread.is_alive():
        _finish_locked(job, {"success": False, "error": "the run's thread died"})
    now = _now()
    for job_id, job in list(_finished.items()):
        if job.finished_at is not None and now - job.finished_at > RESULT_TTL_SECONDS:
            del _finished[job_id]


def _is_wedged(job: Job) -> bool:
    return not job.done.is_set() and (_now() - job.started) > HARD_CEILING_SECONDS


def _busy_locked(tool: str) -> Dict[str, Any]:
    job = _running
    elapsed = job.elapsed()
    reply: Dict[str, Any] = {
        "success": False,
        "busy": True,
        "running_job_id": job.job_id,
        "elapsed_seconds": elapsed,
    }
    if _is_wedged(job):
        reply["wedged"] = True
        reply["wedged_since"] = job.started_local
        reply["error"] = (
            f"{tool} did NOT run — your code was not executed. Job {job.job_id} "
            f"({job.describe()}) started at {job.started_local} and is still running after "
            f"{int(elapsed)}s, so it is treated as wedged and keeps the output capture. "
            + RELOAD_ADVICE)
    elif job.owned_by_caller():
        reply["error"] = (
            f"{tool} did NOT run — your code was not executed. Only one run can go at a "
            f"time, and this one, started with your access key at {job.started_local}, has "
            f"been going for {int(elapsed)}s: {job.describe()}"
            + (f", first line: {job.first_line}" if job.first_line else "")
            + f". If you started it, collect it with {job.tool}(job_id='{job.job_id}'), then "
              f"try again. If you did not, another session that shares the key did: leave its "
              f"result alone, wait for it to end, then try again.")
    else:
        reply["error"] = (
            f"{tool} did NOT run — your code was not executed. Another access key's "
            f"{job.tool} run has been going for {int(elapsed)}s and holds the output "
            f"capture, which only one run can use at a time. Wait for it to finish, then "
            f"try again. Only the key that started it can collect its result.")
    return reply


def busy_error(tool: str) -> Optional[Dict[str, Any]]:
    """The refusal a new run gets while another holds the slot, else None."""
    with _lock:
        _sweep_locked()
        return _busy_locked(tool) if _running is not None else None


def _finish_locked(job: Job, result: Dict[str, Any]) -> None:
    """Record how a job ended and free the slot. Call with _lock held."""
    global _running
    job.result = result
    job.output = None
    job.finished_at = _now()
    job.updated_at = time.time()
    if _running is job:
        _running = None
    _finished[job.job_id] = job
    job.done.set()


def _first_line(code: str) -> str:
    """The first line of the code that is neither blank nor a comment, short
    enough to show. Secrets are taken out of the whole code first, since a cut
    one would no longer be known for what it is. Empty if that cannot be done."""
    for line in (without_secrets(code) or "").splitlines():
        if line.strip() and not line.strip().startswith("#"):
            return short_label(line)
    return ""


def start(tool: str, label: str, work: Callable[[], Dict[str, Any]],
          code: str = "") -> Tuple[Optional[Job], Optional[Dict[str, Any]]]:
    """Claim the slot and run work() in a worker thread.

    Returns (job, None), or (None, refusal) when another run holds the slot.
    work() returns the tool's finished result dict; an exception it raises is
    turned into a failure result rather than lost with the thread. The first
    line of `code` is shown to a caller with the same key who is refused
    meanwhile.
    """
    global _running
    first_line = _first_line(code)
    with _lock:
        _sweep_locked()
        if _running is not None:
            return None, _busy_locked(tool)
        job = Job(tool, label, first_line)
        _running = job

    def _run():
        job.began = True
        result: Dict[str, Any] = {"success": False, "error": "the run ended without a result"}
        try:
            result = work()
        except BaseException as exc:          # noqa: BLE001 — a thread must not die silently
            clip_into(result, "error", exception_text(exc), MAX_ERROR_CHARS, failed=True)
        finally:
            # Whatever happened above, the slot is freed.
            with _lock:
                _finish_locked(job, result)
        listener = _on_finished
        if listener is not None:
            try:
                listener(job)
            except Exception:      # noqa: BLE001 — bookkeeping must not kill the worker
                pass

    job.thread = threading.Thread(target=_run, daemon=True, name=f"mcp-{tool}-{job.job_id}")
    try:
        job.thread.start()
    except Exception:
        with _lock:
            if _running is job:
                _running = None
        raise
    return job, None


def _report(job: Job) -> Dict[str, Any]:
    """The finished result, or where it has got to. A run that ends inside its
    first call is forgotten with that call: nobody was given its job_id."""
    with _lock:
        if job.done.is_set():
            job.collected = True
            if not job.handed_out:
                _finished.pop(job.job_id, None)
            return dict(job.result)
        job.handed_out = True
        elapsed = job.elapsed()
        if _is_wedged(job):
            return {
                "success": False,
                "timed_out": True,
                "wedged": True,
                "job_id": job.job_id,
                "elapsed_seconds": elapsed,
                "wedged_since": job.started_local,
                "error": (f"Job {job.job_id} ({job.describe()}) has run for {int(elapsed)}s, "
                          f"past the {HARD_CEILING_SECONDS // 60}-minute ceiling, and is "
                          f"treated as wedged. It still holds the output capture, so further "
                          f"execute_indigo_python / run_script calls are refused. "
                          + RELOAD_ADVICE),
            }
        offer = _OFFER.get()
        if offer is not None:
            offer.job = job
        return {
            "status": "running",
            "job_id": job.job_id,
            "elapsed_seconds": elapsed,
            "note": (f"call {job.tool} again with job_id='{job.job_id}' to collect; the "
                     f"result is kept for {RESULT_TTL_SECONDS // 60} minutes after it finishes"),
        }


def wait(job: Job, wait_seconds: Any = None) -> Dict[str, Any]:
    """Wait up to wait_seconds for the job, then report it."""
    default = DEFAULT_WAIT_SECONDS if _OFFER.get() is None else TASK_WAIT_SECONDS
    job.done.wait(clamp_wait(wait_seconds, default))
    return _report(job)


def collect(tool: str, job_id: str, wait_seconds: Any = None) -> Dict[str, Any]:
    """Wait on a job started earlier and hand back its result or status."""
    with _lock:
        _sweep_locked()
        job = _running if (_running is not None and _running.job_id == job_id) \
            else _finished.get(job_id)
    if job is None:
        return {"success": False,
                "error": (f"No job '{job_id}' — it is unknown, its result expired (results are "
                          f"kept for {RESULT_TTL_SECONDS // 60} minutes after the run "
                          f"finishes), or Claude Bridge has been restarted since. change_log "
                          f"says how the run ended.")}
    if not job.owned_by_caller():
        return {"success": False,
                "error": (f"Job '{job_id}' was started by another access key, and only that "
                          f"key can collect its result.")}
    if job.tool != tool:
        return {"success": False,
                "error": (f"Job '{job_id}' was started by {job.tool}; collect it with "
                          f"{job.tool}(job_id='{job_id}').")}
    return wait(job, wait_seconds)


def task_id_for(job: Job) -> str:
    """The job's task id, made the first time it is asked for. Whoever knows it
    can ask after the run, so it is long and random and never logged."""
    with _lock:
        if job.task_id is None:
            job.task_id = secrets.token_urlsafe(32)
        return job.task_id


def job_for_task(task_id: Any) -> Optional[Job]:
    """The job behind a task id, for the key that started it. None for an id
    that is unknown, expired or another key's: a caller cannot tell which."""
    if not isinstance(task_id, str):
        return None
    with _lock:
        _sweep_locked()
        jobs = list(_finished.values()) + ([_running] if _running is not None else [])
    for job in jobs:
        if job.task_id is not None and job.owned_by_caller() \
                and secrets.compare_digest(job.task_id.encode(), task_id.encode("utf-8", "replace")):
            return job
    return None


def ask_to_cancel(job: Job) -> None:
    """Note that the client asked. Python cannot stop a thread, so it goes on."""
    if not job.done.is_set() and not job.cancel_asked:
        job.cancel_asked = True
        job.updated_at = time.time()


def task_fields(job: Job, finished: bool) -> Dict[str, Any]:
    """The job as an MCP task: "completed" however it ended, as the rules have
    it for a tool call. Its time to live counts from when the run began, and a
    result is kept RESULT_TTL_SECONDS from when it ended, so the time the run
    has taken is added."""
    if finished:
        message = "The run has ended."
    elif _is_wedged(job):
        message = (f"Still running after {int(job.elapsed())}s, so it is treated as stuck. "
                   + RELOAD_ADVICE)
    elif job.cancel_asked:
        message = ("You asked for this run to be cancelled, but Python cannot be stopped, so it "
                   "goes on until it ends.")
    else:
        message = f"{job.tool} is still running."
    return {
        "taskId": job.task_id,
        "status": "completed" if finished else "working",
        "statusMessage": message,
        "createdAt": _iso(job.created_at),
        "lastUpdatedAt": _iso(job.updated_at),
        "ttlMs": (RESULT_TTL_SECONDS + int(job.elapsed())) * 1000,
    }


def _iso(when: float) -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(when))


def interrupted_by_stop() -> Optional[Job]:
    """The job still going, for a plugin that is about to stop."""
    with _lock:
        _sweep_locked()
        return _running


def wedged_info() -> Optional[Dict[str, Any]]:
    """Details of a run past the hard ceiling, or None. Read by /health."""
    with _lock:
        job = _running
        if job is None or not _is_wedged(job):
            return None
        return {"tool": job.tool, "job_id": job.job_id, "detail": job.label,
                "since_local": job.started_local, "elapsed_seconds": job.elapsed(),
                "printed_characters": job.printed(),
                "worker_alive": bool(job.thread and job.thread.is_alive())}


def status() -> Dict[str, Any]:
    """The whole picture for /health: what is running and what awaits collection."""
    with _lock:
        _sweep_locked()
        running = None
        if _running is not None:
            running = {"job_id": _running.job_id, "tool": _running.tool,
                       "detail": _running.label, "elapsed_seconds": _running.elapsed(),
                       "printed_characters": _running.printed(),
                       "wedged": _is_wedged(_running)}
        return {"running": running,
                "uncollected": sorted(i for i, job in _finished.items() if not job.collected)}


def reset_for_tests() -> None:
    """Forget every job. Only for tests, and only once their workers have ended."""
    global _running
    with _lock:
        _running = None
        _finished.clear()
