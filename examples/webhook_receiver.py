#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    webhook_receiver.py
# Description: A tiny, dependency-free reference receiver for ClaudeBridge's
#              outbound Event Webhooks. It listens for the signed POSTs the plugin
#              sends, VERIFIES the HMAC-SHA256 signature against your subscription's
#              signing key, and prints each event. Use it to see the feature working
#              end to end, or as the starting point for your own handler.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.1
#
# Usage:
#   python3 webhook_receiver.py --port 9000 --signing-key <KEY-FROM-webhook_create>
#
# Then register a subscription pointed at this machine, e.g. (via Claude):
#   webhook_create(webhook_url="http://127.0.0.1:9000/hook", entity_type="device",
#                  entity_id=123456789, conditions={"onState": true})
# The signing key is shown ONCE in the webhook_create result — paste it above.
#
# This example serves PLAIN HTTP, so its address needs two entries in Plugins >
# Claude Bridge > Configure. For a receiver on the Indigo Mac itself:
#   Egress allow-list:      127.0.0.1/32
#   Plain-HTTP allow-list:  127.0.0.1
# and for one elsewhere at home its own address in both, such as 192.168.1.50/32.
# For a real deployment put this behind a TLS-terminating reverse proxy, or extend it
# with ssl.SSLContext.wrap_socket. Verifying the HMAC is what actually proves the
# request came from your plugin — TLS protects it in transit.

import argparse
import hashlib
import hmac
import json
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

# How old a signed timestamp may be before we reject it (replay protection).
MAX_SKEW_SECONDS = 300
MAX_BODY_BYTES = 1024 * 1024


def make_handler(signing_key: bytes):
    seen_event_ids = {}      # finished with — the same event can arrive again

    class WebhookReceiver(BaseHTTPRequestHandler):
        def log_message(self, *args):
            pass  # quiet the default access log

        def do_POST(self):
            try:
                length = int(self.headers.get("Content-Length", ""))
            except ValueError:
                length = -1
            if not 0 <= length <= MAX_BODY_BYTES:
                self._answer(400, b"no usable Content-Length")
                return
            body = self.rfile.read(length)

            ts = self.headers.get("X-ClaudeBridge-Timestamp", "")
            sig = self.headers.get("X-ClaudeBridge-Signature", "")

            ok, reason = self._verify(ts, sig, body)
            if not ok:
                print(f"[REJECTED] {reason}", flush=True)
                self._answer(401, b"signature rejected")
                return

            try:
                event = json.loads(body)
            except ValueError:
                event = None
            if not isinstance(event, dict):
                event = {"_raw": body.decode("utf-8", "replace")}

            # A message sent again has the same event_id: say it has arrived, but
            # don't act on it twice.
            eid = event.get("event_id")
            if eid and eid in seen_event_ids:
                print(f"[DUP] event_id={eid} already seen — skipping", flush=True)
                self._answer(200, b"ok (dup)")
                return

            # Your own work goes in _act. Answer 200 only once it is done: with
            # any other answer Claude Bridge keeps the message and sends it again
            # (503: nothing was done, 500: something may have been).
            try:
                self._act(event)
            except Exception as exc:
                print(f"[FAILED] {type(exc).__name__}: {exc}", flush=True)
                self._answer(500, b"failed")
                return
            if eid:
                seen_event_ids[eid] = True
                if len(seen_event_ids) > 10000:
                    seen_event_ids.pop(next(iter(seen_event_ids)), None)
            self._answer(200, b"ok")

        def _act(self, event):
            human = event.get("human") or {}
            print(f"[OK] {event.get('event_type', '?')} | "
                  f"{human.get('summary') or human.get('title') or ''} | "
                  f"event_id={event.get('event_id', '?')}")
            print(json.dumps(event, indent=2))
            print("-" * 60, flush=True)

        def _answer(self, code: int, text: bytes):
            self.send_response(code)
            self.send_header("Content-Length", str(len(text)))
            self.end_headers()
            self.wfile.write(text)

        def _verify(self, ts: str, sig: str, body: bytes):
            if not ts or not sig:
                return False, "missing signature headers"
            try:
                skew = abs(time.time() - int(ts))
            except ValueError:
                return False, "bad timestamp"
            if skew > MAX_SKEW_SECONDS:
                return False, f"stale timestamp (skew {skew:.0f}s)"
            expected = "sha256=" + hmac.new(
                signing_key, ts.encode() + b"." + body, hashlib.sha256
            ).hexdigest()
            # constant-time compare
            if not hmac.compare_digest(sig.encode("utf-8", "replace"), expected.encode()):
                return False, "HMAC mismatch (wrong signing key?)"
            return True, ""

    return WebhookReceiver


def main():
    ap = argparse.ArgumentParser(description="ClaudeBridge webhook reference receiver")
    ap.add_argument("--port", type=int, default=9000)
    ap.add_argument("--host", default="0.0.0.0")
    ap.add_argument("--signing-key", required=True,
                    help="the signing key shown once by webhook_create")
    args = ap.parse_args()

    handler = make_handler(args.signing_key.encode("utf-8"))
    server = ThreadingHTTPServer((args.host, args.port), handler)
    print(f"Listening for ClaudeBridge webhooks on http://{args.host}:{args.port}/  "
          f"(Ctrl-C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopping.")
        server.shutdown()


if __name__ == "__main__":
    main()
