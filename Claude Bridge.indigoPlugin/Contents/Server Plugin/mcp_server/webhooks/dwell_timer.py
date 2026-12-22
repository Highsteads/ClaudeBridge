"""
Dwell timers for duration-gated subscriptions.

When a subscription sets `duration_seconds`, the matched condition must HOLD for
that long before the webhook fires ("garage open for 10 minutes"). Each pending
dwell is keyed by subscription+entity; if the condition reverts before it runs
out, it is cancelled and nothing fires.

One thread serves them all, however many are pending: a webhook that watches
every device used to start a sleeping thread for each device that met its
condition. The thread starts with the first dwell and ends when none is left.

Pending dwells are intentionally NOT persisted — on a plugin restart they simply
re-arm the next time the condition transitions into match. Original ClaudeBridge
implementation, stdlib only.
"""

import heapq
import itertools
import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple

# The longest single wait. Condition.wait refuses a very long one, and a stored
# webhook may hold a dwell of years.
_LONGEST_WAIT = 3600.0


class DwellTimerQueue:
    """Tracks pending dwells and calls back when one runs out."""

    def __init__(
        self,
        on_elapsed: Callable[[Any, Any], None],
        logger: Optional[logging.Logger] = None,
        clock: Callable[[], float] = time.monotonic,
    ):
        """
        Args:
            on_elapsed: called as on_elapsed(subscription, event) when a dwell
                        completes without being cancelled.
            logger: optional logger.
            clock: seconds that only go forward.
        """
        self._on_elapsed = on_elapsed
        self._logger = logger or logging.getLogger(__name__)
        self._clock = clock
        # key -> (number, subscription, event). The heap holds (due, number,
        # key); an entry whose number is no longer the key's was cancelled.
        self._pending: Dict[str, Tuple[int, Any, Any]] = {}
        self._heap: List[Tuple[float, int, str]] = []
        self._numbers = itertools.count()
        self._changed = threading.Condition()
        self._thread: Optional[threading.Thread] = None

    @staticmethod
    def _key(subscription_id: str, entity_id: Any) -> str:
        return f"{subscription_id}:{entity_id}"

    def start(self, subscription: Any, event: Any, seconds: int, entity_id: Any) -> None:
        """Arm a dwell. If one is already pending for this subscription+entity,
        leave it running (the condition was already matching) rather than
        restarting the clock."""
        key = self._key(subscription.subscription_id, entity_id)
        with self._changed:
            if key in self._pending:
                self._see_thread()
                return
            number = next(self._numbers)
            self._pending[key] = (number, subscription, event)
            heapq.heappush(self._heap, (self._clock() + seconds, number, key))
            self._see_thread()
            self._changed.notify()
        self._logger.debug(f"Dwell timer armed: {key} ({seconds}s)")

    def _see_thread(self) -> None:
        """Start the one thread if it is not running. Called with the lock
        held. One that will not start is tried again with the next dwell, and
        nothing pending is dropped: a late message beats a lost one."""
        if self._thread is not None and self._thread.is_alive():
            return
        thread = threading.Thread(target=self._run, name="webhook-dwell", daemon=True)
        try:
            thread.start()
        except RuntimeError as exc:
            self._logger.warning(f"The thread that times webhooks could not be started ({exc}), so "
                                 f"{len(self._pending)} waiting for a state to last may be late. "
                                 f"It is tried again with the next one")
            return
        self._thread = thread

    def cancel(self, subscription_id: str, entity_id: Any) -> None:
        """Cancel a pending dwell (the condition reverted before it ran out)."""
        key = self._key(subscription_id, entity_id)
        if self._drop([key]):
            self._logger.debug(f"Dwell timer cancelled: {key}")

    def cancel_subscription(self, subscription_id: str) -> None:
        """Cancel every pending dwell belonging to a subscription. Needed for
        wildcard subs (entity_id=None) whose dwells are keyed by the actual
        per-event entity id, so a single (sub_id, entity_id) cancel can't reach
        them — without this they'd orphan and could fire after delete()."""
        prefix = f"{subscription_id}:"
        with self._changed:
            keys = [k for k in self._pending if k.startswith(prefix)]
        dropped = self._drop(keys)
        if dropped:
            self._logger.debug(f"Cancelled {dropped} dwell timer(s) for {subscription_id}")

    def cancel_all(self) -> None:
        """Cancel every pending dwell (called on shutdown)."""
        with self._changed:
            keys = list(self._pending)
        dropped = self._drop(keys)
        if dropped:
            self._logger.debug(f"Cancelled {dropped} pending dwell timers")

    def pending(self) -> int:
        with self._changed:
            return len(self._pending)

    def _drop(self, keys) -> int:
        with self._changed:
            dropped = sum(self._pending.pop(k, None) is not None for k in keys)
            # A door that opens and shuts all day under a week's dwell would
            # leave its cancelled entries here for a week.
            if len(self._heap) > 2 * len(self._pending) + 32 or not self._pending:
                self._heap = [e for e in self._heap if self._is_live(e)]
                heapq.heapify(self._heap)
            self._changed.notify()
        return dropped

    def _is_live(self, entry: Tuple[float, int, str]) -> bool:
        _, number, key = entry
        held = self._pending.get(key)
        return held is not None and held[0] == number

    def run_due(self, now: Optional[float] = None) -> int:
        """Call back for every dwell that has run out by `now`. Returns how many."""
        count = 0
        while True:
            with self._changed:
                while self._heap and not self._is_live(self._heap[0]):
                    heapq.heappop(self._heap)
                if not self._heap or self._heap[0][0] > (self._clock() if now is None else now):
                    return count
                _, _, key = heapq.heappop(self._heap)
                _, subscription, event = self._pending.pop(key)
            count += 1
            try:
                self._on_elapsed(subscription, event)
            except Exception:
                self._logger.exception(f"Dwell callback failed for {key}")

    def _run(self) -> None:
        while True:
            self.run_due()
            with self._changed:
                if not self._pending:
                    self._thread = None          # start() makes another when it is needed
                    return
                left = self._heap[0][0] - self._clock()
                if left > 0:
                    self._changed.wait(min(left, _LONGEST_WAIT))
