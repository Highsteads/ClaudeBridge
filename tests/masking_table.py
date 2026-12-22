#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    masking_table.py
# Description: One list of names and values with the answer expected of the
#              credential rule, used by the tests of everything that asks it:
#              device props and states, plugin settings, automation details,
#              the event log line, the change log, history and the redactor.
# Author:      CliveS & Claude Opus 5.6
# Date:        22-12-2026
# Version:     1.0
#
# (name, value, hidden as a setting, as a state, as an action's field).
# A history column is asked as a state, in lower case, as the SQL Logger
# stores it. Every value here is made up.

import pytest

LONG = "zq7-Made-Up-Value-19"

NAMES = [
    # plain credential words
    ("password",        LONG,   True,  True,  True),
    ("serverPassword",  LONG,   True,  True,  True),
    ("clientSecret",    LONG,   True,  True,  True),
    ("api_key",         LONG,   True,  True,  True),
    ("privateKey",      LONG,   True,  True,  True),
    ("authorization",   LONG,   True,  True,  True),
    ("authorizationHeader", LONG, True, True, True),
    ("authorization_header", LONG, True, True, True),
    ("signature",       LONG,   True,  False, True),
    ("authHeader",      LONG,   True,  True,  True),
    ("networkKey",      LONG,   True,  True,  True),
    ("keys",            LONG,   True,  False, True),
    ("userPin",         "4821", True,  True,  True),
    ("userPin",         4821,   True,  True,  True),
    ("basicAuth",       LONG,   True,  False, True),
    # run together
    ("wifipass",        LONG,   True,  True,  True),
    ("mqttpass",        LONG,   True,  True,  True),
    ("dbpwd",           LONG,   True,  True,  True),
    ("smtpkey",         LONG,   True,  True,  True),
    ("WPAkey",          LONG,   True,  True,  True),
    ("MQTTpw",          LONG,   True,  True,  True),
    ("WIFIPASS",        LONG,   True,  True,  True),
    ("DBPWD",           LONG,   True,  True,  True),
    ("gatewaypsk",      LONG,   True,  True,  True),
    ("nvrpwd",          LONG,   True,  True,  True),
    # HomeKit
    ("qrCode",          LONG,   True,  True,  True),
    ("qr_code",         LONG,   True,  True,  True),
    ("setupCode",       "123-45-678", True, True, True),
    ("setupUri",        LONG,   True,  True,  True),
    ("setupPayload",    LONG,   True,  True,  True),
    ("xhm",             LONG,   True,  True,  True),
    ("pincode",         "123-45-678", True, True, True),
    ("pairingCode",     "123-45-678", True, True, True),
    ("homekitPin",      "123-45-678", True, True, True),
    ("homekitpin",      "123-45-678", True, True, True),
    ("pairing_code",    "123-45-678", True, True, True),
    ("pairCode",        "4821", True,  True,  True),
    ("installCode",     LONG,   True,  True,  True),
    # one token is hidden whatever it holds; a count of them is shown
    ("accessToken",     1234,   True,  True,  True),
    ("accessToken",     "1234", True,  True,  True),
    ("apiToken",        987654321, True, True, True),
    ("pushoverToken",   LONG,   True,  True,  True),
    ("happyHourTokens", 4,      False, False, False),
    ("happyHourTokens", "4",    False, False, False),
    ("happyHourTokensRequired", "2", False, False, False),
    ("maxTokens",       2048,   False, False, False),
    ("tokensUsed",      311,    False, False, False),
    ("tokensToday",     7,      False, False, False),
    ("tokenCount",      3,      False, False, False),
    ("happyHourTokens", LONG,   True,  True,  True),
    # a door's, a lock's or an alarm's code in any settings; a code that says
    # no more than that only in an action's
    ("code",            "4821", False, False, True),
    ("newCode",         "4821", False, False, True),
    ("userCode",        "4821", True,  False, True),
    ("lockCode",        4821,   True,  False, True),
    ("keypadCode",      "4821", True,  False, True),
    ("usercode",        "4821", True,  False, True),
    ("door_code",       "4821", True,  False, True),
    ("alarmCode",       4821,   True,  False, True),
    ("accessCodes",     "4821", True,  False, True),
    ("disarmcode",      "4821", True,  False, True),
    ("irCode",          "26 00 48", False, False, False),
    ("rf_code",         "b2 05 4c", False, False, False),
    ("pin",             "4821", True,  False, True),
    ("countryCode",     "GB",   False, False, False),
    ("postCode",        "AB1 2CD", False, False, False),
    ("postcode",        "AB1 2CD", False, False, False),
    ("zipCode",         "90210", False, False, False),
    ("errorCode",       "17",   False, False, False),
    ("statusCode",      200,    False, False, False),
    ("colourCode",      "ff8800", False, False, False),
    ("sourceCode",      "x = 1", False, False, False),
    # ordinary names that only look like one
    ("signal",          -61,    False, False, False),
    ("wifiSignal",      "good", False, False, False),
    ("signalThreshold", -70,    False, False, False),
    ("RSSI",            -61,    False, False, False),
    ("bypass",          "off",  False, False, False),
    ("bypassActive",    "yes",  False, False, False),
    ("hotkeys",         "F5",   False, False, False),
    ("hotKey",          "F5",   False, False, False),
    ("compass",         "NNE",  False, False, False),
    ("monkey",          "puzzle", False, False, False),
    ("keypad",          "front", False, False, False),
    ("keyboard",        "uk",   False, False, False),
    ("keepalive",       60,     False, False, False),
    ("pinned",          "yes",  False, False, False),
    ("pingInterval",    30,     False, False, False),
    ("spinUp",          3,      False, False, False),
    ("gpioPin",         4,      False, False, False),
    ("ledPin",          13,     False, False, False),
    ("triggerPin",      5,      False, False, False),
    ("shortKeys",       "F6",   False, False, False),
    ("arrowKey",        "up",   False, False, False),
    ("userPinCount",    2,      True,  False, True),
    ("authorised",      "yes",  False, False, False),
    ("authMode",        "basic", False, False, False),
    ("design",          "oak",  False, False, False),
    ("assigned",        "hall", False, False, False),
    ("assignedRoom",    "hall", False, False, False),
    ("barcode",         "50123", False, False, False),
    ("brightness",      80,     False, False, False),
    ("passengers",      2,      False, False, False),
    ("keyCount",        3,      True,  False, True),
    ("pinState",        "high", True,  False, True),
]

M = "********"
QR = "X-HM://0023ISYWYMADE"

# (text, what is left of it). A text that holds nothing stays as it is.
TEXTS = [
    ("rtsp://user:pa/ss@example.com/stream",   f"rtsp://{M}@example.com/stream"),
    ("rtsp://user:12345@example.com/stream",   f"rtsp://{M}@example.com/stream"),
    ("rtsp://user:p#s?s@example.com/stream",   f"rtsp://{M}@example.com/stream"),
    ("rtsp://user@example.com:554/stream",     f"rtsp://{M}@example.com:554/stream"),
    ("https://abc123@example.com/hook",        f"https://{M}@example.com/hook"),
    ("https://abc123@example.com:81/x:y@z",    f"https://{M}@example.com:81/x:y@z"),
    ("mqtt://me@example.com:pw-1@192.0.2.7",   f"mqtt://{M}@192.0.2.7"),
    ("redis://:secret@192.0.2.7:6379",         f"redis://{M}@192.0.2.7:6379"),
    ("see rtsp://a:b1@example.com/1 and rtsp://c:d2@example.com/2",
     f"see rtsp://{M}@example.com/1 and rtsp://{M}@example.com/2"),
    ("https://example.com/v1?key=abc123&q=London",  f"https://example.com/v1?key={M}&q=London"),
    ("https://example.com/v1?q=London&api_key=abc", f"https://example.com/v1?q=London&api_key={M}"),
    ("https://example.com/v1?token=1234",      f"https://example.com/v1?token={M}"),
    ("https://example.com/v1?appid=abc123",    f"https://example.com/v1?appid={M}"),
    ("https://example.com/v1?sig=ab1&unit=c",  f"https://example.com/v1?sig={M}&unit=c"),
    ("https://example.com/v1?authkey=ab1",     f"https://example.com/v1?authkey={M}"),
    ("https://example.com/v1?signature=ab1",   f"https://example.com/v1?signature={M}"),
    ("https://example.com/v1?api-key=ab1&unit=c", f"https://example.com/v1?api-key={M}&unit=c"),
    ("https://example.com/v1?x-hub-key=a&u=1", f"https://example.com/v1?x-hub-key={M}&u=1"),
    ("https://example.com/cb#access_token=ab", f"https://example.com/cb#access_token={M}"),
    ("Server=db;Uid=me;Password=pw-1;Port=5",  f"Server=db;Uid=me;Password={M};Port=5"),
    ("Server=db; Uid=me; Password=pw-1;",      f"Server=db; Uid=me; Password={M};"),
    ("Server=db;    Password=pw-1",            f"Server=db;    Password={M}"),
    ("Password=pw-1;Server=db",                f"Password={M};Server=db"),
    ("password=pw-1",                          f"password={M}"),
    ("wget --password=pw-1 http://example.com", f"wget --password={M} http://example.com"),
    ("X-Api-Key=ab1&unit=c",                   f"X-Api-Key={M}&unit=c"),
    ("X-Api-Key: ab&c1",                       f"X-Api-Key: {M}"),
    ("Authorization: JWT abc.def",             f"Authorization: JWT {M}"),
    ("Authorization: ApiKey ab1",              f"Authorization: ApiKey {M}"),
    ("Authorization: Unheard-Of ab1 cd2",      f"Authorization: {M}"),
    ("Authorization: ab1",                     f"Authorization: {M}"),
    ("Authorization: AWS4-HMAC-SHA256 Credential=ab1/x, Signature=cd2",
     f"Authorization: AWS4-HMAC-SHA256 {M}"),
    ('Authorization: Digest username="bob", response="ab1"\nHost: example.com',
     f"Authorization: Digest {M}\nHost: example.com"),
    ("""-H 'Authorization: Digest username="bob", response="ab1"' -v""",
     f"-H 'Authorization: Digest {M}' -v"),
    (r'''-H "Authorization: Digest username=\"bob\", response=\"ab1\"" -v''',
     f'-H "Authorization: Digest {M}" -v'),
    ("{'Authorization': 'Token ab1', 'Accept': 'text/html'}",
     "{'Authorization': 'Token " + M + "', 'Accept': 'text/html'}"),
    ('h["Authorization"] = "Basic ab1"; go()', f'h["Authorization"] = "Basic {M}"; go()'),
    ("get(u, Authorization=ab1, timeout=5)",   f"get(u, Authorization={M}, timeout=5)"),
    ("-H 'Authorization: ApiKey a1' -H 'Authorization: JWT b2'",
     f"-H 'Authorization: ApiKey {M}' -H 'Authorization: JWT {M}'"),
    ("Proxy-Authorization: Basic ab1",         f"Proxy-Authorization: Basic {M}"),
    ("Authorization: Bearer abc.def-123",      f"Authorization: Bearer {M}"),
    ("Authorization: Basic dXNlcjpwYXNz",      f"Authorization: Basic {M}"),
    ("-H 'X-Api-Key: abc123' -v",              f"-H 'X-Api-Key: {M}' -v"),
    ("curl -u admin:pw-1 http://example.com/", f"curl -u {M} http://example.com/"),
    ("curl -s --user 'admin:my pw' http://example.com/",
     f"curl -s --user {M} http://example.com/"),
    ("curl --proxy-user admin:pw-1 http://example.com/",
     f"curl --proxy-user {M} http://example.com/"),
    ("rtsps://ab1@example.com:322/1",          f"rtsps://{M}@example.com:322/1"),
    ("curl -su admin:pw-1 http://example.com/", f"curl -su {M} http://example.com/"),
    (QR,                                       M),
    (f"Pair with {QR} now",                    f"Pair with {M} now"),
    ('{"host": "a", "password": "pw-1"}',      '{"host": "a", "password": "' + M + '"}'),
    # nothing to hide
    ("ssh://user@host",                        None),
    ("mailto:someone@example.com",             None),
    ("https://maps.example.com/@51.48,0.00,15z", None),
    ("https://example.com/@user:abc/post",     None),
    ("http://host:8080/path?email=a@example.com", None),
    ("http://[::1]:8080/@x",                   None),
    ("https://example.com/v1?max_tokens=100&sort=asc", None),
    ("http://host:8080?email=a@example.com",   None),
    ("headers = {'Authorization': f'Bearer {key}'}", None),
    ('headers = {"Authorization": "Bearer " + key}', None),
    ("h = {'Authorization': 'Token ' + key}",  None),
    ("h = {'Authorization': 'Token %s' % key}", None),
    ("h = {'X-Auth-Token': 'Bearer ' + key}",  None),
    ("h = {'X-Api-Key': f'{key}'}",            None),
    ("u = 'https://example.com/v1?pin=%s' % pin", None),
    ("x = 1; tokens = 2; key=name",            None),
    ("mode=password",                          None),
    ("sort-key: 5",                            None),
    ("https://example.com/?token={token}",     None),
    ("import os;key=name",                     None),
    ("sent Bearer abcdef0123456789abcdef on",  f"sent Bearer {M} on"),
    ("the bearer of this ticket",              None),
    ("authorised: yes; signal: good",          None),
    ("x = 1; y = 2",                           None),
    ("[12:00] all well",                       None),
]
TEXTS = [(text, text if left is None else left) for text, left in TEXTS]

SETTING, STATE, ACTION = 2, 3, 4


def names(column, only=None):
    """pytest parameters (name, value, hidden) for one kind of name."""
    return [pytest.param(row[0], row[1], row[column], id=f"{row[0]}={row[1]!r:.12}")
            for row in NAMES if only is None or row[column] is only]


def texts():
    return [pytest.param(text, left, id=text[:44]) for text, left in TEXTS]
