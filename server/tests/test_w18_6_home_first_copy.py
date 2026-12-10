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
- an AST scan of every string literal in ``astrodeck`` that mentions a pad key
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
import pathlib

import pytest

import astrodeck
from astrodeck import dawn_park, mount_offset, sun_watch
from astrodeck.devices.backends import zwo_am5 as am5
from astrodeck.polar import native as polar_native
from astrodeck.sequence import engine, resume_arm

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


def _string_pieces(tree: ast.AST):
    """Each non-docstring string literal as (lineno, text). An f-string is
    taken as its literal parts joined, so a line built around ``{self.name}``
    reads as the sentence the operator sees."""
    docstrings: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.Module, ast.ClassDef, ast.FunctionDef,
                             ast.AsyncFunctionDef)):
            body = getattr(node, "body", [])
            if (body and isinstance(body[0], ast.Expr)
                    and isinstance(body[0].value, ast.Constant)
                    and isinstance(body[0].value.value, str)):
                docstrings.add(id(body[0].value))
    inside_fstring: set[int] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.JoinedStr):
            for part in node.values:
                inside_fstring.add(id(part))
            text = "".join(p.value for p in node.values
                           if isinstance(p, ast.Constant)
                           and isinstance(p.value, str))
            yield node.lineno, text
    for node in ast.walk(tree):
        if (isinstance(node, ast.Constant) and isinstance(node.value, str)
                and id(node) not in docstrings
                and id(node) not in inside_fstring):
            yield node.lineno, node.value


def test_no_string_in_astrodeck_sends_the_operator_to_the_pad_without_home():
    """The scan that keeps the next copy honest: any string in the server that
    mentions a pad key must say Home first, or be the fallback after a home
    that did not confirm. Mutants ``m1_detail_without_home``,
    ``m2_safe_order_without_home`` and ``m3_dawn_line_without_home`` all fail
    here as well as in the named-line test."""
    root = pathlib.Path(astrodeck.__file__).parent
    offenders: list[str] = []
    for path in sorted(root.rglob("*.py")):
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for lineno, text in _string_pieces(tree):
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
