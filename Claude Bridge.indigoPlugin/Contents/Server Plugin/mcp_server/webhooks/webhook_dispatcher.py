"""
Outbound webhook delivery.

`dispatch(sub, event)` is non-blocking — it enqueues and returns immediately so
Indigo's change-callback thread is never held up. A single daemon worker drains
the queue and delivers each event with this discipline:

  * SEND-TIME re-validation — every delivery re-runs the egress firewall
    (vet_url) against a freshly-read allow-list. A target that has rebound to a
    blocked address since registration is dropped, never sent. This is the real
    security boundary (create-time validation is only UX).
  * CONNECTION PINNING — the TCP socket connects to an exact IP vet_url
    returned, while TLS SNI + certificate validation use the original hostname.
    The HTTP client therefore cannot perform its own second DNS resolution to a
    different (malicious) address. vet_url refuses the whole URL if ANY
    resolved address fails the firewall, so every address it returns is
    vetted; they are tried in turn, within the one delivery deadline, until
    one accepts the connection (a host with an IPv6 and an IPv4 address, one
    of them unreachable, used to fail on the first every time).
  * NO REDIRECTS — a 3xx is treated as a delivery failure, never followed
    (redirect-to-internal is the classic SSRF bypass).
  * HMAC-SHA256 signing over `timestamp + "." + body`, made afresh for every
    attempt, and tight timeouts. Delivery is SERIAL (one worker), which is
    itself the concurrency cap.
  * NO WAITING IN THE WORKER. A message to be tried again goes back in its own
    webhook's line with a due time (delivery_line.py), and the webhooks take
    turns, so one receiver that does not answer costs the others one attempt.
  * PASSING FAULTS ARE RETRIED, REFUSALS ARE NOT. No name lookup, no
    connection, a timeout, a certificate that does not verify, 408, 429 and 5xx
    may clear by themselves. So may a name that led to a public address before
    and now leads to a blocked one, as a router's outage page answers: nothing
    is sent there. Another 4xx, a redirect or any other address the firewall
    blocks will not, and such an address is never tried again. A message that
    never got there is kept for a day; one the receiver may have acted on (no
    answer, or a 500) is sent a few times and then let go.
  * A FAULT OF ONE MESSAGE OR OF OURS IS NOT THE RECEIVER'S. A message that is
    too large or cannot be put into a request is dropped by itself, and a full
    rate cap makes a held message wait.
  * THE STATUS IS THE ANSWER. A reply body that is slow or cut off changes
    nothing: a message the receiver took is never sent twice for it.
  * ONE failure per event. The retries of one event count as one failure
    against the quarantine, recorded after the last quick attempt — counting
    each attempt quarantined a subscription after little more than one bad event.

Lifecycle: each worker has its OWN stop event. stop() sets the running
worker's; start() drains the queue and starts a fresh worker with a fresh
event, even if the old one is still finishing a delivery. Until 3.0.2 a
disable->enable left a None wake-up sentinel in the queue that killed the new
worker at once, so deliveries stopped for good with no error; and a stop()
whose join timed out made start() return early with the stop flag still set,
so dispatch() silently dropped everything.

Original ClaudeBridge implementation, stdlib only.
"""

import hashlib
import hmac
import http.client
import io
import json
import logging
import queue
import socket
import ssl
import threading
import time
from datetime import timezone
from email.utils import parsedate_to_datetime
from typing import Any, Callable, Dict, NamedTuple, Optional, Sequence
from urllib.parse import urlsplit

from ..common.json_encoder import finite_only
from ..security.egress_guard import (EgressDenied, EgressMoved, EgressUnresolved, display_url,
                                     normal_host, scrub_url, vet_url)
from .blanking import blank
from .delivery_line import DeliveryLine, Message
from .subscription_model import MAX_MAX_BODY_BYTES

# How much of a receiver's response body to read before hanging up. Only the
# status code matters to us, so this is purely about not letting a receiver
# decide how much memory we spend.
_RESPONSE_READ_CAP = 64 * 1024

# Dropped events (queue full, rate cap) are reported once when dropping starts,
# then at most once a minute with a count, never once per event.
_DROP_REPORT_SECONDS = 60

# How much is sent before the time left is looked at again: one TLS record.
_SEND_PIECE = 16 * 1024

# How long the rest of a reply is listened to once its status is known.
_DRAIN_SECONDS = 1.0
# A receiver's Retry-After is honoured up to this; a longer one is cut to it.
_RETRY_AFTER_AT_MOST = 60.0
# The 4xx answers that mean "not now" rather than "no".
_NOT_NOW = (408, 429)
# The answers that say the message was not acted on, so that sending it again is
# harmless: not now, unavailable, or a gateway that could not reach the receiver.
# After any other 5xx, or no answer at all, it may have been.
_NOT_TAKEN = _NOT_NOW + (502, 503)

SENT, PASSING, REFUSED, UNCHECKED = "sent", "passing", "refused", "unchecked"
UNSENDABLE, DROPPED, NO_ROOM = "unsendable", "dropped", "no room"


class NotSent(OSError):
    """The message never left: no connection, no secure connection, or cut off
    before the end of it."""


class Answer(NamedTuple):
    """What the receiver said."""
    status: int
    retry_after: Optional[str] = None


class Outcome(NamedTuple):
    """How one attempt went. UNCHECKED: the body could not be made or checked
    for secrets, which is a passing fault but not the receiver's. UNSENDABLE: a
    fault of this one message for good. NO_ROOM: the rate cap is full."""
    kind: str
    error: str = ""
    status: Optional[int] = None
    delay: float = 0.0            # wait at least this
    own: bool = False             # a passing fault that may be this message's own
    unsure: bool = False          # the receiver may have acted on it


def retry_after_seconds(value: Optional[str], now: float) -> float:
    """A Retry-After header, in seconds or as a date, as a short wait."""
    text = str(value or "").strip()
    if not text:
        return 0.0
    try:
        if text.isascii() and text.isdigit():
            seconds = float(int(text[:9]))
        else:
            when = parsedate_to_datetime(text)
            if when.tzinfo is None:
                when = when.replace(tzinfo=timezone.utc)
            seconds = when.timestamp() - now
    except (TypeError, ValueError, OverflowError):
        return 0.0
    return min(max(seconds, 0.0), _RETRY_AFTER_AT_MOST)


class _TimedReader(io.RawIOBase):
    """Reads a socket with the time left set before every read. A timeout on
    the socket bounds each read by itself, so a receiver that sends one byte
    every few seconds is never late and holds the worker for ever."""

    def __init__(self, sock: Any, time_left: Callable[[], float]):
        super().__init__()
        self._sock = sock
        self._time_left = time_left

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int:
        self._sock.settimeout(self._time_left())
        return self._sock.recv_into(buffer)


class _TimedSocket:
    """The three things http.client asks of a socket, against one deadline."""

    def __init__(self, sock: Any, time_left: Callable[[], float]):
        self._sock = sock
        self._time_left = time_left

    def sendall(self, data) -> None:
        # A piece at a time: over TLS sendall gives each record it writes the
        # whole timeout, so a receiver that reads slowly was never late.
        view = memoryview(data)
        for start in range(0, len(view), _SEND_PIECE):
            self._sock.settimeout(self._time_left())
            self._sock.sendall(view[start:start + _SEND_PIECE])

    def makefile(self, *_args, **_kwargs):
        return io.BufferedReader(_TimedReader(self._sock, self._time_left))

    def close(self) -> None:
        """Nothing yet. http.client closes as soon as it reads "Connection:
        close", with the reply still coming; _post_pinned closes it after."""


def host_header(url: str) -> str:
    """The Host header for a delivery. HTTPConnection's default port is 80, so
    left to itself it sent "Host: example.com:443" on https — legal but unusual,
    and some receivers and proxies route on the exact string. The port is named
    only when it is not the scheme's default."""
    p = urlsplit(url)
    host = normal_host(p.hostname or "")
    out = f"[{host}]" if ":" in host else host
    if p.port and p.port != (443 if p.scheme == "https" else 80):
        out += f":{p.port}"
    return out


class WebhookDispatcher:
    """Async, SSRF-revalidating, IP-pinning webhook delivery."""

    def __init__(
        self,
        allowlist_provider: Callable[[], Any],
        logger: Optional[logging.Logger] = None,
        on_expired: Optional[Callable[[Any], None]] = None,
        persist: Optional[Callable[[], None]] = None,
        on_quarantined: Optional[Callable[[Any], None]] = None,
        redact: Optional[Callable[[Any], Any]] = None,
        connect_timeout: int = 5,
        total_timeout: int = 10,
        max_retries: int = 3,
        retry_base_delay: float = 1.0,
        per_minute: int = 60,
        per_day: int = 5000,
        max_queue: int = 10000,
        clock: Callable[[], float] = time.monotonic,
        wall: Callable[[], float] = time.time,
    ):
        self._allowlist_provider = allowlist_provider
        self._logger = logger or logging.getLogger(__name__)
        self._on_expired = on_expired
        self._persist = persist
        self._on_quarantined = on_quarantined
        # Blanks known secret values (IndigoSecrets.py, secrets.json) in the
        # body, as tool replies are. None = no values known.
        self._redact = redact
        self._drop_counts: Dict[str, int] = {}       # reason -> drops not yet reported
        self._drop_reported: Dict[str, float] = {}   # reason -> monotonic time last reported
        self._drop_lock = threading.Lock()
        self._connect_timeout = connect_timeout
        self._total_timeout = total_timeout
        self._max_retries = max_retries
        self._retry_base = retry_base_delay
        self._per_minute = per_minute
        self._per_day = per_day
        self._clock = clock              # for every wait and deadline
        self._wall = wall                # for signatures and the times shown to a person

        # Bounded queue so a state-change storm with a slow receiver can't grow
        # memory without limit; dispatch() drops (and counts) when full.
        self._queue: "queue.Queue" = queue.Queue(maxsize=max_queue)
        self._dropped = 0
        self._worker: Optional[threading.Thread] = None
        # The CURRENT worker's stop event. Replaced by every start().
        self._stop = threading.Event()
        self._lifecycle = threading.Lock()
        self._waiting = 0                # messages in the running worker's lines
        self._recent: list = []          # delivery timestamps, for the rate cap
        self._rate_lock = threading.Lock()

    # ------------------------------------------------------------------
    # Lifecycle
    # ------------------------------------------------------------------

    def start(self) -> None:
        with self._lifecycle:
            if self._worker and self._worker.is_alive() and not self._stop.is_set():
                return                      # already running
            if self._worker is not None:
                # A restart. Anything still queued belongs to the run that was
                # stopped: stale events (their conditions may no longer hold,
                # which is why a disable also cancels the dwell timers) and
                # the None wake-up.
                self._drain_queue()
            # A fresh event for the new worker. An old worker still finishing
            # a delivery keeps its own, already set, and exits after it.
            stop = threading.Event()
            self._stop = stop
            self._worker = threading.Thread(
                target=self._worker_loop, args=(stop,), name="webhook-dispatcher", daemon=True
            )
            self._worker.start()

    def stop(self, wait: bool = True) -> None:
        """Stop the worker. wait=False signals it and returns at once, joining
        on a short helper thread instead — for a caller on Indigo's dispatch
        thread (a Configure save), which must not be held for up to 17 s."""
        with self._lifecycle:
            self._stop.set()
            worker = self._worker
        try:
            self._queue.put_nowait(None)   # best-effort wake; the worker also polls its event
        except queue.Full:
            pass
        if not (worker and worker.is_alive()):
            return
        if wait:
            self._join(worker)
        else:
            threading.Thread(target=self._join, args=(worker,),
                             name="webhook-dispatcher-stop", daemon=True).start()

    def _join(self, worker: threading.Thread) -> None:
        # Join budget must exceed the worst-case single in-flight delivery
        # (connect + total socket timeout) or the worker can be left orphaned
        # mid-delivery on a plugin reload (the IndigoPluginHost3 orphan gotcha).
        worker.join(timeout=self._connect_timeout + self._total_timeout + 2)
        if worker.is_alive():
            self._logger.warning("webhook-dispatcher worker still alive after join budget")

    def _drain_queue(self) -> None:
        while True:
            try:
                self._queue.get_nowait()
            except queue.Empty:
                return

    def dispatch(self, sub: Any, event: Any) -> None:
        """Non-blocking enqueue. Safe to call from the Indigo callback thread.
        Drops (and counts) the event if the bounded queue is full rather than
        ever blocking the Indigo callback thread."""
        if self._stop.is_set():
            return
        try:
            if self._waiting and self._waiting + self._queue.qsize() >= self._queue.maxsize > 0:
                raise queue.Full
            self._queue.put_nowait((sub, event))
        except queue.Full:
            self._dropped += 1
            self._report_drop("queue",
                              f"the webhook delivery queue is full ({self._queue.maxsize}), "
                              f"so events are being dropped")

    def _report_drop(self, reason: str, message: str, dropped: int = 1) -> None:
        """One WARNING when dropping starts, then at most one a minute with
        the count since the last, never one per event."""
        now = self._clock()
        with self._drop_lock:
            self._drop_counts[reason] = self._drop_counts.get(reason, 0) + dropped
            last = self._drop_reported.get(reason)
            if last is not None and now - last < _DROP_REPORT_SECONDS:
                return
            count = self._drop_counts.pop(reason)
            self._drop_reported[reason] = now
        self._logger.warning(f"{message} ({count} dropped since the last report)")

    def get_stats(self) -> Dict[str, Any]:
        return {"queue_depth": self._queue.qsize() + self._waiting, "running": bool(self._worker and self._worker.is_alive())}

    # ------------------------------------------------------------------
    # Worker
    # ------------------------------------------------------------------

    def _worker_loop(self, stop: Optional[threading.Event] = None) -> None:
        stop = stop or self._stop
        # This worker's own: an old worker still finishing a delivery when a new
        # one starts shares nothing with it.
        lines: Dict[str, DeliveryLine] = {}
        while not stop.is_set():
            try:
                item = self._queue.get(timeout=self._idle_seconds(lines))
            except queue.Empty:
                item = None
            # None is also a wake-up. Only THIS worker's stop ends it: a sentinel
            # left behind by an earlier stop() must not kill a newer worker.
            if item is not None and stop.is_set():
                # Stopped while waiting: this event belongs to whoever runs
                # next, so hand it back rather than deliver it on the way out.
                try:
                    self._queue.put_nowait(item)
                except queue.Full:
                    pass
                break
            try:
                while item is not None:
                    self._accept(lines, *item)
                    item = self._next_queued()
                self._step(lines)
            except Exception:
                self._logger.exception("Unexpected error delivering webhook (contained)")
                stop.wait(1.0)                      # whatever it was, do not spin on it
            self._waiting = sum(len(line.messages) for line in lines.values())
        self._abandon(lines)

    def _next_queued(self) -> Any:
        try:
            return self._queue.get_nowait()
        except queue.Empty:
            return None

    def _idle_seconds(self, lines: Dict[str, DeliveryLine]) -> float:
        """How long the worker may wait for a new event: until the next message
        is due, and a second at most, so a stop or a menu choice is seen."""
        now = self._clock()
        return min([1.0] + [max(line.when() - now, 0.001) for line in lines.values()
                            if line.messages])

    def _abandon(self, lines: Dict[str, DeliveryLine]) -> None:
        """The worker is ending. What it still holds goes with it, and says so."""
        lost = sum(len(line.messages) for line in lines.values())
        for line in lines.values():
            line.sub.retry_at, line.sub.held = None, 0
        self._waiting = 0
        if lost:
            self._logger.warning(f"{lost} webhook message(s) still waiting for a receiver were "
                                 f"not sent, because webhooks are stopping")

    def _accept(self, lines: Dict[str, DeliveryLine], sub: Any, event: Any) -> None:
        """Put a new event in its webhook's line."""
        if not sub.listening:
            return
        line = lines.get(sub.subscription_id)
        if line is None or line.sub is not sub:
            line = lines[sub.subscription_id] = DeliveryLine(sub)
        now = self._clock()
        self._let_go(line, line.add(Message(event, now), now))
        self._show(line)

    def _step(self, lines: Dict[str, DeliveryLine]) -> bool:
        """Make the one attempt that is most due, if any is. The webhook that has
        waited longest for a turn goes first, so none can keep the others out."""
        now = self._clock()
        for key, line in list(lines.items()):
            if not line.sub.listening:
                del lines[key]                      # deleted, or switched off for good
                line.sub.retry_at, line.sub.held = None, 0
                continue
            line.notice_switch(now)
            old = line.let_go_of_old(now)
            if old:
                acted = " The receiver may have acted on it." if any(m.unsure for m in old) else ""
                self._logger.warning(
                    f"Webhook '{self._name(line.sub)}': gave up on {len(old)} message(s) that "
                    f"could not be delivered in {old[0].tries} tries.{acted} The last reason "
                    f"was: {line.sub.stats.get('last_error')}")
                self._show(line)
            if not line.messages and (line.sub.enabled or line.due <= now):
                del lines[key]
                line.sub.retry_at = None
        due = [line for line in lines.values() if line.is_due(now)]
        if not due:
            return False
        line = min(due, key=lambda ln: ln.served)
        try:
            self._attempt(line)
        except Exception:
            # Unforeseen. It must neither be tried again at once, for ever, nor
            # keep the other webhooks waiting.
            if not line.tripped:
                line.tripped = True
                self._logger.exception(f"Webhook '{self._name(line.sub)}': unexpected error "
                                       f"(contained; said once)")
            line.stumble(self._clock())
        finally:
            line.served = self._clock()
        return True

    def _show(self, line: DeliveryLine) -> None:
        """Tell the subscription what webhook_list should say."""
        line.sub.held = len(line.messages)
        until = line.waiting_until()
        line.sub.retry_at = None if until is None else self._wall() + until - self._clock()

    def _let_go(self, line: DeliveryLine, count: int) -> None:
        if count:
            self._report_drop("held", f"webhook '{self._name(line.sub)}' is switched off for now "
                                      f"and holds only its newest messages, so older ones are "
                                      f"being let go", dropped=count)

    def _rate_ok(self) -> bool:
        now = self._clock()           # not the time of day: that can be put back
        with self._rate_lock:
            self._recent = [t for t in self._recent if now - t < 86400]
            if len(self._recent) >= self._per_day:
                return False
            if sum(1 for t in self._recent if now - t < 60) >= self._per_minute:
                return False
            self._recent.append(now)
            return True

    def _rate_room_in(self) -> float:
        """Seconds until the rate cap has room, a minute at most."""
        now = self._clock()
        with self._rate_lock:
            waits = [0.5]
            for cap, window in ((self._per_minute, 60), (self._per_day, 86400)):
                counted = [t for t in self._recent if now - t < window]
                if len(counted) >= cap:
                    waits.append(counted[-cap] + window - now if cap > 0 else 60.0)
        return min(max(waits), 60.0)

    def _attempt(self, line: DeliveryLine) -> None:
        """Try one message of this line once and decide what happens to it."""
        message = line.next_message(self._clock())
        sub = line.sub
        off = sub.waiting                 # then this is the trial message
        try:
            outcome = self._send(sub, message)
        except Exception as e:
            # Before anything was sent: _send answers for all that follows.
            outcome = Outcome(UNCHECKED, f"it could not be made ready ({type(e).__name__})",
                              own=True)
        if not sub.listening:
            return                        # deleted meanwhile: nothing brings it back
        now = self._clock()

        if outcome.kind == NO_ROOM:
            line.put_off(message, now, outcome.delay)
            if sub.enabled:
                sub.record_dropped("the webhook rate cap is reached, so messages wait for room")
            self._show(line)
            return
        if outcome.kind in (DROPPED, UNSENDABLE):
            line.finished_with(message, now)
            if outcome.kind == UNSENDABLE:
                error = scrub_url(outcome.error, sub.webhook_url)
                sub.record_unsendable(error)
                self._report_drop(f"unsendable {sub.subscription_id}",
                                  f"Webhook '{self._name(sub)}': a message was not sent, because "
                                  f"of a fault that trying again cannot mend: {error}")
            self._show(line)
            return
        message.tries += 1
        message.unsure += outcome.unsure

        if outcome.kind == SENT:
            line.got_through(message, now)       # first: nothing below may send it again
            failed_before = sub.stats["consecutive_failures"]
            sub.record_success(outcome.status, counted=message.counted)
            if off or message.held:
                self._logger.info(
                    f"Webhook '{self._name(sub)}' to {display_url(sub.webhook_url)} is getting "
                    f"through again" + (f" after {failed_before} failed messages in a row, and is "
                                        f"back on" if off else "")
                    + (f". {len(line.messages)} held message(s) follow." if line.messages else "."))
            self._show(line)
            self._save()
            self._maybe_expire(sub)
            return

        if outcome.kind == REFUSED:
            line.finished_with(message, now)
            self._fail(sub, outcome, off, lost=len(line.messages))
            self._show(line)
            return

        # A passing fault: a few quick tries, then the message is held.
        if message.tries <= self._max_retries and line.may_try_again_soon(message):
            line.try_again_soon(now, max(self._retry_base * (2 ** (message.tries - 1)),
                                         outcome.delay))
            self._logger.debug(f"webhook {sub.subscription_id}: attempt {message.tries} failed "
                               f"({scrub_url(outcome.error, sub.webhook_url)}); trying again")
            return
        first = not message.failed and not off
        if first and message.tries > 1:
            outcome = outcome._replace(error=f"{outcome.error} (after {message.tries} attempts)")
        # One message is one failure, however often it is tried. When nobody
        # could have got through, each further failure counts for the next
        # message waiting, so a burst in a short outage is not a run of five.
        failed: Optional[Message] = message
        if message.failed and not outcome.own:
            failed = next((m for m in line.messages if not m.counted), None)
        counts = (outcome.kind == PASSING and not off and failed is not None
                  and (failed is not message or not message.failed))
        if counts:
            self._record(sub, outcome, passing=True, counted=failed.counted)
            failed.counted = True
        else:
            error = scrub_url(outcome.error, sub.webhook_url)
            sub.record_retry_failed(error, http_status=outcome.status)
        self._let_go(line, line.hold(message, now, outcome.own))
        self._show(line)
        if counts:
            self._report_failure(sub, was_listening=True)
        elif first and outcome.kind == UNCHECKED:      # said once, and not counted
            self._logger.warning(f"Webhook '{self._name(sub)}': an event was not sent "
                                 f"because {error}. It is held and will be tried again.")
        else:
            self._logger.debug(f"webhook {sub.subscription_id}: still failing ({error})")
        self._save()

    def _send(self, sub: Any, message: Message) -> Outcome:
        """One attempt, from the firewall check to the receiver's answer."""
        event = message.event
        # 1. SEND-TIME firewall re-check (rebinding defence), before every attempt.
        try:
            allowlist = self._allowlist_provider()
            vetted = vet_url(sub.webhook_url, allowlist, resolve=True, made_before=True)
        except EgressMoved as e:
            return Outcome(PASSING, str(e))
        except EgressUnresolved as e:
            return Outcome(PASSING, f"the receiver's name could not be looked up: {e}")
        except EgressDenied as e:
            return Outcome(REFUSED, f"send-time egress check failed: {e}")
        except Exception as e:
            # A broken allow-list source, perhaps caught half-written.
            return Outcome(PASSING, f"the allow-list could not be read ({type(e).__name__})")

        # 2. body + size cap (measured on encoded bytes; over-cap => fail, never truncate-send)
        try:
            body = json.dumps(self._safe_payload(event.to_dict()), default=str).encode("utf-8")
        except Exception as e:
            return Outcome(UNCHECKED, f"it could not be checked for credentials "
                                      f"({type(e).__name__})", own=True)
        if len(body) > sub.max_body_bytes:
            return Outcome(UNSENDABLE, f"it is {len(body):,} bytes and the limit is "
                                       f"{sub.max_body_bytes:,}. Delete this one and create it "
                                       f"again with a larger max_body_bytes (at most "
                                       f"{MAX_MAX_BODY_BYTES:,})")

        # 3. GLOBAL rate cap — checked LAST of the pre-send gates so a token is
        # only spent on a request actually about to go on the wire (a request
        # dropped for egress/body never charges the shared budget), and once
        # for each message however often it is tried. The cap is SHARED across
        # subscriptions, so a drop here is NOT attributable to this
        # subscription's target — record it via record_dropped (no quarantine)
        # rather than record_failure, or one busy subscription could disable
        # otherwise-healthy ones by exhausting the global budget. A message
        # that has waited for its receiver waits a little longer; only a new one
        # is dropped.
        if not message.charged:
            if not self._rate_ok():
                if message.kept or sub.waiting:
                    return Outcome(NO_ROOM, delay=self._rate_room_in())
                sub.record_dropped("global webhook rate cap reached; delivery dropped")
                self._report_drop("rate", f"the webhook rate cap ({self._per_minute} a minute, "
                                          f"{self._per_day} a day) is reached, so events are "
                                          f"being dropped")
                return Outcome(DROPPED)
            message.charged = True

        # 4. sign, afresh each time: a receiver refuses an old timestamp
        ts = str(int(self._wall()))
        sig = hmac.new(sub.signing_key.encode("utf-8"), (ts + ".").encode("utf-8") + body, hashlib.sha256).hexdigest()
        headers = {
            "Content-Type": "application/json",
            "User-Agent": "ClaudeBridge-Webhook/1.0",
            "X-ClaudeBridge-Timestamp": ts,
            "X-ClaudeBridge-Signature": "sha256=" + sig,
            "X-Event-Id": getattr(event, "event_id", ""),
            "X-Event-Type": getattr(event, "event_type", ""),
            "X-Subscription-Id": sub.subscription_id,
        }
        if sub.auth_token:
            headers["Authorization"] = "Bearer " + sub.auth_token

        # 5. deliver to a PINNED, vetted ip
        try:
            answer = self._post_pinned(sub.webhook_url, [str(ip) for ip in vetted], headers,
                                       body, sub.verify_ssl)
        except NotSent as e:
            # A certificate that does not verify is one of these. It gets
            # renewed, and a wrong clock put right, so it may pass; nothing is
            # sent until it verifies.
            return Outcome(PASSING, f"delivery error: {e}")
        except (UnicodeError, ValueError, http.client.InvalidURL) as e:
            # A header or URL http.client refuses to send: the same
            # request fails the same way every time, so no retry.
            return Outcome(UNSENDABLE, f"delivery error: {e}")
        except Exception as e:
            # It went, and no answer came back.
            return Outcome(PASSING, f"delivery error: {e}", own=True, unsure=True)
        status = answer.status
        if 200 <= status < 300:
            return Outcome(SENT, status=status)
        if 300 <= status < 400:
            return Outcome(REFUSED, f"redirect ({status}) refused", status)
        if status >= 500 or status in _NOT_NOW:
            return Outcome(PASSING, f"receiver {status}", status,
                           retry_after_seconds(answer.retry_after, self._wall()),
                           own=status != 429, unsure=status not in _NOT_TAKEN)
        return Outcome(REFUSED, f"receiver {status}", status)      # 4xx — client error

    def _safe_payload(self, payload: Dict[str, Any]) -> Dict[str, Any]:
        """The event with credential-named state keys blanked and every known
        secret value replaced, as a tool reply would be."""
        payload = dict(payload)
        payload["state"] = blank(payload.get("state") or {})
        if self._redact is not None:
            payload = self._redact(payload)
        return finite_only(payload)

    @staticmethod
    def _name(sub: Any) -> str:
        return sub.description or sub.subscription_id

    def _record(self, sub: Any, outcome: Outcome, passing: bool, counted: bool = False) -> None:
        # Whatever raised, its text must not carry the URL's path or query
        # into the event log or last_error (audit E4).
        sub.record_failure(scrub_url(outcome.error, sub.webhook_url),
                           http_status=outcome.status, passing=passing, counted=counted)

    def _fail(self, sub: Any, outcome: Outcome, was_waiting: bool, lost: int) -> None:
        """A refusal: this message is finished with. When it was the trial of a
        webhook switched off for now, or the last of a run, it stays off."""
        was_on = sub.enabled
        self._record(sub, outcome, passing=False)
        self._report_failure(sub, was_on or was_waiting, lost)
        if outcome.status is not None:
            # The refusals made before anything is sent are not saved one by
            # one: under a storm each would rewrite the whole store.
            self._save()

    def _report_failure(self, sub: Any, was_listening: bool, lost: int = 0) -> None:
        """Say so in the event log: a WARNING for the event, and an ERROR once
        when the failure run switches the subscription off."""
        name = self._name(sub)
        held = ""
        if sub.enabled and sub.retry_at is not None:
            held = (f". {'It is' if sub.held == 1 else f'{sub.held} messages are'} held and will "
                    f"be tried again at {self._clock_time(sub.retry_at)}")
        self._logger.warning(f"Webhook '{name}' to {display_url(sub.webhook_url)}: "
                             f"delivery failed: {sub.stats.get('last_error')}{held}")
        if not was_listening or sub.enabled:
            return
        failed = sub.stats.get("consecutive_failures")
        menu = "Plugins > Claude Bridge > Re-enable Quarantined Event Webhooks"
        if sub.waiting:
            self._logger.error(
                f"Webhook '{name}' ({sub.subscription_id}) is switched off for now after "
                f"{failed} failed messages in a row. New messages are held, and one is sent as "
                f"a trial at {self._clock_time(sub.retry_at)}, then less and less often; when "
                f"one gets through the webhook comes back on and the rest follow. To try at "
                f"once, choose {menu}.")
        else:
            self._logger.error(
                f"Webhook '{name}' ({sub.subscription_id}) is switched off after "
                f"{failed} failed messages in a row, because the last was refused. "
                + (f"{lost} message(s) waiting behind it will not be sent. " if lost else "")
                + f"Put the receiver right, then choose {menu}.")
        if self._on_quarantined is not None:
            try:
                self._on_quarantined(sub)
            except Exception:
                self._logger.exception("on_quarantined callback failed (contained)")

    @staticmethod
    def _clock_time(when: Optional[float]) -> str:
        return time.strftime("%H:%M", time.localtime(when)) if when is not None else "the next message"

    def _maybe_expire(self, sub: Any) -> None:
        # Only SUCCESSFUL deliveries count toward max_fires — a flapping/failing
        # receiver must not self-delete the subscription via its failures.
        if sub.max_fires is not None and sub.stats["successful_fires"] >= sub.max_fires and self._on_expired:
            self._logger.info(f"webhook {sub.subscription_id} auto-expired after {sub.stats['fires']} fires")
            try:
                self._on_expired(sub)
            except Exception:
                self._logger.exception("on_expired callback failed")

    def _save(self) -> None:
        if self._persist:
            try:
                self._persist()
            except Exception:
                self._logger.exception("persist callback failed (contained)")

    # ------------------------------------------------------------------
    # IP-pinned POST
    # ------------------------------------------------------------------

    def _post_pinned(self, url: str, ips: Sequence[str], headers: Dict[str, str], body: bytes,
                     verify_ssl: bool) -> Answer:
        """POST to a pre-vetted IP. The TCP socket connects to one of `ips` (a
        single address is accepted too), trying each in turn until one accepts
        the connection, all within one deadline; TLS SNI and certificate
        validation use the URL's hostname (not the IP); no redirects. Only a
        failure to CONNECT moves on to the next address: once connected, the
        request may have been delivered, so a later failure is not retried
        against another address here. Raises NotSent when the whole message
        cannot have gone; anything else raised came after it went."""
        if isinstance(ips, str):
            ips = [ips]
        p = urlsplit(url)
        host = normal_host(p.hostname or "")
        port = p.port or (443 if p.scheme == "https" else 80)
        path = p.path or "/"
        if p.query:
            path += "?" + p.query

        # A DEADLINE, not just a socket timeout. settimeout bounds each recv, so
        # a receiver that dribbles a byte every few seconds keeps every single
        # call under the limit and holds this delivery open indefinitely. There
        # is one serial worker, so every other subscription queues behind it, and
        # stop()'s join budget — calculated from connect+total — then orphans the
        # worker on reload.
        deadline = self._clock() + self._total_timeout

        def _remaining() -> float:
            left = deadline - self._clock()
            if left <= 0:
                raise socket.timeout(
                    f"webhook delivery exceeded {self._total_timeout}s"
                )
            return left

        sock = None
        conn = http.client.HTTPConnection(host, port, timeout=self._total_timeout)
        try:
            try:
                sock = self._connect(ips, port, _remaining)
                sock.settimeout(_remaining())
                if p.scheme == "https":
                    ctx = ssl.create_default_context()
                    if not verify_ssl:
                        ctx.check_hostname = False
                        ctx.verify_mode = ssl.CERT_NONE
                    sock = ctx.wrap_socket(sock, server_hostname=host)   # SNI/cert = hostname
                conn.sock = _TimedSocket(sock, _remaining)              # pinned socket; no re-resolve
                send_headers = dict(headers)
                send_headers["Host"] = host_header(url)                 # makes request() skip its own
                conn.request("POST", path, body=body, headers=send_headers)
            except OSError as e:
                raise NotSent(str(e) or type(e).__name__) from e
            resp = conn.getresponse()
            answer = Answer(resp.status, resp.getheader("Retry-After"))
            # The status is the answer. The rest is listened to only so the
            # receiver is not cut off mid-sentence: for about a second, and a
            # bounded amount, and however it ends the answer stands.
            deadline = min(deadline, self._clock() + _DRAIN_SECONDS)
            read_budget = _RESPONSE_READ_CAP
            try:
                while read_budget > 0:
                    chunk = resp.read1(min(8192, read_budget))
                    if not chunk:
                        break
                    read_budget -= len(chunk)
            except (OSError, ValueError, http.client.HTTPException):
                pass
            return answer
        finally:
            conn.close()
            if sock is not None:
                try:
                    sock.close()
                except OSError:
                    pass

    def _connect(self, ips: Sequence[str], port: int, remaining: Callable[[], float]) -> Any:
        """A connection to the first of these addresses that accepts one."""
        last_error: Optional[BaseException] = None
        for ip in ips:
            # Outside the try: once the delivery deadline has passed this
            # raises, and no further address is tried.
            budget = min(self._connect_timeout, remaining())
            try:
                return socket.create_connection((ip, port), timeout=budget)
            except OSError as exc:          # refused, unreachable or timed out
                last_error = exc
                self._logger.debug(f"webhook: could not connect to {ip} ({exc}); "
                                   f"trying the next vetted address")
        raise last_error or OSError("no vetted address to connect to")
