# Copyright (c) 2026 James Penick
# SPDX-License-Identifier: Apache-2.0
"""Sequence plan data model (pydantic, shared with the REST API)."""
from __future__ import annotations

import re
from typing import TYPE_CHECKING, Annotated, Literal
from uuid import uuid4

from pydantic import (BaseModel, BeforeValidator, Field,
                      SerializerFunctionWrapHandler, model_serializer,
                      model_validator)

from .schedule import MERIDIAN_FLIP_LEAD_MAX_MIN, MERIDIAN_FLIP_LEAD_MIN

if TYPE_CHECKING:                       # pragma: no cover - typing only
    from .policy import RunPolicy


def _frame_type(value):
    """A frame type as one of ``fitsio.FRAME_TYPES``, or a ValueError that
    names the value and the four (#334). Anything that is not a string is
    handed on unchanged, so pydantic's own string check words that refusal as
    it always has."""
    # Lazy: the four and their reading live with the writer of IMAGETYP, and
    # this module is imported by the ``sequence`` package before anything
    # under ``imaging`` needs to be.
    from ..imaging.fitsio import FRAME_TYPES, frame_type_name
    if not isinstance(value, str):
        return value
    name = frame_type_name(value)
    if name is None:
        raise ValueError(f"frame type {value!r} is not one of "
                         f"{', '.join(FRAME_TYPES)} (in any case)")
    return name


#: A capture's frame type, checked where it comes in (#334): a plan step here,
#: and ``POST /api/capture``'s body in ``api/app.py``. NORMALISED, not a
#: ``Literal``: 'light', 'LIGHT' and ' Light ' are all Light, and a blank is
#: Light (``fitsio.frame_type_name``), because a hand-edited plan or a script
#: means the frame type whatever its case, and a ``Literal`` would refuse to
#: load a stored plan over a capital letter. The value that comes OUT is
#: always one of the four spellings, which is what the engine's ``!= "Light"``
#: and the UI's ``=== "Light"`` compare against. Anything else refuses: a step
#: with one non-ASCII character in its frame type failed every save of the
#: night (the #277 class), and an ASCII value that is no frame type was
#: written as an IMAGETYP no calibration reader expects.
FrameType = Annotated[str, BeforeValidator(_frame_type)]


class ExposureStep(BaseModel):
    # stable identity for multi-night session ledgers (sessions spec §1).
    # Backfilled on every validation so an id-less legacy plan is never rejected.
    id: str = Field(default_factory=lambda: uuid4().hex)
    filter: str | None = None          # filter name, None = don't move wheel
    exposure_s: float = Field(gt=0, le=3600)
    gain: int = 100
    offset: int = 30
    binning: int = 1
    count: int = Field(gt=0, le=10000)
    frame_type: FrameType = "Light"    # Light | Dark | Bias | Flat (#334)
    # --- PRO-5 flat auto-exposure (additive; 0/None = off => back-compat) ---
    adu_target: int = Field(0, ge=0, le=65535)     # >0 + Flat ⇒ solve exposure to this ADU
    panel_brightness: int | None = Field(None, ge=0)  # flat-panel level while shooting; None = don't touch
    # --- interleaved acquisition (additive; ignored unless the TARGET asks for
    # `acquisition="cycle"`, so every existing plan is unchanged) -------------
    #
    # How many frames to take on each VISIT to this step while cycling. The
    # night keeps returning until `count` is reached, so this is the width of
    # one pass, not a total: count=45, per_visit=1 means "one L every time
    # round, forty-five times".
    per_visit: int = Field(1, gt=0, le=1000)
    # The flow STAGE (canvas node id) this step was compiled from, which the
    # run names when it publishes what that stage is doing (#464, #1125).
    # None for a plan not made from a flow. EXCLUDED FROM EVERY DUMP, so no
    # stored plan, plan response or plan hash moves; a plan read back from a
    # session file therefore names no stage, and a run resumed from one
    # publishes no stage status.
    stage: str | None = Field(None, exclude=True)
    # --- chained stages (#1074; additive, ABSENT from the dump while 0) ------
    #
    # The place, in the lane's own order, of the stage this step came from,
    # for a lane that chains stages after a FILTER CYCLE ("cycle 1 complete,
    # then cycle 2"). The engine shoots only the steps of the lowest phase
    # that still owes frames: the phase is derived from the ledger at every
    # round and never stored, so a resume or a CONTINUE lands in the right one.
    # 0 is every step of a plan with no chain, which is every plan saved
    # before this. Unlike ``stage`` it IS dumped when non-zero: a session
    # file that lost it would resume a night in the wrong phase.
    phase: int = Field(0, ge=0)

    @model_serializer(mode="wrap")
    def _omit_the_first_phase(self, handler: SerializerFunctionWrapHandler):
        """The dump without ``phase`` while it is 0, whatever the mode, and
        nested in a ``Target``, a ``SequencePlan`` or a ``Session`` too, so
        every step of a plan with no chain dumps byte for byte as it did. A
        wrap serializer, so every other field, and the JSON schema, are
        pydantic's own."""
        out = handler(self)
        if isinstance(out, dict) and not out.get("phase"):
            out.pop("phase", None)
        return out


class Schedule(BaseModel):
    """Per-target autorun window. All defaults preserve current behavior (run now,
    no altitude gate, no stop), so existing saved plans deserialize unchanged.

    Two distinct altitude concepts (resolves C1-28): ``min_altitude_deg`` here is
    the per-target START gate checked against the *target* alt; the global
    pier-collision floor lives in ``SafetyConfig.min_alt_deg`` (checked against
    *mount* alt). Structured controls only — no token mini-language (C1-24)."""
    start_mode: str = "now"            # now | dusk | dawn | time
    start_offset_min: int = 0          # ± minutes relative to dusk/dawn
    start_time: str | None = None      # "HH:MM" when start_mode == "time"
    # The Sun altitude, in degrees, a "dusk"/"dawn" boundary crosses (backlog
    # WP-09, #191). None (the default) means the rig's OWN
    # ``SafetyConfig.twilight_deg`` — so a plan or a saved flow from before
    # this field existed resolves exactly as it always did. Set, it is THIS
    # TARGET's own choice, and no other target's or the rig's: a DUSK WINDOW
    # card's Astro/Nautical/Civil dusk Start compiles to -18/-12/-6 here
    # (``flows.compile._dusk_schedule``), so the three choices finally
    # resolve to different instants instead of all collapsing onto the rig's
    # one setting. ``schedule.resolve_window`` reads this in place of the
    # rig's angle whenever it is not None, for both the dusk and the dawn
    # boundary of the SAME target, since a target's own definition of night
    # does not flip angle between the two ends of it.
    twilight_deg: float | None = None
    min_altitude_deg: float = 0.0      # per-target START gate (target-alt). 0 = none
    # What to do when a RUNNING target sinks back below `min_altitude_deg`.
    #
    # "keep" is the default and it is the behaviour every plan has always had:
    # the number above gated SELECTION only, so a target chosen at 40 deg went
    # on being imaged down through the floor and into the trees. Defaulting to
    # "advance" would silently change what every saved plan does at night, and a
    # target dropped mid-run is not a change to make on the operator's behalf.
    #
    # "advance" is a POOL's `onFloor` dial: set the target aside for TONIGHT -
    # skipped, not marked done, so the ledger brings it back tomorrow - and let
    # the next member have the sky. It is also what fires `on_altitude_floor`.
    on_floor: Literal["keep", "advance"] = "keep"
    # --- pro visibility constraints (PRO-14; additive, 0 = off => back-compat) ---
    min_moon_sep_deg: float = Field(0.0, ge=0, le=180)    # ≥ this from the Moon while up
    max_moon_illum_pct: float = Field(0.0, ge=0, le=100)  # skip while Moon > this % lit
    max_hour_angle_h: float = Field(0.0, ge=0, le=12)     # image within ±this h of meridian
    stop_mode: str = "none"            # none | dawn | time
    stop_offset_min: int = 0
    stop_time: str | None = None
    max_run_min: int = 0               # 0 = no cap
    # Literal, not str: the scheduler branches on this (a target whose start
    # window opened long ago is dropped under "skip"), so a typo must 422 at the
    # plan route rather than silently reading as "wait". Default wait — C1-25.
    on_missed: Literal["wait", "skip"] = "wait"


class LaneNode(BaseModel):
    """A flow node in a block's lane that compiles to no step: its canvas node
    id and what the engine does for it. The engine names it when it performs
    that action (``Target.lane``)."""
    id: str = Field(min_length=1)
    kind: Literal["slew", "autofocus", "guide"]


class Target(BaseModel):
    # stable identity for multi-night session ledgers (sessions spec §1).
    id: str = Field(default_factory=lambda: uuid4().hex)
    name: str
    ra_hours: float = Field(ge=0, lt=24)
    dec_deg: float = Field(ge=-90, le=90)
    center: bool = True                # plate-solve centering after slew
    autofocus_first: bool = True
    calibration: bool = False          # darks/bias/flats — skip slew/center/AF/guide
    steps: list[ExposureStep] = []
    # --- maximum time on the target (#1094, owner ruling D-D; additive) ---
    #
    # Minutes from the target's first attempt in a run after which it is DONE
    # whatever it still owes: a target is done when either its frame count
    # (every step's `count`) or this is met, whichever comes first, and the
    # run goes on to the next target of the series. 0 is none, which every
    # saved plan has always meant. The ledger still owes the frames, so a
    # later night takes them up; "this for an hour, then that" is the only
    # thing the bound is for. Counted from the first attempt exactly as
    # `Schedule.max_run_min` is (#164), setup included. ABSENT FROM THE DUMP
    # while 0, like ``SequencePlan.skipped_ids``, so every plan without a bound
    # dumps byte for byte as before the field existed.
    max_time_min: int = Field(0, ge=0, le=1440)
    # The flow BLOCK (the TARGET or POOL node id) this target was compiled
    # from; every panel of a mosaic and every member of a pool names its
    # block's. None for a plan not made from a flow, and excluded from every
    # dump (see ``ExposureStep.stage``).
    block: str | None = Field(None, exclude=True)
    # The SLEW, AUTOFOCUS and GUIDE nodes in that block's lane, in lane order
    # (#1231): nodes the compile folds into this target's fields and gives no
    # step, so nothing else carries their canvas ids, which the run names when
    # it slews, sweeps and starts the guider. Every panel and pool member
    # carries its block's. Empty for a plan not made from a flow. EXCLUDED FROM
    # EVERY DUMP, like ``block``: dumping it would move every stored plan and
    # plan hash of a flow with an AUTOFOCUS or GUIDE in its lane.
    lane: list[LaneNode] = Field(default_factory=list, exclude=True)
    # --- acquisition order (additive; "blocks" is what every existing plan does)
    #
    # "blocks" runs each step to completion before the next: 45 L, then 45 R,
    # then 45 G. Simple, and the way this engine has always worked.
    #
    # "cycle" round-robins: one visit to each step in turn, `per_visit` frames
    # deep, until every step has its `count`. L R G B S Ha O3, forty-five times.
    # Two reasons an imager wants it, and neither is cosmetic: every filter then
    # samples the SAME sky — the same seeing, the same transparency, the same
    # altitude — so the channels combine without one of them carrying the hour
    # the sky went soft; and a night cut short at 60% yields 60% of every
    # channel instead of three finished filters and four empty ones.
    acquisition: Literal["blocks", "cycle"] = "blocks"
    # --- atlas (additive; both nullable — existing plans deserialize unchanged) ---
    rotation_deg: float | None = None  # target camera angle (PA) — enforced when a rotator is connected; guidance otherwise
    mosaic_group: str | None = None    # groups mosaic panels in the Plan UI
    # --- centring (#170; additive — None = exactly today's call) -----------
    #
    # The engine has never passed a tolerance or an attempt count to
    # `hub.goto_and_center`, so every target so far has centred to the hub's
    # own defaults, 0.02 deg (1.2 arcmin) and 3 attempts, whatever a SLEW card
    # said. The contract for `_setup_target` (S1) is to pass each one ONLY
    # WHEN IT IS SET, which is why the default is None and not the hub's
    # number: a default of 3 would put the kwarg on every plan ever saved, and
    # no plan could ask for "whatever the rig does" again.
    #
    # The bounds are the centring loop's own failure modes. It succeeds on
    # `err <= tolerance` and calls the mount stuck when the residual sits above
    # five tolerances and moved under 0.5 arcmin, so a 0 tolerance can never be
    # met and then reads a CONVERGED mount as one refusing its slews. The 30
    # arcmin ceiling is 25 times the default: past it "centred" stops meaning
    # the object is where the frame was planned.
    center_tolerance_arcmin: float | None = Field(None, gt=0, le=30)
    # Zero attempts never enters the loop and returns error_arcmin 0: a zero
    # residual from a centring that took no frame. The ceiling answers to the
    # engine's GOTO_TIMEOUT_S (420 s for the slew and every attempt, so 42 s
    # each at 10): a count the timeout would cut short promises attempts it
    # cannot make.
    center_attempts: int | None = Field(None, ge=1, le=10)
    # --- focus at a hop (#189 U-05; additive — False = today's sweep) ------
    #
    # Today every target with `autofocus_first` sweeps at every setup, 7-9
    # minutes on this rig, and a mosaic hops between panels all night. A hop
    # does not move the focuser or change the tube's temperature, and the
    # frame loop already refocuses on drift (`autofocus_every`, the
    # temperature delta), so a hop owes a sweep only when nothing trustworthy
    # exists or the frame loop would have refocused anyway (spec 5.6 step 6).
    # True asks for that rule (`_hop_focus_is_owed`, S1), and the mosaic
    # compile is to set it on every panel (spec 3.3). False keeps the sweep at
    # every target start that every saved plan has always had.
    autofocus_skip_if_fresh: bool = False
    # WHEN A MOSAIC'S HOP OWES A SWEEP (#185, the AUTOFOCUS stage's "When"
    # choice; additive, and ABSENT from the dump while "stale", so every plan
    # saved before it dumps byte for byte as it did): "stale" is the rule
    # above (no good sweep, the group's first acquisition, or a refocus
    # due), "every" a sweep at each hop, "first" one per group per run. Read
    # only for a target with `autofocus_skip_if_fresh` in a group, and where
    # the sweep runs is `SequenceEngine._focus_site`'s whichever it says.
    autofocus_when: Literal["stale", "every", "first"] = "stale"
    # --- mosaic panels (#189 S2, spec 3.4; additive — None = not a panel) ---
    #
    # The panel's place in its block's grid, 0-based: row 0 col 0 is panel
    # "1-1". The compile names the panel "<name> <row+1>-<col+1>" as well,
    # and these keep the grid position where nothing has to parse a name to
    # find it: the order policy, the FITS PANEL keyword, the published
    # ``state.group.panel`` and the report all read it here. None on every
    # target that is not a TARGET block's panel, which is every target saved
    # before S2.
    #
    # No ``ge=0`` bound, although a negative index cannot run (#287: the
    # member's first light frame raises in ``naming.panel_label``). A bound
    # is a validator, and a stored session that fails validation vanishes
    # from the store without a word; ``plan_identity_errors`` refuses it at
    # the start instead, and the session stays listed and fixable.
    panel_row: int | None = None
    panel_col: int | None = None
    # "Wait for the mosaic" (spec 1.6): the id of a TargetGroup this target
    # follows. While that group has live members the target waits; once the
    # group is set aside tonight it is skipped (not done); once the group is
    # complete it is ready. None is today's scheduling: no target waits for
    # another. ``plan_identity_errors`` refuses an id that names no group,
    # because a gate on nothing would never open, and for the same reason a
    # member's gate on its own group and a cycle of gates between groups.
    after_group: str | None = None
    # --- autorun scheduling (Batch 4b; additive — default = run-now) ---
    schedule: Schedule = Field(default_factory=Schedule)

    @model_serializer(mode="wrap")
    def _omit_no_time_bound(self, handler: SerializerFunctionWrapHandler):
        """The dump without ``max_time_min`` when it is 0, and without
        ``autofocus_when`` when it is "stale", whatever the mode, and nested
        in a ``SequencePlan`` or a ``Session`` too. A wrap serializer, so
        every other field, and the JSON schema, are pydantic's own."""
        out = handler(self)
        if isinstance(out, dict) and not out.get("max_time_min"):
            out.pop("max_time_min", None)
        if isinstance(out, dict) and out.get("autofocus_when") == "stale":
            out.pop("autofocus_when", None)
        return out


class LayoutRelayRefused(Exception):
    """The relay (``flows.to_plan.relay_layout``, "Measure at the first
    solve", #187) could not lay the grid out at the measured angle. The
    message is words for the operator, never an exception's own text (an
    OSError's names a path), and the engine sets the group aside with it."""


class TargetGroup(BaseModel):
    """One TARGET block with a grid, as the engine runs it (#189 U-01, spec
    3.4). Its MEMBERS are the targets whose ``mosaic_group`` equals ``id``;
    the group holds what the panel loop needs that no single panel does.

    Everything is additive. A plan with ``groups == []`` runs exactly as it
    did, and a ``mosaic_group`` with no entry here (a Plan-UI mosaic) keeps
    today's panel-first behaviour, so membership is only ever read through a
    group that exists.

    ``id`` has no default, unlike every other model's here: it is the key the
    members repeat, and a group whose id were minted fresh would name no
    member at all. For the same reason it must be the plan's only group with
    that id (``plan_identity_errors``): every lookup by id would answer for
    whichever entry it met first."""
    id: str
    name: str = ""                           # the block's name, for the log
    # "pool" is a TARGET POOL (#183): the members are CANDIDATES, and the
    # driver visits the one ``pool_strategy`` selects at each visit boundary.
    kind: Literal["mosaic", "pool"] = "mosaic"
    # How a pool picks its next member (#183; additive, ABSENT from the dump
    # while None). None on a mosaic. On a pool None reads as "best", and
    # ``plan_identity_errors`` refuses a strategy on a mosaic: a rule the
    # run would not follow.
    pool_strategy: Literal["best", "priority", "round_robin"] | None = None
    # "rotate" visits each panel in turn for ``visit_passes`` filter passes
    # and comes back (the loop wire); "sequential" runs the chosen panel to
    # completion before the next (no loop wire, spec 5.1).
    mode: Literal["rotate", "sequential"] = "rotate"
    # The visit bound (spec 5.3): full filter passes per visit, and a floor
    # on the visit's length checked at round boundaries. The ceilings are
    # the TARGET block's own (``passes`` 1 to 20, ``minVisit`` 0 to 180 min).
    visit_passes: int = Field(1, ge=1, le=20)
    visit_min_s: float = Field(0.0, ge=0, le=10800)
    order: Literal["least_complete", "setting_first", "grid"] = \
        "least_complete"
    # True: a panel that does not centre is deferred, never shot off its
    # tile (spec 5.6 step 3). For a mosaic, the block's "If not centred:
    # Auto" means this (spec Appendix B).
    require_centred: bool = True
    # Consecutive failed visits (a deferral, or a visit that accepts nothing
    # while the others accept) before a mosaic panel is skipped to the back
    # of the next round (a pool candidate: set aside for tonight; owner
    # ruling D-E, spec 5.1, 6.8). A skipped panel is retried every round.
    max_failed_visits: int = Field(3, ge=1, le=20)
    pa_deg: float | None = None              # layout angle, CROTA2 convention (#145)
    # members of a rotating block carry a rotation_deg: the layout ``pa_deg``
    # where no convergence correction applies, else each panel's own angle
    # (the layout angle plus its meridian convergence, #175); members of a
    # fixed block carry none
    rotate: bool = False
    # Computed in ``to_plan`` from the geometry, after convergence has taken
    # its share of the overlap (spec Appendix A.2). None disables the angle
    # check.
    angle_tolerance_deg: float | None = None
    # Target ids of the panels the operator skipped. They are not members
    # (the compile drops them), and CONTINUE reads this to tell a skipped
    # panel from a dropped one (spec 5.9). A target that is both is refused
    # at the start (``plan_identity_errors``).
    skipped_ids: list[str] = []
    # Provenance (rows, cols, overlap, fov, key), and for a corrected block
    # ``fixed_tolerance_deg``: the number the doctor prints for the whole
    # grid, which ``angle_check.allowed_error`` answers with rotation off
    # tonight (#1175). A group stored before it existed has none.
    geometry: dict = {}
    # "Measure at the first solve" (#187; additive, each ABSENT from the dump
    # at its default). ``measure_angle``: the layout angle is what the first
    # centring solve of each night measures, so the first hop of a night
    # relays the grid before any panel is shot (`SequenceEngine.
    # _relay_group`). ``node_id``: the flow block the relay writes the
    # measured angle to. ``measured``: what the relay did, the engine's
    # record and the card's source: ``pa_deg`` (the angle measured, folded to
    # the layout's side), ``from_pa_deg``, ``night``, ``carried`` (ruling 3),
    # ``max_move_deg``, ``threshold_deg``, ``reason`` and ``orphaned_frames``.
    measure_angle: bool = False
    node_id: str = ""
    measured: dict | None = None

    @model_serializer(mode="wrap")
    def _omit_the_defaults_added_later(self,
                                       handler: SerializerFunctionWrapHandler):
        """The dump without ``pool_strategy`` while it is None, and without
        ``measure_angle``, ``node_id`` and ``measured`` at their defaults,
        whatever the mode, and nested in a ``SequencePlan`` or a ``Session``
        too, so every group saved before they existed dumps byte for byte as
        it did. A wrap serializer, so every other field, and the JSON schema,
        are pydantic's own."""
        out = handler(self)
        if isinstance(out, dict):
            if out.get("pool_strategy") is None:
                out.pop("pool_strategy", None)
            if out.get("measure_angle") is False:
                out.pop("measure_angle", None)
            if out.get("node_id") == "":
                out.pop("node_id", None)
            if out.get("measured") is None:
                out.pop("measured", None)
        return out


_HHMM_RE = re.compile(r"^(\d{2}):(\d{2})$")

TriggerKind = Literal[
    "on_hfr_above", "on_guide_rms_above", "on_frame_rejected",
    "on_target_complete", "at_time",
    # --- sky / rig conditions (ADDITIVE; a plan without them is unchanged) ---
    # Each is a LEVEL, edge-triggered by the evaluator, and each is fed from a
    # TRI-STATE reading where None means "unreadable" and fires nothing. See
    # instructions.TriggerContext for why that distinction is load-bearing.
    "on_clouds_in", "on_clouds_clear", "on_unsafe", "on_panel_ready",
    # The active target sank back below its own `min_altitude_deg`. NOT a level
    # like the four above: it fires once, at the frame boundary that detects it,
    # and the target leaves the night's rotation in the same breath - so there
    # is nothing left to re-arm against.
    #
    # Added only once `SequenceEngine._enforce_altitude_floor` could raise it.
    # `to_plan.LEGAL_TRIGGERS` reads this tuple directly, so a member listed
    # here that the engine cannot produce turns an honest "this rule will not
    # run" into silence - which is worse than the warning it replaces.
    "on_altitude_floor",
    # A `TargetGroup`'s LAST member completed: raised once per group per run,
    # by `SequenceEngine._fire_target_complete`, with the group's name as the
    # active target. A group with a member set aside tonight is not complete
    # tonight, so it does not fire. A panel's own completion is not
    # `on_target_complete`: a member of a group is not a target the operator
    # drew (#184).
    "on_mosaic_complete",
]
ActionKind = Literal[
    "notify", "pause", "refocus", "dither", "abort",
    # --- control-flow expansion (ADDITIVE): target jumps. Both need target_arg.
    "run_target", "skip_target",
    # --- the self-releasing weather hold (ADDITIVE) -----------------------
    # DELIBERATELY NOT one half of a pause/resume pair, and the reason is
    # structural rather than stylistic.
    #
    # `pause()` blocks the frame loop at `await self._checkpoint()`, which is the
    # FIRST line of that loop - above _enforce_stop_boundary (the dawn/stop
    # window), above _safety_gate, and above _frame_alerts_tick (the dead-man
    # ping). A rule-fired pause therefore disarms the dawn stop, the safety gate
    # and the frame loop's own ping together, and a run held for weather would
    # sit through sunrise with nothing left to end it and no ping from the frame
    # loop (the dispatcher's wall-clock loop keeps feeding the deadman either way).
    #
    # And a `resume` RULE could never release it anyway: rules are evaluated at
    # frame boundaries, and a paused loop has none. The run would wait forever
    # for a rule that cannot fire.
    #
    # So the hold owns its own release, exactly as _park_hold_pause already does
    # for the meridian: it polls the sky itself, keeps the boundaries armed, and
    # comes back through the target's own setup.
    "hold_for_clear",
]

# Leaf predicate vocabulary for the bounded compound grammar. Deliberately the
# SAME closed vocabulary as TriggerKind (minus the "on_" prefix) — a compound is
# a composition of the existing bounded predicate set, never a scripting runtime.
PredicateKind = Literal[
    "hfr_above", "guide_rms_above", "frame_rejected", "target_complete", "at_time",
    "clouds_in", "clouds_clear", "unsafe", "panel_ready",
]


def _bad_hhmm(value: str | None) -> bool:
    m = _HHMM_RE.match(value or "")
    return not m or int(m.group(1)) >= 24 or int(m.group(2)) >= 60


def _bad_relative_factor(threshold: float) -> bool:
    """GN-08: a ``relative`` threshold is a FACTOR of the post-focus baseline
    HFR, not a pixel value. A factor at or below 1.0 would fire on the
    baseline itself (or below it, which can never happen); the 5.0 ceiling
    keeps a fat-fingered '30' from compiling to a watchdog that never fires."""
    return not (1.0 < threshold <= 5.0)


class Predicate(BaseModel):
    """One leaf term of a compound condition. Mirrors a flat trigger's inputs."""
    kind: PredicateKind
    threshold: float = Field(0.0, ge=0)   # hfr_above / guide_rms_above value
    at_time: str | None = None            # "HH:MM" 24h local; required when kind==at_time
    # GN-08: when True (hfr_above terms only), `threshold` is a FACTOR of the
    # post-focus baseline HFR (the HFR measured on the first accepted frame
    # after each autofocus) rather than an absolute pixel value. Default False
    # keeps every existing compound predicate byte-identical.
    relative: bool = False

    @model_validator(mode="after")
    def _validate_at_time(self) -> "Predicate":
        if self.kind == "at_time" and _bad_hhmm(self.at_time):
            raise ValueError(
                "predicate 'at_time' requires at_time in 'HH:MM' 24h form")
        if self.relative and _bad_relative_factor(self.threshold):
            raise ValueError(
                "a relative threshold is a FACTOR of the post-focus baseline "
                "HFR: it must be greater than 1.0 (at or below fires on the "
                f"baseline itself) and at most 5.0, got {self.threshold:g}")
        return self


class Condition(BaseModel):
    """A bounded, ONE-LEVEL compound condition: an ``all``(AND) / ``any``(OR)
    over 2..8 leaf predicates. No nesting in v1 — ``terms`` holds leaves only,
    so the grammar stays a closed vocabulary rather than an expression tree."""
    op: Literal["all", "any"]
    terms: list[Predicate] = Field(min_length=2, max_length=8)


class Instruction(BaseModel):
    """A single additive when-trigger-do-action rule (PRO-3, conditional
    sequencer v1). Flat closed-enum shape (mirrors the additive Schedule/plan
    fields, not a discriminated union, so pydantic + the TS type mirror
    trivially). A plan with no ``instructions`` runs BYTE-IDENTICAL to today.

    Triggers: ``on_hfr_above``/``on_guide_rms_above`` are edge-triggered against
    ``threshold``; ``on_frame_rejected``/``on_target_complete`` are per-event;
    ``at_time`` fires once at the first frame boundary at/after ``at_time``.
    Actions each map 1:1 to an EXISTING engine capability (no new teardown).

    Control-flow expansion (additive): ``when`` carries an optional bounded
    1-level AND/OR compound that OVERRIDES ``trigger`` when set, and
    ``run_target``/``skip_target`` actions carry their destination in
    ``target_arg``. Both default to None => the PRO-3 path, unchanged."""
    # stable identity (like Target/ExposureStep); backfilled on validation so an
    # id-less client payload is never rejected.
    id: str = Field(default_factory=lambda: uuid4().hex)
    enabled: bool = True
    trigger: TriggerKind
    threshold: float = Field(0.0, ge=0)     # on_hfr_above / on_guide_rms_above value
    # GN-08: when True (on_hfr_above only), `threshold` is a FACTOR of the
    # post-focus baseline HFR rather than an absolute pixel value — see
    # `Predicate.relative` above (the same flag, on the flat-trigger shape).
    # Default False: every plan saved before this existed keeps meaning
    # absolute pixels, no migration needed.
    relative: bool = False
    at_time: str | None = None              # "HH:MM" 24h local; required when trigger==at_time
    action: ActionKind
    message: str = ""                       # notify text / log + abort reason
    level: Literal["info", "warning", "error"] = "warning"   # notify severity
    once: bool = False                      # fire at most once per run
    cooldown_s: float = Field(0.0, ge=0)    # min seconds between fires (0 = every boundary)
    only_target: str | None = None          # gate: only while this target (by name) active
    # --- control-flow expansion (ADDITIVE; both default to the PRO-3 path) ----
    # Jump DESTINATION (target name) for run_target / skip_target. Deliberately
    # NOT `only_target` (that is a GATE, not a destination) and not `message`
    # (notify text / abort reason) — overloading either is a footgun.
    target_arg: str | None = None
    # Optional bounded compound condition. None => the flat trigger path runs
    # exactly as today. When set it OVERRIDES `trigger` (one validated active
    # path per rule); `trigger` stays in the schema with its value to avoid
    # serialization churn.
    when: Condition | None = None

    @model_validator(mode="after")
    def _validate_at_time(self) -> "Instruction":
        # flat at_time trigger only matters on the flat path (when is None).
        if self.when is None and self.trigger == "at_time" and _bad_hhmm(self.at_time):
            raise ValueError(
                "trigger 'at_time' requires at_time in 'HH:MM' 24h form")
        if self.action in ("run_target", "skip_target") and not (
                self.target_arg or "").strip():
            raise ValueError(
                f"action '{self.action}' requires target_arg (a target name)")
        if self.relative and _bad_relative_factor(self.threshold):
            raise ValueError(
                "a relative threshold is a FACTOR of the post-focus baseline "
                "HFR: it must be greater than 1.0 (at or below fires on the "
                f"baseline itself) and at most 5.0, got {self.threshold:g}")
        return self


class DuskFlatsPlan(BaseModel):
    """The flats a flow's DUSK FLATS block asks for, as the engine runs them
    (#603 job B; backlog wave 17, WP-134).

    ADDITIVE, and ABSENT from a plan's dump while None (``SequencePlan``'s
    wrap serializer), so a stored session and every plan without the block
    dumps byte for byte as before.

    ``method`` is the node's "Method": 'panel' (Flat panel), 'cap'
    (Translucent lens cap) or 'sky' (Twilight sky). Only 'panel' is run
    (``SequenceEngine._dusk_flats``); the other two are CARRIED, so the plan
    says what the flow asked for, and the engine says out loud that it does
    not run them yet. The window is the node's "Wait for" band as two
    non-positive Sun altitudes, ``window_hi_deg`` the higher (the start of an
    evening) and ``window_lo_deg`` the lower; both None for "Now", which has
    no band. A panel is a constant light source and does not wait for it.

    ``filters`` is the list of filter names to shoot, in order: None means
    every filter in the wheel ("All in wheel"); "Tonight's plan only" is
    resolved by ``to_sequence_plan`` to the plan's own LIGHT-step filters.
    ``panel_brightness`` None means the connected panel's middle level: the
    solver chooses the exposure, not the lamp.

    The bounds are the stage's own failure modes, not the node's: a count of
    zero asks for no flats, and a ceiling keeps one mistyped digit from
    holding the camera for the whole evening."""
    method: Literal["panel", "cap", "sky"]
    window_hi_deg: float | None = None
    window_lo_deg: float | None = None
    filters: list[str] | None = None
    adu_target: int = Field(ge=1, le=65535)
    count: int = Field(ge=1, le=200)
    panel_brightness: int | None = Field(None, ge=0)
    # The canvas id of the DUSK FLATS node this block was compiled from
    # (#1231): the block has no step, so nothing else carries the id the run
    # names while it shoots the flats. None for a plan not made from a flow.
    # EXCLUDED FROM EVERY DUMP, like ``Target.block``: dumping it would move
    # every stored plan and plan hash of a flow with the node.
    node: str | None = Field(None, exclude=True)


class SequencePlan(BaseModel):
    name: str = "Tonight"
    targets: list[Target] = []
    guide: bool = True
    dither_every: int = 3              # frames; 0 = never
    # --- #239 stage A: `None` = inherit the rig's standard (config), which is
    # what a flow-compiled plan leaves them at. An explicit value - INCLUDING 0
    # or False - is a choice about tonight and beats the rig. See
    # sequence/policy.py; nothing reads these directly any more.
    dither_pixels: float | None = None
    autofocus_every: int = 0           # frames; 0 = only at target start
    # NB autofocus_every and dither_every stay per-night intent (stage C).
    # cooling
    cool_to: float | None = None       # target sensor °C; cool + stabilize before lights
    cool_timeout_s: int | None = None
    # focus
    apply_filter_offsets: bool | None = None
    refocus_on_temp_delta_c: float | None = None
    # safety
    meridian_flip: bool = True         # flip a German mount when past the meridian
    # HOW EARLY, and it is not zero. This rig's AM5 refuses to track BEFORE the
    # meridian - measured at 7.6 and 4.7 minutes east of transit on two
    # consecutive nights - so a flip triggered at the crossing arrives after the
    # mount has already stopped. See `schedule.MERIDIAN_FLIP_LEAD_MIN`.
    #
    # Settable so a mount with a genuinely permissive limit can ask for the old
    # crossing-triggered behaviour with a deliberate 0 rather than getting it by
    # accident, and bounded so a typo cannot disarm the fix (negative) or turn
    # it into "flip at every target start" (huge).
    meridian_flip_lead_min: float = Field(
        MERIDIAN_FLIP_LEAD_MIN, ge=0.0, le=MERIDIAN_FLIP_LEAD_MAX_MIN)
    recover_guiding: bool | None = None
    hfr_reject_factor: float | None = None
    # --- multi-night quota mode (sessions spec §3; defaults preserve behavior) ---
    # Literal (Task 4 review, MINOR): a typo used to silently degrade to
    # "attempts" mode (the else-branch of every `count_mode == "accepted"`
    # check) with no feedback. Now rejected at validation.
    count_mode: Literal["attempts", "accepted"] = "attempts"
    min_stars: int | None = None
    max_guide_rms: float | None = None
    max_eccentricity: float | None = None
    max_consecutive_rejects: int | None = None
    max_consecutive_rejects_night: int | None = None
    # unattended safety (Batch 4b; global safety/escalation live in config.py —
    # the plan carries only a master toggle + the meridian-flip warning lead time)
    safety_check: bool = True          # honor the configured SafetyMonitor + floor
    meridian_flip_warn_min: float | None = None
    # wind-down
    park_when_done: bool = False
    warm_cooler_when_done: bool = False
    # --- automatic resume on subsequent nights (#195; ADDITIVE - True
    # reproduces every existing plan BYTE-IDENTICALLY, which is what "every
    # flow has always done" actually means: see the note below) ------------
    #
    # THE BUG THIS FIELD CLOSES. `engine.start` arms `auto_resume`
    # unconditionally on every run, and `ResumeArm.tick` asked only whether
    # tonight's window was open, never how many nights this session had
    # already run. So a flow whose operator did not want it back on later
    # nights compiled to a session that came back and finished itself on the
    # next clear night, silently — the "a claim nothing keeps" class. The
    # operator now says which they want with DUSK WINDOW's "Automatic resume
    # on subsequent nights until capture quota is fulfilled" option (default
    # On), and this field is what an explicit Off compiles to.
    #
    # True (the default) is today's actual behaviour and reaches every plan
    # compiled before this field existed, every flow with no DUSK WINDOW, and
    # every DUSK WINDOW that does not say Off. A missing option, a blank, a
    # value this build does not offer and the `repeat` a flow was saved with
    # (including "Single night", which 0.3.40 wrongly read as Off) all read
    # On (`flows.nodes.dusk_auto_resume`, the one place that is decided).
    #
    # False is an explicit Off. It scopes `ResumeArm.tick` to the session's
    # FIRST observing night only (`Session.observing_nights`): a crash or a
    # reboot on THAT SAME night still resumes it - continuity within a night
    # is a separate promise, never withdrawn here - but the window opening
    # again on a LATER night is refused and the session is disarmed. The
    # engine disarms it where its night ends (`_finalize_report`, at a dawn
    # cut or an incomplete ending) and says CONTINUE it by hand; the tick's
    # night check is the net for a crash before dawn followed by a restart
    # after it.
    resume_across_nights: bool = True
    # --- cloud-hold calibration (ADDITIVE; default off = every existing plan
    # behaves byte-identically) ---------------------------------------------
    #
    # A weather hold is dead time with a cooled sensor and a closed sky, which
    # is exactly the condition darks want. When this is on, the hold spends its
    # waiting shooting darks that MATCH TONIGHT'S LIGHTS - same exposure, gain,
    # offset and binning as the step it interrupted - so the library grows in
    # the one dimension the night actually needs.
    #
    # An int, not a bool, because "how many" is the whole decision: it bounds
    # what a hold can spend and makes the intent visible in the plan the PLAN
    # tab renders. 0 means do not.
    cloud_hold_darks: int = Field(0, ge=0, le=200)
    # DARKS AFTER THE NIGHT, matched to the LIGHTS this plan actually shot.
    #
    # The sibling above spends a cloud hold; this one spends the dead time after
    # the run ends, in the window between the park and the warm ramp - the only
    # moment when the mount is stowed, the cover is shut and the sensor is still
    # at setpoint. A dark is indexed by temperature, so shooting it after the
    # ramp has started produces cover for nothing.
    #
    # 0 means do not, and 0 is the default: a flow that did not ask for day
    # darks must not find its camera held cold for an extra hour.
    day_darks: int = Field(0, ge=0, le=200)
    # THE DARKS POLICY OF THAT LANE (#1219; ADDITIVE, and ABSENT from the dump
    # while False, like ``dusk_flats``). False is the library-aware rule: only
    # what the library lacks at each recipe. True is the queue's "Always" (the
    # quick sheet's DARKS AFTER chip): the quota is shot whatever the library
    # holds, because the operator asked for a fresh set, after a sensor or
    # cooler change for one. Meaningless with ``day_darks`` 0.
    day_darks_always: bool = False
    # --- conditional sequencer (PRO-3; ADDITIVE — [] => byte-identical run) ---
    # An author-editable when-trigger-do-action layer on top of the fixed
    # targets×steps plan. Empty by default so existing plans deserialize
    # unchanged and the engine's eval path is a guarded no-op.
    instructions: list[Instruction] = []
    # --- mosaic groups (#189 S2, spec 3.4; ADDITIVE — [] => byte-identical
    # run). One entry per TARGET block with a grid; see ``TargetGroup``.
    # Whether a plan's groups are coherent (members, calibration, the
    # ``after_group`` gates) is ``plan_identity_errors``'s question, asked at
    # the start paths, and never a validator's: see there.
    groups: list[TargetGroup] = []
    # --- the skip of a block the plan leaves out (#335; ADDITIVE, and ABSENT
    # from the dump while empty, so every plan without one dumps byte for
    # byte as before, stored sessions and the plan goldens included). A
    # TARGET block whose every panel is skipped shoots nothing, and the
    # compile leaves it out whole rather than emit a group of no members
    # (which ``plan_identity_errors`` refuses). Its panels' target ids go
    # here instead of into a ``TargetGroup.skipped_ids``, so CONTINUE can
    # still tell a skipped panel from a dropped one (spec 5.9): read through
    # ``flows.continuation.plan_skipped_ids``, never alone. Nothing in the
    # engine reads it, because nothing in the plan is shot for it; a target
    # the plan does shoot must not be listed (``plan_identity_errors``).
    skipped_ids: list[str] = []
    # --- the DUSK FLATS block, as the engine runs it (#603 job B; ADDITIVE,
    # and ABSENT from the dump while None, like ``skipped_ids``, so every plan
    # without the block dumps byte for byte as before). ``SequenceEngine.
    # _dusk_flats`` reads it once a night, before the first light.
    dusk_flats: DuskFlatsPlan | None = None
    # --- the DOME CONTROL block, as the engine reads it (#602, WP 4.4;
    # ADDITIVE, and ABSENT from the dump while None, like ``dusk_flats``, so
    # every plan without the node dumps byte for byte as before). It is the
    # compiled ``automation["dome"]`` block (``DomePolicy.to_plan()``: the
    # azimuth choice and the shutter timeout; its ``on_unsafe`` is read and
    # discarded by ``DomePolicy.from_plan``). ``SequenceEngine.
    # _open_the_observatory`` and ``ResumeArm._recover`` read it through
    # ``DomePolicy.from_plan``; None reads as the node's own defaults, the
    # policy of a rig with no DOME CONTROL node.
    dome: dict | None = None

    @model_serializer(mode="wrap")
    def _omit_an_empty_skip(self, handler: SerializerFunctionWrapHandler):
        """The dump without ``skipped_ids`` when it is empty, and without
        ``dusk_flats`` or ``dome`` when they are None, and without
        ``day_darks_always`` when it is False, whatever the mode, and nested
        in a ``Session`` too. A wrap serializer, so every other field, and
        the JSON schema, are pydantic's own."""
        out = handler(self)
        if isinstance(out, dict) and not out.get("skipped_ids"):
            out.pop("skipped_ids", None)
        if isinstance(out, dict) and out.get("dusk_flats") is None:
            out.pop("dusk_flats", None)
        if isinstance(out, dict) and out.get("dome") is None:
            out.pop("dome", None)
        if isinstance(out, dict) and not out.get("day_darks_always"):
            out.pop("day_darks_always", None)
        return out

    def total_frames(self) -> int:
        return sum(s.count for t in self.targets for s in t.steps)

    def total_seconds(self) -> float:
        return sum(s.count * s.exposure_s for t in self.targets for s in t.steps)

    def total_lights(self) -> int:
        """Light frames only — excludes calibration targets (darks/bias/flats)."""
        return sum(s.count for t in self.targets for s in t.steps if not t.calibration)

    def light_seconds(self) -> float:
        """INTEGRATION — exposure summed over LIGHT steps only (UX #39).

        ``total_seconds`` counts every step's shutter time, calibration included,
        so adding a Flat 120s x10 to a plan moved the header from "5h 0m" to
        "5h 20m" of "integration". Twenty minutes of flat panel is not twenty
        minutes on the target; the finished stack's SNR does not move. The report
        already scores it this way (``report._Totals.add`` adds integration for
        accepted LIGHT frames only) — this is the plan-side twin of that rule."""
        return sum(s.count * s.exposure_s
                   for t in self.targets if not t.calibration
                   for s in t.steps
                   if (s.frame_type or "Light").strip().lower() == "light")


def replan_cooling(plan: SequencePlan, setpoint_c: float | None) -> SequencePlan:
    """Give a RESUMED plan the rig's standing setpoint, if it has none.

    A dormant session replays the plan it stored, and ``cool_to`` is not a
    property of the flow — the vocabulary has no cooling node, so the only
    producer is ``to_sequence_plan(cool_to=config.cooling.setpoint_c)`` at the
    moment the run was first compiled. A session started on a night when the
    setpoint was unset therefore carried ``cool_to=None`` FOREVER: the operator
    could set the setpoint the next morning, watch the run-start warning fire
    again that evening, and have no reachable way to act on it short of
    abandoning a part-finished multi-night session. The remedy the warning
    names has to actually work on night two.

    ONLY WHEN THE STORED PLAN HAS NO TEMPERATURE AT ALL, which is the narrow
    thing that makes this safe. Re-resolving unconditionally would let night
    two of a session run at -15 °C when nights one and three ran at -10 °C, and
    a session whose subs span two sensor temperatures cannot be calibrated
    against one dark library — trading this bug for a subtler one. A plan that
    never had a temperature has no such continuity to break.
    """
    if getattr(plan, "cool_to", None) is not None or setpoint_c is None:
        return plan
    return plan.model_copy(update={"cool_to": float(setpoint_c)})


def quota_unbounded(plan: SequencePlan, policy: "RunPolicy") -> bool:
    """True when starting ``plan`` in accepted-frame quota mode could run
    forever under persistent rejects (Task 4 review, IMPORTANT; public name —
    imported across module boundaries by the api route gates).

    ``engine._run_step``'s accepted-mode loop (spec §3) terminates a step only
    via: an accepted frame reaching ``step.count``, the per-step
    ``max_consecutive_rejects`` guard, the per-night
    ``max_consecutive_rejects_night`` guard (``NightQualityStop``), or a frozen
    stop boundary (``_enforce_stop_boundary`` -> ``StopTarget``, from
    ``schedule.stop_mode``/``max_run_min``), or the target's own maximum time
    (``Target.max_time_min``, #1094, ``_enforce_time_bound``). The no-progress
    watchdog only
    WARNs — it never raises. So when BOTH reject guards are disabled (0) AND
    ANY non-calibration target carries no stop boundary (fix round 2: one
    bounded target does not save a plan whose other target's step loop is
    boundary-less — that loop is just as unbounded on its own), a step whose
    quota can never be satisfied (e.g. persistent clouds) loops without any
    terminating bound.

    THE GUARDS MOVED (#239 stage A): both reject guards are now resolved from
    the rig's standards unless this plan overrides them, so the question cannot
    be answered from the plan alone - hence ``policy``. A caller that passed only
    the plan would read a bare ``None`` as "no guard" and refuse every accepted-
    quota run on a rig whose standards set one.

    Calibration targets never enter the quota loop (``quota = count_mode ==
    "accepted" and not target.calibration`` in ``_run_step``), so they're
    excluded here; a plan with no non-calibration targets is never unbounded
    by this rule.

    A "time" stop with a BLANK ``stop_time`` is unbounded too (backlog
    WP-09, #191: a Clock-time stop left empty on the card never arrives,
    the same as no stop at all), matching ``flows.doctor``'s M9, which
    this plan's compile route runs beside this check (#328); the two must
    agree, or a doctor warning that promises "Run will refuse it" would be
    a plan Run actually accepts, or the reverse."""
    if plan.count_mode != "accepted":
        return False
    if policy.max_consecutive_rejects or policy.max_consecutive_rejects_night:
        return False
    def unbounded(t: Target) -> bool:
        sched = t.schedule
        return ((sched.stop_mode == "none"
                or (sched.stop_mode == "time" and not sched.stop_time))
                and not sched.max_run_min and not t.max_time_min)
    return any(unbounded(t) for t in plan.targets if not t.calibration)


def _names_rules_resolve(plan: SequencePlan) -> set[str]:
    """Every target name an ENABLED instruction looks up, spelled the way the
    engine compares it.

    Two lookups, two spellings, because the engine has two. ``only_target`` is
    compared exactly as written (``instructions.evaluate_instructions``); a
    ``run_target``/``skip_target`` destination is stripped before it is looked
    up (``engine._apply_jump``, ``engine._dispatch_actions``), so " M42 " lands
    on the first M42. A disabled rule is skipped before either lookup, so it
    names nothing."""
    names: set[str] = set()
    for rule in plan.instructions:
        if not rule.enabled:
            continue
        if rule.only_target is not None:
            names.add(rule.only_target)
        if rule.action in ("run_target", "skip_target"):
            names.add((rule.target_arg or "").strip())
    return names


def _repeats(keys: list[str]) -> dict[str, list[int]]:
    """Each key seen more than once -> the positions it was seen at, in order
    of first appearance, so the answer reads in plan order."""
    seen: dict[str, list[int]] = {}
    for i, key in enumerate(keys):
        seen.setdefault(key, []).append(i)
    return {key: at for key, at in seen.items() if len(at) > 1}


def _gate_cycles(plan: SequencePlan) -> list[tuple[list[str], list[str]]]:
    """Each cycle of ``after_group`` gates between groups, as ``(groups,
    path)``: the groups caught in it in plan order, and one way round it from
    the first of them, ``[a, b, a]``. [] when the gates run one way.

    A member's gate holds its WHOLE group, not just the member: the group is
    done only when every panel is (spec 1.6), and the gated panel is one of
    them. So the edge runs from the member's own group to the group it waits
    for, and two groups whose members wait on each other are a cycle although
    no single target waits on itself. A follower in no group is no edge:
    nothing waits for it. This is the plan as written, which is what a start
    check grades: the engine does not read a member's gate yet (#330), and
    the compile writes one on every panel of a mosaic that waits for another.

    A member's gate on its own group is left out. It is a cycle of one, and
    ``plan_identity_errors`` gives it a sentence of its own that names the
    target; counting it here would refuse the same gate twice.

    Groups that reach each other form one entry, however many ways round
    them there are, so a plan is refused once per knot and not once per
    group in it. A plan holds a handful of groups, so reachability from each
    one is cheap, and it reads more plainly than an SCC algorithm would."""
    order = list(dict.fromkeys(g.id for g in plan.groups))
    edges: dict[str, dict[str, None]] = {gid: {} for gid in order}
    for t in plan.targets:
        if (t.mosaic_group in edges and t.after_group in edges
                and t.after_group != t.mosaic_group):
            edges[t.mosaic_group][t.after_group] = None

    def reached_from(start: str) -> set[str]:
        seen: set[str] = set()
        todo = list(edges[start])
        while todo:
            gid = todo.pop()
            if gid not in seen:
                seen.add(gid)
                todo.extend(edges[gid])
        return seen

    reach = {gid: reached_from(gid) for gid in order}
    cycles: list[tuple[list[str], list[str]]] = []
    placed: set[str] = set()
    for gid in order:
        # On a cycle exactly when its gates lead back to it.
        if gid in placed or gid not in reach[gid]:
            continue
        knot = [h for h in order if h in reach[gid] and gid in reach[h]]
        placed.update(knot)
        cycles.append((knot, _shortest_way_round(gid, edges)))
    return cycles


def _shortest_way_round(start: str, edges: dict[str, dict[str, None]]
                        ) -> list[str]:
    """The fewest gates from ``start`` back to itself, ``[start, ..., start]``,
    breadth first in plan order so the sentence is the same every time.
    Called only for a group on a cycle, so the way round exists."""
    came_from: dict[str, str] = {}
    frontier = [start]
    while frontier:
        following: list[str] = []
        for gid in frontier:
            for to in edges[gid]:
                if to == start:
                    back = [gid]
                    while back[-1] != start:
                        back.append(came_from[back[-1]])
                    return back[::-1] + [start]
                if to not in came_from:
                    came_from[to] = gid
                    following.append(to)
        frontier = following
    return [start, start]                   # pragma: no cover - see above


def _and_list(items: list[str]) -> str:
    """'a', 'a and b', 'a, b and c'."""
    return items[0] if len(items) == 1 else \
        f"{', '.join(items[:-1])} and {items[-1]}"


def _strategy_errors(plan: SequencePlan) -> list[str]:
    """What ``plan_identity_errors`` refuses about a group's ``pool_strategy``
    (#183): a strategy on a mosaic, a rule the run would not follow."""
    errors: list[str] = []
    for g in plan.groups:
        if g.kind != "pool" and g.pool_strategy is not None:
            label = f"group {g.id!r}" + (f" ({g.name!r})" if g.name else "")
            errors.append(f"{label} is a mosaic and names the pool strategy "
                          f"{g.pool_strategy!r}, which only a pool follows")
    return errors


def plan_identity_errors(plan: SequencePlan) -> list[str]:
    """Why ``plan`` must not start, one sentence per problem, or [] (#156,
    spec 3.5). Pure: every problem at once, so a plan is fixed in one pass
    rather than one refusal per round trip.

    Refused:

    * a repeated TARGET id;
    * a repeated STEP id anywhere in the plan. The session ledger counts frames
      by step id alone (``Session.accepted_by_step``), so one step's frames
      would count for every copy, and in accepted mode copies 2 to N read
      complete the moment the first finishes;
    * a repeated GROUP ID (#307). Members, ``after_group`` gates, the group
      runs and the set-aside records all find a group by its id, and would
      answer for whichever entry they met first;
    * a GROUP WITH NO MEMBERS: no target's ``mosaic_group`` equals its id.
      Every panel skipped, or a hand edit; the group driver would run a mosaic
      of nothing;
    * a MEMBER LISTED IN ITS OWN GROUP'S ``skipped_ids`` (#307). A skipped
      panel is dropped by the compile and is no member (spec 5.9), so the
      engine and CONTINUE would disagree about whether it is shot. Another
      group's list says nothing about it;
    * a TARGET LISTED IN THE PLAN'S OWN ``skipped_ids`` (#335), the list of
      panels of blocks the compile left out whole, for the same reason;
    * a POOL STRATEGY ON A MOSAIC (#183, ``_strategy_errors``);
    * a CALIBRATION TARGET IN A GROUP. Darks, bias and flats skip the slew,
      the centring, the focus and the guider, and a member is hopped to,
      centred and angle-checked, so the two cannot both hold. A calibration
      target whose ``mosaic_group`` names no group is in no group;
    * an ``after_group`` THAT NAMES NO GROUP: a gate on nothing never opens;
    * a MEMBER WHOSE ``after_group`` IS ITS OWN GROUP (#307): it waits while
      its group has live members, and it is one of them;
    * a CYCLE OF ``after_group`` GATES between groups (#307), a mutual pair
      included: the same gate that never opens, reached round a loop rather
      than through a missing id (``_gate_cycles``);
    * a NEGATIVE ``panel_row`` OR ``panel_col`` (#287). The member's first
      light frame names its panel with ``naming.panel_label``, which raises
      for it, and the run ends in ``error`` there. Checked on every target,
      member or not: the grid position is 0-based wherever it is set;
    * a repeated target NAME that an enabled instruction names. A jump resolves
      the first target with the name and an ``only_target`` gate fires on every
      one, so the rule cannot say which it meant;
    * EVERY repeated target name in a plan that carries groups. The log, the
      published state and the set-aside report speak in panel labels and
      target names (spec 6.9), and a panel's label is its block's name, so two
      targets with one name leave no sentence that says which.

    A repeated name is otherwise NOT refused: the classic Plan appends the same
    object twice routinely (``store.ts`` ``addTargetsToPlan``), each copy has
    its own ids and counts on its own, and refusing it would strand dormant
    sessions. ``duplicate_name_warning`` says it instead. "Carries groups"
    means ``plan.groups``, not any ``mosaic_group``: a Plan-UI mosaic sets
    ``mosaic_group`` with no group entry and keeps today's behaviour, and its
    stored sessions must keep resuming.

    CALLED ON EVERY ``engine.start`` PATH, NEVER A MODEL VALIDATOR, and never
    a ``Field`` bound either, which is a validator by another name.
    ``SessionStore.load_all`` and ``active`` skip a file that fails validation
    without a word, so a validator would make every stored session holding
    such a plan vanish on upgrade - out of the list, out of ``recoverable``
    and ``armed`` - where a refused start keeps it listed and says why."""
    targets = plan.targets
    errors: list[str] = []
    for tid, at in _repeats([t.id for t in targets]).items():
        errors.append(f"target id {tid!r} is used by {len(at)} targets "
                      f"({', '.join(repr(targets[i].name) for i in at)})")
    steps = [(t.name, n, s.id)
             for t in targets for n, s in enumerate(t.steps, start=1)]
    for sid, at in _repeats([sid for _name, _n, sid in steps]).items():
        where = ", ".join(f"{steps[i][0]!r} step {steps[i][1]}" for i in at)
        errors.append(f"step id {sid!r} is used by {len(at)} steps ({where}), "
                      f"and frames are counted by step id alone")
    groups = plan.groups
    for gid, at in _repeats([g.id for g in groups]).items():
        names = ", ".join(repr(groups[i].name) if groups[i].name else "unnamed"
                          for i in at)
        errors.append(f"group id {gid!r} is used by {len(at)} groups "
                      f"({names}), and members, gates and set-aside records "
                      f"find a group by its id alone")
    group_ids = {g.id for g in groups}
    members = {t.mosaic_group for t in targets}
    for g in groups:
        if g.id not in members:
            label = f"group {g.id!r}" + (f" ({g.name!r})" if g.name else "")
            errors.append(f"{label} has no members: no target's mosaic_group "
                          f"names it, so it is not a mosaic")
    # Keyed by group id, so a target is read against its OWN group's list
    # only, and against every entry of a repeated id (refused above anyway).
    skipped: dict[str, set[str]] = {}
    for g in groups:
        skipped.setdefault(g.id, set()).update(g.skipped_ids)
    for t in targets:
        if t.id in skipped.get(t.mosaic_group, ()):
            errors.append(f"target {t.name!r} is in group {t.mosaic_group!r} "
                          f"and in its skipped_ids; a skipped panel is not "
                          f"shot, and a member is")
    # The plan's own list (#335) names the panels of blocks the compile left
    # out whole, which are in no group and shoot nothing. A target the plan
    # shoots listed there is #307's disagreement one level up: the engine
    # would shoot it while CONTINUE read its frames as a skipped panel's.
    left_out = set(plan.skipped_ids)
    for t in targets:
        if t.id in left_out:
            errors.append(f"target {t.name!r} is in the plan's skipped_ids; "
                          f"a skipped panel is not shot, and a target is")
    errors.extend(_strategy_errors(plan))
    for t in targets:
        if t.calibration and t.mosaic_group in group_ids:
            errors.append(f"calibration target {t.name!r} is in group "
                          f"{t.mosaic_group!r}; darks, bias and flats are shot "
                          f"where the mount is, and a group member is a "
                          f"mosaic panel")
    for t in targets:
        if t.after_group is None:
            continue
        if t.after_group not in group_ids:
            errors.append(f"target {t.name!r} waits for group "
                          f"{t.after_group!r}, and the plan has no such group")
        elif t.after_group == t.mosaic_group:
            errors.append(f"target {t.name!r} is in group {t.mosaic_group!r} "
                          f"and waits for it: it waits for itself, so the "
                          f"gate never opens")
    names_of: dict[str, str] = {}
    for g in groups:
        names_of.setdefault(g.id, g.name)
    for knot, way_round in _gate_cycles(plan):
        listed = _and_list([f"{gid!r}" + (f" ({names_of[gid]!r})"
                                          if names_of[gid] else "")
                            for gid in knot])
        errors.append(f"groups {listed} wait for each other "
                      f"({' -> '.join(repr(gid) for gid in way_round)}): a "
                      f"member's after_group holds its whole group, so none "
                      f"of their gates ever opens")
    for t in targets:
        below = [f"{axis} {at}"
                 for axis, at in (("row", t.panel_row), ("col", t.panel_col))
                 if at is not None and at < 0]
        if below:
            errors.append(f"target {t.name!r} has panel "
                          f"{' and '.join(below)}; panel rows and columns "
                          f"are 0-based")
    named = _names_rules_resolve(plan)
    for name, at in _repeats([t.name for t in targets]).items():
        # One sentence per name. A rule naming it is the sharper reason.
        if name in named:
            errors.append(f"target name {name!r} is used by {len(at)} targets "
                          f"and an instruction names it, so the rule cannot "
                          f"tell them apart")
        elif plan.groups:
            errors.append(f"target name {name!r} is used by {len(at)} targets "
                          f"and the plan carries groups, so a panel label "
                          f"cannot tell them apart")
    return errors


def duplicate_name_warning(plan: SequencePlan) -> str | None:
    """The warning for every repeated target name ``plan_identity_errors`` does
    not refuse, or None. The start goes ahead; this says what the operator may
    not have meant, and what would break if they later added a rule by name.

    A plan that carries groups has no such name: every repeat in it is
    refused, and a refused name is not offered as a warning as well."""
    if plan.groups:
        return None
    named = _names_rules_resolve(plan)
    repeats = [(name, len(at))
               for name, at in _repeats([t.name for t in plan.targets]).items()
               if name not in named]
    if not repeats:
        return None
    listed = ", ".join(f"{name!r} x{n}" for name, n in repeats)
    return (f"targets share a name ({listed}); they run and count separately, "
            f"but an instruction could not name just one of them")
