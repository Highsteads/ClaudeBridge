#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    webhook_pushover_relay.py
# Description: A standalone receiver for ClaudeBridge Event Webhooks that verifies
#              the HMAC signature and relays the event to Pushover via Pushover's
#              own HTTP API — an INDEPENDENT alert path that keeps working even if
#              Indigo's in-house trigger/notification machinery is wedged. Built
#              for a leak-sensor subscription, but works for any subscription.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.1
#
# Usage:
#   python3 webhook_pushover_relay.py --port 9001 --signing-key <KEY>
#
# In Plugins > Claude Bridge > Configure, a relay on the Indigo Mac itself needs
# 127.0.0.1/32 in Egress allow-list and 127.0.0.1 in Plain-HTTP allow-list.
#
# Credentials are read from IndigoSecrets.py (the estate convention), once, when
# the relay starts:
#   PUSHOVER_USER_TOKEN  — your Pushover user key (already present)
#   PUSHOVER_APP_TOKEN   — a Pushover application/API token (create one at
#                          https://pushover.net/apps/build — takes a minute)
# If PUSHOVER_APP_TOKEN is absent the relay still runs and LOGS every verified
# event, but cannot send to Pushover until the app token is set and the relay
# started again.
#
# Each delivery is HMAC-verified with the subscription's signing key (shown once
# by webhook_create), so a forged POST is rejected. Runs over plain HTTP for a
# LAN/loopback receiver — keep it on the box / behind the LAN, and rely on the
# HMAC (not the transport) for authenticity.
#
# WHAT IT ANSWERS
# ---------------
# Claude Bridge keeps a message that was not taken and sends it again, so the
# relay says what became of each one and no alert is lost while Pushover, or the
# house's internet line, is away:
#   200  Pushover has it (or had it already: an event is never pushed twice)
#   503  Pushover could not be reached, or said "not now": try again
#   500  it went and no answer came back, so Pushover may have it: a few tries
#   424  Pushover refused it for good, for example a wrong token. Claude Bridge
#        then shows the webhook as failing, rather than as working
#   401  the signature is wrong

import argparse
import hashlib
import hmac
import json
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from collections import OrderedDict
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

MAX_SKEW_SECONDS = 300
MAX_BODY_BYTES   = 1024 * 1024
LATE_AFTER       = 180        # seconds; an older event says when it happened
REMEMBERED       = 10000      # event ids
_PUSHOVER_API    = "https://api.pushover.net/1/messages.json"
_PUSHOVER_WAIT   = 4          # seconds; Claude Bridge waits ten for the answer
_PUSHOVER_LENGTH = 1024       # characters; Pushover cuts off the rest

SENT, NOT_TAKEN, UNSURE, REFUSED, OFF = "sent", "not taken", "unsure", "refused", "off"
_ANSWERS = {SENT: 200, OFF: 200, NOT_TAKEN: 503, UNSURE: 500, REFUSED: 424}

# Read credentials from IndigoSecrets.py (per-key, never fatal if missing).
sys.path.insert(0, "/Library/Application Support/Perceptive Automation")
try:
    from IndigoSecrets import PUSHOVER_USER_TOKEN
except ImportError:
    PUSHOVER_USER_TOKEN = ""
try:
    from IndigoSecrets import PUSHOVER_APP_TOKEN
except ImportError:
    PUSHOVER_APP_TOKEN = ""


def send_pushover(title: str, message: str, priority: int = 0):
    """Hand one message to Pushover. Returns (what became of it, why)."""
    if not (PUSHOVER_USER_TOKEN and PUSHOVER_APP_TOKEN):
        return OFF, "only logged (set PUSHOVER_APP_TOKEN in IndigoSecrets.py)"
    data = urllib.parse.urlencode({
        "token": PUSHOVER_APP_TOKEN,
        "user": PUSHOVER_USER_TOKEN,
        "title": title[:250],
        "message": message[:_PUSHOVER_LENGTH],
        "priority": str(priority),
    }, errors="replace").encode("ascii")
    try:
        req = urllib.request.Request(_PUSHOVER_API, data=data, method="POST")
        with urllib.request.urlopen(req, timeout=_PUSHOVER_WAIT) as resp:
            code = resp.getcode()
    except urllib.error.HTTPError as e:
        not_now = e.code == 429 or e.code >= 500
        return NOT_TAKEN if not_now else REFUSED, f"Pushover answered {e.code}{_reasons(e)}"
    except urllib.error.URLError as e:
        # The connection was never made, so Pushover cannot have the message.
        return NOT_TAKEN, f"Pushover could not be reached ({e.reason})"
    except Exception as e:
        return UNSURE, f"no answer from Pushover ({type(e).__name__})"
    return (SENT, "") if code == 200 else (UNSURE, f"Pushover answered {code}")


def _reasons(answer) -> str:
    """Pushover's own words for a refusal, such as 'application token is invalid'."""
    try:
        errors = json.loads(answer.read(4096)).get("errors") or []
        return ": " + "; ".join(str(e) for e in errors)[:200] if errors else ""
    except Exception:
        return ""


def when_it_happened(event) -> str:
    """'' for an event that arrives at once, else a sentence with its time: one
    that was held while the line was down must not read as if it were now."""
    try:
        happened = datetime.fromisoformat(event["timestamp"]).astimezone()
    except (KeyError, TypeError, ValueError):
        return ""
    if time.time() - happened.timestamp() < LATE_AFTER:
        return ""
    clock = happened.strftime("%I:%M%p").lstrip("0").lower()
    day = "" if happened.date() == datetime.now().date() else happened.strftime(" on %A")
    return f"This happened at {clock}{day} and could not be sent until now."


def with_time(text: str, when: str) -> str:
    """The sentence at the end, inside the length Pushover shows."""
    return f"{text[:_PUSHOVER_LENGTH - len(when) - 1]}\n{when}" if when else text


class Handled:
    """Which events are finished with, and which are being sent now. Claude
    Bridge sends an event again when it had no answer in time, and that must not
    become a second push."""

    def __init__(self):
        self._lock = threading.Lock()
        self._done = OrderedDict()
        self._busy = set()

    def begin(self, event_id) -> str:
        with self._lock:
            if event_id in self._done:
                return "done"
            if event_id in self._busy:
                return "busy"
            self._busy.add(event_id)
            return "new"

    def end(self, event_id, finished: bool) -> None:
        with self._lock:
            self._busy.discard(event_id)
            if finished:
                self._done[event_id] = True
                while len(self._done) > REMEMBERED:
                    self._done.popitem(last=False)


def make_handler(signing_keys):
    """signing_keys: list of bytes — a delivery is accepted if it verifies under
    ANY of them (one relay can serve several subscriptions)."""
    handled = Handled()

    class Relay(BaseHTTPRequestHandler):
        timeout = 15          # seconds for a caller that stops half-way

        def log_message(self, *a):
            pass

        def do_POST(self):
            body = self._body()
            if body is None:
                self._answer(400, "no usable Content-Length")
                return
            ok, reason = self._verify(self.headers.get("X-ClaudeBridge-Timestamp", ""),
                                      self.headers.get("X-ClaudeBridge-Signature", ""), body)
            if not ok:
                say(f"[REJECTED] {reason}")
                self._answer(401, "rejected")
                return
            try:
                event = json.loads(body)
            except ValueError:
                event = None
            event = event if isinstance(event, dict) else {}

            event_id = str(event.get("event_id") or "")
            state = handled.begin(event_id) if event_id else "new"
            if state == "done":
                self._answer(200, "dup")
                return
            if state == "busy":
                self._answer(503, "still sending it")
                return
            became = UNSURE
            try:
                became, why = self._relay(event)
            finally:
                if event_id:
                    handled.end(event_id, finished=_ANSWERS[became] == 200)
            self._answer(_ANSWERS[became], why or "ok")

        def _relay(self, event):
            human = event.get("human")
            human = human if isinstance(human, dict) else {"summary": human}
            title = str(human.get("title") or event.get("event_type") or "Indigo event")
            summary = str(human.get("summary") or json.dumps(event.get("state", {})))
            # Leak/security events get high priority so they break through quiet hours.
            priority = 1 if "leak" in (title + summary).lower() else 0
            text = with_time(summary, when_it_happened(event))
            became, why = send_pushover(f"Indigo: {title}", text, priority)
            say(f"{title} | {summary} | pushover={became}{': ' + why if why else ''}")
            return became, why

        def _body(self):
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return None
            return self.rfile.read(length) if 0 <= length <= MAX_BODY_BYTES else None

        def _answer(self, code, text):
            said = text.encode("utf-8", "replace")
            self.send_response(code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(said)))
            self.end_headers()
            self.wfile.write(said)

        def _verify(self, ts, sig, body):
            if not ts or not sig:
                return False, "missing signature headers"
            try:
                if abs(time.time() - int(ts)) > MAX_SKEW_SECONDS:
                    return False, "stale timestamp"
            except ValueError:
                return False, "bad timestamp"
            for key in signing_keys:
                expected = "sha256=" + hmac.new(key, ts.encode() + b"." + body,
                                                hashlib.sha256).hexdigest()
                if hmac.compare_digest(sig.encode("utf-8", "replace"), expected.encode()):
                    return True, ""
            return False, "HMAC mismatch (no configured key matched)"

    return Relay


def say(text: str) -> None:
    """One line, written at once. When the output is a file, as it is for a
    LaunchAgent, Python keeps lines back until it has several thousand
    characters of them, and the log looked empty for months."""
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {text}", flush=True)


def main():
    ap = argparse.ArgumentParser(description="ClaudeBridge webhook -> Pushover relay")
    ap.add_argument("--port", type=int, default=9001)
    ap.add_argument("--host", default="127.0.0.1")
    ap.add_argument("--signing-key", action="append", default=[], dest="signing_keys",
                    help="subscription signing key; repeat for multiple subscriptions")
    ap.add_argument("--keys-file", help="file with one signing key per line (keeps keys off the cmdline)")
    args = ap.parse_args()
    keys = [k.encode() for k in args.signing_keys]
    if args.keys_file:
        with open(args.keys_file, encoding="utf-8") as f:
            keys += [ln.strip().encode() for ln in f if ln.strip()]
    if not keys:
        sys.exit("no signing keys supplied (use --signing-key or --keys-file)")
    sys.stdout.reconfigure(errors="backslashreplace")     # an odd name must not stop an alert
    srv = ThreadingHTTPServer((args.host, args.port), make_handler(keys))
    pushover_state = "ENABLED" if (PUSHOVER_USER_TOKEN and PUSHOVER_APP_TOKEN) else "log-only (no PUSHOVER_APP_TOKEN)"
    say(f"Webhook->Pushover relay on http://{args.host}:{srv.server_port}/  | Pushover: {pushover_state}")
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        srv.shutdown()


if __name__ == "__main__":
    main()
