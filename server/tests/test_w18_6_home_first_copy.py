# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Every operator-facing position-unknown line says "press Home" before it says
"hold a pad key" (#1464, item 3 of its fix shape).

After a power loss the AM5 reports home wherever the tube is, and the driver
latches the position unknown. Until #1464 every line the operator reads in that
state said to hold a pad key and bring the tube home BY EYE, because the
protocol doc claimed the AM5 had no home sensor. It has one: Home sends the
mount's own go-home (``:hC#``) and a home that ends on the sensor clears the
latch (test_1464_am5_home_sensor.py). A remote owner reading "go and steer the
tube by eye" is the defect, so the lines name Home first; the by-eye route
stays as the fallback for a home that did not confirm.

Two kinds of test, because the lines live in about twenty places:

- the named constants, each checked for the order Home, Trust position, pad key
  (the conftest-free, import-only half);
- a token scan of every string literal in ``astrodeck`` that mentions a pad key
  and is not a docstring: each must say "Home" earlier, or be on the short
  allow-list of fragments that are themselves the by-eye fallback AFTER a home
  that did not confirm. A new line that sends the operator to the pad without
  Home first fails here, wherever it is written.

Mutants (each applied to a byte backup, run with -n0, restored and checked):
``m1_detail_without_home`` (``POSITION_UNKNOWN_MOTION_DETAIL`` back to the
pre-#1464 words) and ``m2_safe_order_without_home``
(``POSITION_UNKNOWN_SAFE_ORDER`` back to the pre-#1464 words) are killed by
``test_the_named_lines_press_home_before_the_pad_key``; ``m3_dawn_line_without_home``
(``dawn_park.POSITION_UNKNOWN_LINE`` back to the pre-#1464 words) is killed by
both tests (the scan also catches a line nobody has put on the named list).
"""
from __future__ import annotations

import ast
import io
import pathlib
import tokenize

import pytest

import astrodeck
from astrodeck import dawn_park, mount_offset, sun_watch
from astrodeck.devices.backends import zwo_am5 as am5
from astrodeck.polar import native as polar_native
from astrodeck.sequence import engine, resume_arm

FSTRING_START = tokenize.FSTRING_START
FSTRING_MIDDLE = tokenize.FSTRING_MIDDLE
FSTRING_END = tokenize.FSTRING_END

#: The words an operator is sent to, in the order they must come.
_HOME = "Home"
_PAD = "pad key"
_TRUST = "Trust"


def _named_lines() -> list[tuple[str, str]]:
    return [
        ("mount_offset.POSITION_UNKNOWN_MOTION_DETAIL",
         mount_offset.POSITION_UNKNOWN_MOTION_DETAIL),
        ("mount_offset.POSITION_UNKNOWN_SAFE_ORDER",
         mount_offset.POSITION_UNKNOWN_SAFE_ORDER),
        ("mount_offset.POSITION_UNKNOWN_DETAIL",
         mount_offset.POSITION_UNKNOWN_DETAIL),
        ("resume_arm._POSITION_UNKNOWN_ACTION",
         resume_arm._POSITION_UNKNOWN_ACTION),
        ("dawn_park.POSITION_UNKNOWN_LINE", dawn_park.POSITION_UNKNOWN_LINE),
        ("sun_watch.POSITION_UNKNOWN_DAYLIGHT",
         sun_watch.POSITION_UNKNOWN_DAYLIGHT),
        ("engine.ROOF_LEFT_OPEN_POSITION_UNKNOWN",
         engine.ROOF_LEFT_OPEN_POSITION_UNKNOWN),
        ("engine.NOT_PARKED_POSITION_UNKNOWN",
         engine.NOT_PARKED_POSITION_UNKNOWN),
        ("engine.SequenceEngine._POSITION_UNKNOWN_ACTION",
         engine.SequenceEngine._POSITION_UNKNOWN_ACTION),
        ("am5.SYNC_E11_AT_HOME_REASON", am5.SYNC_E11_AT_HOME_REASON),
        ("am5.SYNC_E11_ELSEWHERE_REASON", am5.SYNC_E11_ELSEWHERE_REASON),
    ]


@pytest.mark.parametrize("name, text", _named_lines(),
                         ids=[n for n, _ in _named_lines()])
def test_the_named_lines_press_home_before_the_pad_key(name, text):
    """Each constant that tells the operator how to recover names Home, and
    names it before the pad key. Mutants ``m1_detail_without_home`` and
    ``m2_safe_order_without_home`` (the pre-#1464 words put back)."""
    assert _HOME in text, f"{name} never says to press Home: {text!r}"
    if _PAD in text:
        assert text.index(_HOME) < text.index(_PAD), (
            f"{name} sends the operator to the pad before Home: {text!r}")
    if _TRUST in text and "nudge" not in text:
        assert text.index(_HOME) < text.index(_TRUST), (
            f"{name} offers Trust position before Home: {text!r}")


def test_the_polar_lines_carry_the_shared_order():
    """The TPPA lines are built from the shared safe order, so they follow it;
    this pins that they still are (a copy typed in place would drift)."""
    for line in (polar_native.TPPA_POSITION_UNKNOWN,
                 polar_native.TPPA_POSITION_UNKNOWN_MID_RUN):
        assert mount_offset.POSITION_UNKNOWN_SAFE_ORDER in line, line


#: Fragments that are themselves the by-eye FALLBACK, said only after a home
#: that did not confirm: the driver's own warning when Home was sent and the
#: sensor never reported (``find_home``). Home was just tried in that line, so
#: it needs no "Home" in front.
_FALLBACK_AFTER_A_HOME = (
    "home was sent but the mount did not report",
)


def _string_pieces(source: str):
    """Each non-docstring string literal as (lineno, text), read from the token
    stream (no syntax tree). Adjacent literals (implicit concatenation, across
    lines) are one sentence. An f-string is taken as its literal parts joined,
    so a line built around ``{self.name}`` reads as the sentence the operator
    sees. A literal that is a statement on its own is a docstring or a bare
    note, never an operator line, and is skipped."""
    skip = (tokenize.NL, tokenize.COMMENT)
    toks = [t for t in tokenize.generate_tokens(io.StringIO(source).readline)
            if t.type not in skip]
    starts = (tokenize.STRING, FSTRING_START)
    i = 0
    prev_type = tokenize.NEWLINE
    while i < len(toks):
        tok = toks[i]
        if tok.type not in starts:
            prev_type = tok.type
            i += 1
            continue
        first = tok.start[0]
        parts: list[str] = []
        depth = 0
        while i < len(toks):
            t = toks[i]
            if t.type == tokenize.STRING and depth == 0:
                value = ast.literal_eval(t.string)
                if isinstance(value, str):
                    parts.append(value)
            elif t.type == FSTRING_START:
                depth += 1
            elif t.type == FSTRING_END:
                depth -= 1
            elif t.type == FSTRING_MIDDLE and depth == 1:
                parts.append(t.string)
            elif depth == 0:
                break
            i += 1
        after = toks[i].type if i < len(toks) else tokenize.ENDMARKER
        statement = (prev_type in _STATEMENT_START
                     and after in (tokenize.NEWLINE, tokenize.ENDMARKER))
        if not statement:
            yield first, "".join(parts)
        prev_type = tokenize.STRING


#: Token types after which a string is the first thing on a logical line.
_STATEMENT_START = (tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT)


def test_no_string_in_astrodeck_sends_the_operator_to_the_pad_without_home():
    """The scan that keeps the next copy honest: any string in the server that
    mentions a pad key must say Home first, or be the fallback after a home
    that did not confirm. Mutants ``m1_detail_without_home``,
    ``m2_safe_order_without_home`` and ``m3_dawn_line_without_home`` all fail
    here as well as in the named-line test."""
    root = pathlib.Path(astrodeck.__file__).parent
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        for lineno, text in _string_pieces(path.read_text(encoding="utf-8")):
            if _PAD not in text:
                continue
            if any(frag in text for frag in _FALLBACK_AFTER_A_HOME):
                continue
            if _HOME not in text or text.index(_HOME) > text.index(_PAD):
                offenders.append(
                    f"{path.relative_to(root)}:{lineno}: {text[:90]!r}")
    assert not offenders, (
        "these lines send the operator to a pad key without saying Home first "
        "(#1464):\n" + "\n".join(offenders))
