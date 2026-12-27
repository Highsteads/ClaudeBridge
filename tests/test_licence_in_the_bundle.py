#! /usr/bin/env python
# -*- coding: utf-8 -*-
# Filename:    test_licence_in_the_bundle.py
# Description: What people download is the bundle, so the licence has to be in
#              it, with the copyright line of the plugin this one started from.
#              The MIT licence asks for that in every copy.
# Author:      CliveS & Claude Opus 5.6
# Date:        27-12-2026
# Version:     1.0

import os

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def _read(*parts):
    with open(os.path.join(ROOT, *parts), encoding="utf-8") as fh:
        return fh.read()


def test_the_bundle_holds_the_licence_word_for_word():
    text = _read("Claude Bridge.indigoPlugin", "Contents", "LICENSE")
    assert text == _read("LICENSE")
    assert text.startswith("MIT License") and "CliveS" in text and "Michael Lamoureux" in text
