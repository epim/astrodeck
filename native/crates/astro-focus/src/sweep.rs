// Copyright (c) 2026 James Penick
// This Source Code Form is subject to the terms of the Mozilla Public
// License, v. 2.0. If a copy of the MPL was not distributed with this
// file, You can obtain one at https://mozilla.org/MPL/2.0/.
//
// Provenance: reimplemented from the audited algorithm dossier
// docs/native-parity/algorithms/nina-autofocus.md (§3 StartAutoFocus, §3.1
// sweep + extension loop, §7 validation, §12 edge cases). No code copied
// from NINA.

//! The autofocus sweep as a pure policy state machine (dossier §3/§3.1/§7).
//!
//! The host drives it: call [`FocusSweep::next`] to get the next [`Step`];
//! on [`Step::MoveTo`] move the focuser (applying backlash — see
//! [`crate::backlash`]), expose, measure, then call
//! [`FocusSweep::add_measurement`] with the result and call `next` again.
//! [`Step::Done`] carries the [`FitOutcome`]; [`Step::Failed`] carries a
//! [`FailReason`] after the focuser has been told to restore to the start.
//!
//! The host may also ask what the next step *would* be for a hypothetical
//! measurement: [`FocusSweep::peek_next`] clones the machine, feeds the clone
//! that measurement and returns the `(Step, PendingKind)` the clone would
//! emit, leaving `self` untouched. That is what lets a host expose
//! speculatively straight through the sweep's turn-round instead of guessing
//! with a rule of thumb that only describes the descending half. The
//! [`PendingKind`] rides along on both `peek_next` and
//! [`FocusSweep::pending_kind`] so the host can *recognise* the validation
//! move (and the restore, and the baseline) rather than count points to it.
//!
//! All positions are focuser encoder steps. This machine emits **absolute**
//! target positions: NINA's relative "reposition then step" moves are folded
//! into the equivalent absolute measurement position (the intermediate stops
//! only served backlash direction, which the backlash layer now handles).
//! Pipelined move-while-analyzing timing is a host concern; the machine
//! preserves the measurement positions and their order exactly.

use crate::config::{AfMethod, FocusConfig};
use crate::fit::{
    build_outcome, compute_all_fits, determine_final_focus_point, passes_r_squared_gate,
    within_bounds, FitOutcome, FocusFits,
};
use crate::point::{insert_sorted, FocusPoint};
use crate::trendline::{self, TrendlineFit};

/// The next action the host must perform, returned by [`FocusSweep::next`].
#[derive(Debug, Clone)]
pub enum Step {
    /// Move the focuser to this absolute position, expose, measure, then call
    /// [`FocusSweep::add_measurement`] and [`FocusSweep::next`] again.
    MoveTo(i32),
    /// The run succeeded; the focuser is at the validated focus position.
    Done(FitOutcome),
    /// The run failed. A restore [`Step::MoveTo`] to the start was emitted
    /// immediately before this; the run is terminal.
    Failed(FailReason),
}

/// Why an autofocus run failed (dossier §7/§12).
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum FailReason {
    /// No trend points on either side of the minimum after the initial pass.
    NotEnoughSpread,
    /// A fit's R^2 was below the configured threshold (§7.1).
    RSquaredBelowThreshold,
    /// The selected focus position fell outside the measured range (§7.2).
    OutOfBounds,
    /// Re-measured HFR was worse than the start by more than 1.15x (§7.3).
    HfrWorseThanStart,
    /// The required fit could not be produced (too few usable points).
    FitUnavailable,
    /// The baseline move, an extension position or the validation move was
    /// handed out `max_unmeasured_tries` times without a measurement (host
    /// extension, off by default).
    NoMeasurement,
}

/// A buffered per-point measurement from the host.
#[derive(Debug, Clone, Copy)]
struct Meas {
    position: f64,
    value: f64,
    stdev: f64,
    star_count: u32,
}

/// What the most recently emitted [`Step::MoveTo`] expects back, reported by
/// [`FocusSweep::pending_kind`] and by [`FocusSweep::peek_next`].
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum PendingKind {
    /// Nothing is outstanding: the machine has not run yet, or the last step
    /// was [`Step::Done`]/[`Step::Failed`].
    None,
    /// The pre-sweep baseline HFR at the start position.
    Baseline,
    /// A sweep or extension point to be added to the curve.
    Point,
    /// The re-measure at the fitted focus that validates the run.
    Validation,
    /// The restore to the start position emitted just before [`Step::Failed`].
    Restore,
}

/// High-level stage of the run.
#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum Stage {
    Init,
    InitialSweep,
    Extending,
    Validate,
    AwaitValidation,
    RestoreFail,
    EmitFail,
    DoneOk,
    Terminal,
}

/// The autofocus sweep policy state machine.
#[derive(Debug, Clone)]
pub struct FocusSweep {
    cfg: FocusConfig,
    start: i32,
    reverse: bool,
    attempts: u32,
    baseline_done: bool,
    initial_hfr: f64,

    points: Vec<FocusPoint>,
    trend: Option<TrendlineFit>,

    stage: Stage,
    pending: PendingKind,
    last_measurement: Option<Meas>,

    sweep_positions: Vec<i32>,
    sweep_idx: usize,

    /// The initial-pass position most recently emitted: the one a host that
    /// calls [`FocusSweep::next`] without a measurement left unmeasured.
    last_initial_point: Option<i32>,
    /// How many times the initial pass has shrunk itself
    /// ([`FocusConfig::max_outer_caps`]).
    caps_used: u32,

    /// Set once a left-extension move has clamped to and measured position 0
    /// (dossier §3.1/§12: "focuser reached position 0" break). Checked at the
    /// start of the next extension decision so repeated left extensions at
    /// the lower bound cannot loop forever.
    hit_focuser_zero: bool,

    /// The point count at which a sweep that is still without a side gives up
    /// ([`FocusConfig::spread_extensions`]); decided once, the first time the
    /// extension stage finds no side, so a repeated `next()` cannot spend it.
    spread_limit: Option<usize>,
    /// Consecutive times the extension position was handed out and came back
    /// unmeasured ([`FocusConfig::max_unmeasured_tries`]).
    unmeasured_tries: u32,
    /// The extension position most recently handed out.
    last_extension_target: i32,
    /// The position and count a `NoMeasurement` failure was declared at.
    stuck: Option<(i32, u32)>,

    final_point: Option<(f64, f64)>,
    final_fits: Option<FocusFits>,
    final_move: i32,
    fail_reason: Option<FailReason>,
    outcome: Option<FitOutcome>,
}

impl FocusSweep {
    /// Create a sweep for `cfg` starting at focuser position `start_position`.
    pub fn new(cfg: FocusConfig, start_position: i32) -> Self {
        let reverse = cfg.reverse_sweep();
        FocusSweep {
            cfg,
            start: start_position,
            reverse,
            attempts: 1,
            baseline_done: false,
            initial_hfr: 0.0,
            points: Vec::new(),
            trend: None,
            stage: Stage::Init,
            pending: PendingKind::None,
            last_measurement: None,
            sweep_positions: Vec::new(),
            sweep_idx: 0,
            last_initial_point: None,
            caps_used: 0,
            hit_focuser_zero: false,
            spread_limit: None,
            unmeasured_tries: 0,
            last_extension_target: start_position,
            stuck: None,
            final_point: None,
            final_fits: None,
            final_move: start_position,
            fail_reason: None,
            outcome: None,
        }
    }

    /// The attempt number currently in progress (1-based).
    pub fn attempt(&self) -> u32 {
        self.attempts
    }

    /// The sweep's current `(step_size, offset_steps)`. It is what the host
    /// configured until the initial pass caps itself
    /// ([`FocusConfig::max_outer_caps`]), after which it is the smaller sweep
    /// the machine is now running, so a host can say what the sweep became.
    pub fn geometry(&self) -> (i32, i32) {
        (self.cfg.step_size, self.cfg.offset_steps)
    }

    /// The position and try count a `NoMeasurement` failure was declared at:
    /// what the host reports as "no measurement at N after K tries".
    pub fn stuck(&self) -> Option<(i32, u32)> {
        self.stuck
    }

    /// The focus points collected so far (position-sorted).
    pub fn points(&self) -> &[FocusPoint] {
        &self.points
    }

    /// What the most recently emitted [`Step::MoveTo`] expects back.
    /// [`PendingKind::None`] before the first [`FocusSweep::next`] and once the
    /// run is terminal.
    pub fn pending_kind(&self) -> PendingKind {
        self.pending
    }

    /// What [`FocusSweep::next`] *would* return if the most recent
    /// [`Step::MoveTo`] position measured `hfr`/`stdev`/`star_count` — without
    /// advancing this machine.
    ///
    /// The hypothetical is run on a clone (`self` is not mutated), so the host
    /// can start the next move and exposure while the current point is still
    /// being measured, and keep doing so across the sweep's turn-round. The
    /// second element is the clone's [`PendingKind`]: what that step would
    /// expect back, which is how a host recognises the validation move rather
    /// than counting points to it. A speculative frame is still only ever
    /// usable for the position the machine actually asks for.
    pub fn peek_next(
        &self,
        position: i32,
        hfr: f64,
        stdev: f64,
        star_count: u32,
    ) -> (Step, PendingKind) {
        let mut probe = self.clone();
        probe.add_measurement(position, hfr, stdev, star_count);
        let step = probe.next();
        (step, probe.pending)
    }

    /// Supply the measurement for the position of the most recent
    /// [`Step::MoveTo`]. `hfr` is the (already frame-averaged) measure,
    /// `stdev` its RMS error, and `star_count` the detected star count
    /// (`0` triggers the no-star sentinel). Buffered until the next
    /// [`FocusSweep::next`].
    pub fn add_measurement(&mut self, position: i32, hfr: f64, stdev: f64, star_count: u32) {
        self.last_measurement = Some(Meas {
            position: position as f64,
            value: hfr,
            stdev,
            star_count,
        });
    }

    /// Advance the state machine and return the next [`Step`]. Processes any
    /// buffered measurement first, then decides the next action.
    ///
    /// Named `next` per the sweep protocol; it is not an [`Iterator`].
    #[allow(clippy::should_implement_trait)]
    pub fn next(&mut self) -> Step {
        if self.last_measurement.is_some() {
            self.unmeasured_tries = 0;
        } else if self.awaiting_a_measurement() {
            // The position handed out last time came back unmeasured.
            self.unmeasured_tries += 1;
        }
        if self.pending == PendingKind::Point && self.last_measurement.is_none() {
            self.cap_outer_point();
        }
        if let Some(m) = self.last_measurement.take() {
            match self.pending {
                PendingKind::Baseline => {
                    self.initial_hfr = if m.star_count == 0 { 0.0 } else { m.value };
                    self.baseline_done = true;
                }
                PendingKind::Point => self.record_point(m),
                PendingKind::Validation => self.consume_validation(m),
                PendingKind::Restore | PendingKind::None => {}
            }
        }
        self.pending = PendingKind::None;
        self.decide()
    }

    /// Whether the move last handed out is one the machine cannot go past
    /// without a measurement: the baseline at the start, an extension position,
    /// or the validation move. These three hand the same move out again for as
    /// long as the host asks without one ([`FocusConfig::max_unmeasured_tries`]
    /// bounds them). The initial pass is not here: it skips or shrinks.
    fn awaiting_a_measurement(&self) -> bool {
        matches!(
            (self.stage, self.pending),
            (Stage::Init, PendingKind::Baseline)
                | (Stage::Extending, PendingKind::Point)
                | (Stage::AwaitValidation, PendingKind::Validation)
        )
    }

    /// Fail `NoMeasurement` at `position` when the move just handed out has
    /// come back unmeasured `max_unmeasured_tries` times (0 is off). Returns
    /// whether it did, with the stage already set to the restore.
    fn give_up_unmeasured(&mut self, position: i32) -> bool {
        let tries = self.cfg.max_unmeasured_tries;
        if tries == 0 || self.unmeasured_tries < tries {
            return false;
        }
        self.stuck = Some((position, self.unmeasured_tries));
        self.fail_reason = Some(FailReason::NoMeasurement);
        self.stage = Stage::RestoreFail;
        true
    }

    fn record_point(&mut self, m: Meas) {
        let value = if m.star_count == 0 { 0.0 } else { m.value };
        let fp = FocusPoint::new(m.position, value, m.stdev);
        insert_sorted(&mut self.points, fp);
        self.trend = match self.cfg.method {
            AfMethod::StarHfr => trendline::fit_star_hfr(&self.points),
            AfMethod::ContrastDetection => trendline::fit_contrast(&self.points),
        };
    }

    fn setup_initial_sweep(&mut self) {
        let offset = self.cfg.offset_steps;
        let step = self.cfg.step_size;
        self.sweep_positions = (0..=offset)
            .map(|i| {
                let d = (offset - i) * step;
                if self.reverse {
                    self.start - d
                } else {
                    self.start + d
                }
            })
            .collect();
        self.sweep_idx = 0;
    }

    /// The host asked for the next step without a measurement for the last
    /// initial-pass position: it could not measure it. While no point has
    /// measured, and caps remain, the pass restarts with its outer point at half
    /// the unmeasured distance from `start` (the step to match, floored at
    /// `min_step`), so the next point is nearer the start and the pass still
    /// only descends. The cost is stated here and not hidden: an outer frame
    /// that is unmeasurable for a passing reason (a satellite, a gust) halves
    /// the sweep, which leaves a narrower V and not a failure. At most
    /// `max_outer_caps` caps, so a sweep stays above wings 1.5x the tip. With
    /// no cap left, or none that would shrink the sweep, the unmeasured
    /// position is skipped, as NINA does.
    fn cap_outer_point(&mut self) {
        let Some(unmeasured) = self.last_initial_point else {
            return;
        };
        if self.stage != Stage::InitialSweep
            || !self.points.is_empty()
            || self.caps_used >= self.cfg.max_outer_caps
        {
            return;
        }
        let distance = (unmeasured - self.start).abs();
        let Some((step, sides)) =
            capped_geometry(distance, self.cfg.offset_steps, self.cfg.min_step)
        else {
            return;
        };
        self.caps_used += 1;
        self.cfg.step_size = step;
        self.cfg.offset_steps = sides;
        self.setup_initial_sweep();
    }

    fn decide(&mut self) -> Step {
        match self.stage {
            Stage::Init => {
                if self.cfg.baseline_needed() && !self.baseline_done {
                    if self.give_up_unmeasured(self.start) {
                        return self.decide();
                    }
                    self.pending = PendingKind::Baseline;
                    return Step::MoveTo(self.start);
                }
                self.setup_initial_sweep();
                self.stage = Stage::InitialSweep;
                self.decide()
            }
            Stage::InitialSweep => {
                if self.sweep_idx < self.sweep_positions.len() {
                    let pos = self.sweep_positions[self.sweep_idx];
                    self.sweep_idx += 1;
                    self.last_initial_point = Some(pos);
                    self.pending = PendingKind::Point;
                    Step::MoveTo(pos)
                } else {
                    self.stage = Stage::Extending;
                    self.decide()
                }
            }
            Stage::Extending => self.decide_extension(),
            Stage::Validate => self.decide_validate(),
            Stage::AwaitValidation => {
                // Reached only if the host calls next() without add_measurement
                // after a validation move; re-emit the validation move, up to
                // `max_unmeasured_tries` times.
                if self.give_up_unmeasured(self.final_move) {
                    return self.decide();
                }
                self.pending = PendingKind::Validation;
                Step::MoveTo(self.final_move)
            }
            Stage::RestoreFail => {
                self.stage = Stage::EmitFail;
                self.pending = PendingKind::Restore;
                Step::MoveTo(self.start)
            }
            Stage::EmitFail => {
                self.stage = Stage::Terminal;
                Step::Failed(self.fail_reason.unwrap_or(FailReason::FitUnavailable))
            }
            Stage::DoneOk => {
                self.stage = Stage::Terminal;
                Step::Done(self.outcome.take().expect("outcome present at DoneOk"))
            }
            Stage::Terminal => Step::Failed(self.fail_reason.unwrap_or(FailReason::FitUnavailable)),
        }
    }

    fn decide_extension(&mut self) -> Step {
        // NINA's "focuser reached position 0" break (dossier §3.1/§12): the
        // previous extension move already clamped to and measured position 0.
        // Stop collecting and proceed straight to fitting, even if a quota
        // was not met — checked before anything else so this can't loop.
        if self.hit_focuser_zero {
            self.stage = Stage::Validate;
            return self.decide();
        }
        let trend = match self.trend.clone() {
            Some(t) => t,
            None => {
                self.fail_reason = Some(FailReason::NotEnoughSpread);
                self.stage = Stage::RestoreFail;
                return self.decide();
            }
        };

        // A position handed out `max_unmeasured_tries` times without a
        // measurement coming back ends the sweep, before anything below can
        // hand it out again (host extension, off by default).
        if self.give_up_unmeasured(self.last_extension_target) {
            return self.decide();
        }

        let left = trend.left.points.len() as i32;
        let right = trend.right.points.len() as i32;

        // No spread on either side -> hard fail, no reattempt (dossier §3.1),
        // unless `spread_extensions` allows further points.
        let no_spread = left == 0 && right == 0;
        if no_spread && self.points.len() >= self.spread_limit() {
            self.fail_reason = Some(FailReason::NotEnoughSpread);
            self.stage = Stage::RestoreFail;
            return self.decide();
        }

        let pivot_x = trend.pivot.0;
        let zeros_left = self
            .points
            .iter()
            .filter(|p| p.position < pivot_x && p.value == 0.0)
            .count() as i32;
        let zeros_right = self
            .points
            .iter()
            .filter(|p| p.position > pivot_x && p.value == 0.0)
            .count() as i32;
        let offset = self.cfg.offset_steps;

        // Both sides satisfied (trend + zero points) -> proceed to fitting.
        if right + zeros_right >= offset && left + zeros_left >= offset {
            self.stage = Stage::Validate;
            return self.decide();
        }

        // Runaway guard: exceeded max points -> stop collecting, still fit.
        if self.points.len() as u32 > self.cfg.max_points() {
            self.stage = Stage::Validate;
            return self.decide();
        }

        let step = self.cfg.step_size;
        let target = if left < offset && zeros_left < offset {
            let raw = self.points.first().unwrap().position.round_ties_even() as i32 - step;
            if raw <= 0 {
                // A real focuser clamps to its lower bound; NINA still
                // measures the clamped point and adds it to the curve, only
                // breaking out of the extension loop on the *next* check
                // (dossier §3.1/§12: `focuser.position() == 0` break).
                self.hit_focuser_zero = true;
                0
            } else {
                raw
            }
        } else if right < offset && zeros_right < offset {
            self.points.last().unwrap().position.round_ties_even() as i32 + step
        } else {
            self.stage = Stage::Validate;
            return self.decide();
        };

        // The allowance never takes the sweep past its configured span.
        if no_spread && (target - self.start).abs() > self.cfg.offset_steps * self.cfg.step_size {
            self.fail_reason = Some(FailReason::NotEnoughSpread);
            self.stage = Stage::RestoreFail;
            return self.decide();
        }

        self.pending = PendingKind::Point;
        self.last_extension_target = target;
        Step::MoveTo(target)
    }

    /// The point count at which a sweep that still has no side gives up. It is
    /// fixed the first time the extension stage finds no side, from the points
    /// then measured, and not counted per call: a host that asks again without
    /// a measurement (`max_unmeasured_tries`) re-enters with the same count and
    /// must not spend the allowance. The allowance applies only when at least
    /// two points measured and at least one initial position did not, so a
    /// flat curve that measured everywhere still fails at once.
    fn spread_limit(&mut self) -> usize {
        let n = self.points.len();
        if let Some(limit) = self.spread_limit {
            return limit;
        }
        let eligible = self.cfg.spread_extensions > 0 && n >= 2 && n < self.sweep_positions.len();
        let limit = if eligible {
            n + self.cfg.spread_extensions as usize
        } else {
            n
        };
        self.spread_limit = Some(limit);
        limit
    }

    fn decide_validate(&mut self) -> Step {
        let fits = compute_all_fits(&self.points, self.cfg.method);
        let final_pt = determine_final_focus_point(self.cfg.method, self.cfg.curve_fitting, &fits);
        let (fx, fy) = match final_pt {
            Some(p) => p,
            None => {
                self.fail_or_reattempt(FailReason::FitUnavailable);
                return self.decide();
            }
        };

        if !passes_r_squared_gate(
            self.cfg.method,
            self.cfg.curve_fitting,
            &fits,
            self.cfg.r_squared_threshold,
        ) {
            self.fail_or_reattempt(FailReason::RSquaredBelowThreshold);
            return self.decide();
        }
        if !within_bounds(&self.points, fx) {
            self.fail_or_reattempt(FailReason::OutOfBounds);
            return self.decide();
        }

        // Passed the pre-move gates: move to the final point (truncated toward
        // zero, dossier §7.3) and re-measure to validate.
        self.final_point = Some((fx, fy));
        self.final_fits = Some(fits);
        self.final_move = fx.trunc() as i32;
        self.stage = Stage::AwaitValidation;
        self.pending = PendingKind::Validation;
        Step::MoveTo(self.final_move)
    }

    fn consume_validation(&mut self, m: Meas) {
        let new_hfr = if m.star_count == 0 { 0.0 } else { m.value };
        let baseline_mode =
            self.cfg.method == AfMethod::StarHfr && self.cfg.r_squared_threshold <= 0.0;
        let ok = if baseline_mode {
            !(self.initial_hfr != 0.0 && new_hfr > self.initial_hfr * 1.15)
        } else {
            true
        };

        if ok {
            let (_, fy) = self.final_point.expect("final point present");
            let fits = self.final_fits.take().expect("fits present");
            let outcome = build_outcome(
                self.cfg.method,
                self.cfg.curve_fitting,
                &fits,
                self.final_move,
                fy,
                &self.points,
            );
            self.outcome = Some(outcome);
            self.stage = Stage::DoneOk;
        } else {
            self.fail_or_reattempt(FailReason::HfrWorseThanStart);
        }
    }

    /// Reattempt from the start (points cleared, baseline retained) while
    /// attempts remain, else restore to start and fail (dossier §3/§7).
    fn fail_or_reattempt(&mut self, reason: FailReason) {
        if self.attempts < self.cfg.total_number_of_attempts {
            self.attempts += 1;
            self.points.clear();
            self.trend = None;
            self.sweep_positions.clear();
            self.sweep_idx = 0;
            self.hit_focuser_zero = false;
            self.spread_limit = None;
            self.unmeasured_tries = 0;
            self.stuck = None;
            self.final_point = None;
            self.final_fits = None;
            self.stage = Stage::Init;
        } else {
            self.fail_reason = Some(reason);
            self.stage = Stage::RestoreFail;
        }
    }
}

/// The `(step, offset_steps)` an initial pass shrinks to when the point
/// `distance` steps from `start` cannot be measured, or `None` when no
/// smaller sweep exists. The outer point goes to half `distance`, no nearer
/// than two `min_step`s; the step follows (`outer / offset_steps`), and when
/// that falls under `min_step` the step is `min_step` and the sweep has fewer
/// sides, never under 2 (or the configured count when it is smaller).
fn capped_geometry(distance: i32, offset_steps: i32, min_step: i32) -> Option<(i32, i32)> {
    let min_step = min_step.max(1);
    let offset_steps = offset_steps.max(1);
    let outer = (distance / 2).max(2 * min_step);
    let mut new_step = (outer as f64 / offset_steps as f64).round() as i32;
    let mut sides = offset_steps;
    if new_step < min_step {
        new_step = min_step;
        sides = (outer / min_step).max(2).min(offset_steps);
    }
    (new_step * sides < distance).then_some((new_step, sides))
}

#[cfg(test)]
mod tests {
    use super::*;
    use crate::config::{CurveFitting, FocusConfig};

    const STEP: i32 = 350;
    const OFFSET: i32 = 4;

    fn cfg() -> FocusConfig {
        FocusConfig {
            step_size: STEP,
            offset_steps: OFFSET,
            curve_fitting: CurveFitting::Hyperbolic,
            r_squared_threshold: 0.7,
            ..FocusConfig::default()
        }
    }

    /// The V shape the rig actually measures: a hyperbola with a 2.5 px waist
    /// and a 47-steps-per-pixel flank, so `focus +/- offset*step` reaches about
    /// 30 px the way a real nine-point sweep does.
    fn hyperbola(focus: i32) -> impl Fn(i32) -> (f64, f64, u32) {
        move |pos| {
            let d = (pos - focus) as f64 / 47.0;
            ((2.5f64 * 2.5 + d * d).sqrt(), 0.1, 30)
        }
    }

    /// `Step` carries a `FitOutcome` that is not `PartialEq`; the derived
    /// `Debug` is the whole value, so compare that.
    fn label(s: &Step) -> String {
        format!("{s:?}")
    }

    #[test]
    fn peek_does_not_move_the_machine() {
        // Two identical machines, one of which is peeked at every point with
        // both the true measurement and a nonsense one. They must stay in
        // lockstep: same emitted positions, same curve, same terminal step.
        let focus = 12_000;
        let curve = hyperbola(focus);
        let mut peeked = FocusSweep::new(cfg(), focus);
        let mut plain = FocusSweep::new(cfg(), focus);

        let mut a = peeked.next();
        let mut b = plain.next();
        for _ in 0..500 {
            let pos = match (&a, &b) {
                (Step::MoveTo(p), Step::MoveTo(q)) => {
                    assert_eq!(p, q, "the peeked run emitted a different position");
                    *p
                }
                _ => break,
            };
            let (hfr, sd, n) = curve(pos);

            let points_before = peeked.points().to_vec();
            let kind_before = peeked.pending_kind();
            let attempt_before = peeked.attempt();
            let _ = peeked.peek_next(pos, hfr, sd, n);
            let _ = peeked.peek_next(pos, 99.0, 9.0, 0);
            assert_eq!(
                peeked.points(),
                points_before.as_slice(),
                "peek added a point"
            );
            assert_eq!(
                peeked.pending_kind(),
                kind_before,
                "peek changed the pending kind"
            );
            assert_eq!(peeked.attempt(), attempt_before, "peek changed the attempt");

            peeked.add_measurement(pos, hfr, sd, n);
            plain.add_measurement(pos, hfr, sd, n);
            a = peeked.next();
            b = plain.next();
        }

        assert!(matches!(a, Step::Done(_)), "expected Done, got {a:?}");
        assert_eq!(
            label(&a),
            label(&b),
            "the peeked run diverged from the plain one"
        );
        assert_eq!(peeked.points(), plain.points());
    }

    #[test]
    fn peek_agrees_with_the_step_the_engine_actually_takes() {
        // THE PROPERTY THE HOST BETS AN EXPOSURE ON. At every point of a clean
        // sweep, what peek says the engine will ask for is what it then asks
        // for -- the extensions, the validation move and Done included.
        let focus = 12_000;
        let curve = hyperbola(focus);
        let mut sweep = FocusSweep::new(cfg(), focus);

        let mut step = sweep.next();
        let mut checked = 0usize;
        for _ in 0..500 {
            let pos = match &step {
                Step::MoveTo(p) => *p,
                _ => break,
            };
            let (hfr, sd, n) = curve(pos);
            let (peeked, peeked_kind) = sweep.peek_next(pos, hfr, sd, n);
            sweep.add_measurement(pos, hfr, sd, n);
            step = sweep.next();
            assert_eq!(label(&peeked), label(&step), "peek disagreed after {pos}");
            assert_eq!(
                peeked_kind,
                sweep.pending_kind(),
                "peeked kind disagreed after {pos}"
            );
            checked += 1;
        }

        assert!(matches!(step, Step::Done(_)), "expected Done, got {step:?}");
        assert!(
            checked >= 9,
            "only {checked} points checked, expected the full sweep"
        );
    }

    #[test]
    fn peek_sees_the_turn_round_the_descending_rule_of_thumb_cannot() {
        // Focus two steps ABOVE the start: the initial pass and the left
        // extensions all walk down, then the engine turns and extends UP from
        // the highest point measured. A `pos - step` guess is wrong exactly
        // there; peek is not.
        let start = 10_000;
        let focus = start + 2 * STEP;
        let curve = hyperbola(focus);
        let mut sweep = FocusSweep::new(cfg(), start);

        let mut highest = i32::MIN;
        let mut turn: Option<(i32, i32, PendingKind)> = None;
        let mut step = sweep.next();
        for _ in 0..500 {
            let pos = match &step {
                Step::MoveTo(p) => *p,
                _ => break,
            };
            highest = highest.max(pos);
            let (hfr, sd, n) = curve(pos);
            let (peeked, kind) = sweep.peek_next(pos, hfr, sd, n);
            if let Step::MoveTo(next_pos) = peeked {
                if next_pos > pos && turn.is_none() {
                    turn = Some((highest, next_pos, kind));
                }
            }
            sweep.add_measurement(pos, hfr, sd, n);
            step = sweep.next();
        }

        let (highest_at_turn, target, kind) = turn.expect("the sweep never turned round");
        assert_eq!(
            target,
            highest_at_turn + STEP,
            "the right extension must continue one step above the highest point"
        );
        assert_eq!(
            kind,
            PendingKind::Point,
            "the turn-round is still a curve point"
        );
        assert!(matches!(step, Step::Done(_)), "expected Done, got {step:?}");
    }

    #[test]
    fn peek_recognises_the_validation_move() {
        // Once both sides are satisfied the engine fits and moves to the
        // fitted focus. The host must not have to count points to know that:
        // the peeked kind says so, and the position is the focus.
        let focus = 12_000;
        let curve = hyperbola(focus);
        let mut sweep = FocusSweep::new(cfg(), focus);

        let mut validation: Option<i32> = None;
        let mut kinds_before_it: Vec<PendingKind> = Vec::new();
        let mut step = sweep.next();
        for _ in 0..500 {
            let pos = match &step {
                Step::MoveTo(p) => *p,
                _ => break,
            };
            let (hfr, sd, n) = curve(pos);
            let (peeked, kind) = sweep.peek_next(pos, hfr, sd, n);
            if kind == PendingKind::Validation && validation.is_none() {
                match peeked {
                    Step::MoveTo(p) => validation = Some(p),
                    other => panic!("a validation kind must carry a MoveTo, got {other:?}"),
                }
            } else if validation.is_none() {
                kinds_before_it.push(kind);
            }
            sweep.add_measurement(pos, hfr, sd, n);
            step = sweep.next();
        }

        let target = validation.expect("no validation move was ever peeked");
        assert!(
            (target - focus).abs() <= STEP,
            "the validation move went to {target}, more than a step from {focus}"
        );
        assert!(
            kinds_before_it.iter().all(|k| *k == PendingKind::Point),
            "everything before the validation move is a curve point: {kinds_before_it:?}"
        );
        assert!(matches!(step, Step::Done(_)), "expected Done, got {step:?}");
    }

    #[test]
    fn pending_kind_names_every_move_of_a_good_run() {
        let focus = 12_000;
        let curve = hyperbola(focus);

        // The baseline pass exists only when the R^2 gate is off (STARHFR).
        let baseline_cfg = FocusConfig {
            r_squared_threshold: 0.0,
            curve_fitting: CurveFitting::Trendlines,
            ..cfg()
        };
        let mut baseline_run = FocusSweep::new(baseline_cfg, focus);
        assert_eq!(
            baseline_run.pending_kind(),
            PendingKind::None,
            "before the first next()"
        );
        match baseline_run.next() {
            Step::MoveTo(p) => assert_eq!(p, focus, "the baseline is measured at the start"),
            other => panic!("expected the baseline MoveTo, got {other:?}"),
        }
        assert_eq!(baseline_run.pending_kind(), PendingKind::Baseline);

        // The gated config skips the baseline: every swept point is a Point,
        // the last move is the Validation, and Done clears the kind.
        let mut sweep = FocusSweep::new(cfg(), focus);
        let mut kinds: Vec<PendingKind> = Vec::new();
        let mut step = sweep.next();
        for _ in 0..500 {
            let pos = match &step {
                Step::MoveTo(p) => *p,
                _ => break,
            };
            kinds.push(sweep.pending_kind());
            let (hfr, sd, n) = curve(pos);
            sweep.add_measurement(pos, hfr, sd, n);
            step = sweep.next();
        }

        assert!(matches!(step, Step::Done(_)), "expected Done, got {step:?}");
        assert_eq!(
            sweep.pending_kind(),
            PendingKind::None,
            "Done leaves nothing pending"
        );
        assert_eq!(kinds.last(), Some(&PendingKind::Validation));
        assert!(
            kinds[..kinds.len() - 1]
                .iter()
                .all(|k| *k == PendingKind::Point),
            "every swept move is a Point: {kinds:?}"
        );
        assert_eq!(OFFSET, 4, "the shape above assumes the nine-point sweep");
    }

    #[test]
    fn pending_kind_names_the_restore_on_the_failure_path() {
        // A perfectly flat curve has no trend on either side: NotEnoughSpread,
        // preceded by a restore move back to the start.
        let start = 12_000;
        let mut sweep = FocusSweep::new(cfg(), start);

        let mut last_move: Option<(i32, PendingKind)> = None;
        let mut step = sweep.next();
        for _ in 0..500 {
            let pos = match &step {
                Step::MoveTo(p) => *p,
                _ => break,
            };
            last_move = Some((pos, sweep.pending_kind()));
            sweep.add_measurement(pos, 3.0, 0.1, 30);
            step = sweep.next();
        }

        assert!(
            matches!(step, Step::Failed(FailReason::NotEnoughSpread)),
            "expected NotEnoughSpread, got {step:?}"
        );
        assert_eq!(
            last_move,
            Some((start, PendingKind::Restore)),
            "the move before Failed is the restore to the start"
        );
        assert_eq!(
            sweep.pending_kind(),
            PendingKind::None,
            "Failed leaves nothing pending"
        );
    }
    // ---- the initial pass shrinks when its outer point cannot be measured ----

    const CAP_START: i32 = 11_170;

    fn capping_cfg(max_outer_caps: u32) -> FocusConfig {
        FocusConfig {
            step_size: 56,
            offset_steps: 4,
            curve_fitting: CurveFitting::Hyperbolic,
            r_squared_threshold: 0.7,
            max_outer_caps,
            min_step: 25,
            ..FocusConfig::default()
        }
    }

    /// The 2026-10-19 field: a hyperbola with a 3.3 px waist at `CAP_START`
    /// that the host can measure out to `limit` steps either side and not
    /// beyond (a position outside it is never handed to `add_measurement`).
    fn drive_limited(sweep: FocusSweep, limit: i32) -> (Vec<i32>, Step, FocusSweep) {
        drive_field(sweep, limit, 3.3, 0.106)
    }

    /// The same, for a hyperbola of waist `waist` px and `slope` px per step.
    fn drive_field(
        mut sweep: FocusSweep,
        limit: i32,
        waist: f64,
        slope: f64,
    ) -> (Vec<i32>, Step, FocusSweep) {
        let mut emitted = Vec::new();
        for _ in 0..500 {
            match sweep.next() {
                Step::MoveTo(pos) => {
                    emitted.push(pos);
                    if emitted.len() >= 3 && emitted[emitted.len() - 3..].iter().all(|p| *p == pos)
                    {
                        // The extension asks for an unmeasurable position again
                        // and again; the host gives up on it after three tries.
                        return (emitted, Step::Failed(FailReason::FitUnavailable), sweep);
                    }
                    let d = (pos - CAP_START) as f64;
                    if d.abs() <= limit as f64 {
                        let hfr = (waist * waist + (slope * d) * (slope * d)).sqrt();
                        sweep.add_measurement(pos, hfr, 0.1, 30);
                    }
                }
                end => return (emitted, end, sweep),
            }
        }
        panic!("sweep did not terminate");
    }

    fn offsets_of(emitted: &[i32]) -> Vec<i32> {
        emitted.iter().map(|p| p - CAP_START).collect()
    }

    #[test]
    fn without_caps_an_unmeasured_initial_point_is_skipped() {
        // The default (max_outer_caps 0) is NINA's order, unchanged: the three
        // unmeasured outer points are tried once each, then the pass goes on
        // and the engine gives up with one point on the high side.
        let (emitted, end, sweep) = drive_limited(FocusSweep::new(capping_cfg(0), CAP_START), 84);
        assert_eq!(
            offsets_of(&emitted),
            [224, 168, 112, 56, 0, 0],
            "the last move is the restore to the start"
        );
        assert!(
            matches!(end, Step::Failed(FailReason::NotEnoughSpread)),
            "{end:?}"
        );
        assert_eq!(sweep.geometry(), (56, 4));
    }

    #[test]
    fn two_caps_then_a_clean_sweep() {
        // The first unmeasured outer point (+224) halves the sweep, the second
        // (+112) halves it again down to the 25 step floor, and the sweep that
        // is left runs clean: every point measured, none counted against the
        // runaway guard, the pivot found on the fresh points.
        let (emitted, end, sweep) = drive_limited(FocusSweep::new(capping_cfg(2), CAP_START), 84);
        assert!(matches!(end, Step::Done(_)), "{end:?}");
        assert_eq!(sweep.geometry(), (25, 2));
        let offsets = offsets_of(&emitted);
        assert_eq!(
            offsets[..7],
            [224, 112, 50, 25, 0, -25, -50],
            "capped twice, then the unchanged descending pass: {offsets:?}"
        );
        assert_eq!(sweep.points().len(), 5, "the 25 x 2 sweep and nothing else");
        assert_eq!(offsets.len(), 8, "the validation move is the last");
        assert!(offsets[7].abs() <= 1, "fitted at the waist: {}", offsets[7]);
        // The direction rule: a capped pass still only descends until the
        // validation move, so no point is approached from a new side.
        assert!(
            offsets[..7].windows(2).all(|w| w[1] < w[0]),
            "emitted positions rise before the validation move: {offsets:?}"
        );
    }

    #[test]
    fn a_cap_is_one_halving_not_a_walk_to_the_floor() {
        // The 350 step default on a field that reaches 700 out (2026-10-17):
        // one cap puts the outer point at 700 and the pass measures all of it.
        let cfg = FocusConfig {
            step_size: 350,
            ..capping_cfg(2)
        };
        let (emitted, end, sweep) = drive_field(FocusSweep::new(cfg, CAP_START), 800, 2.9, 0.0764);
        let emitted = offsets_of(&emitted);
        assert!(matches!(end, Step::Done(_)), "{end:?}");
        assert_eq!(emitted[..6], [1400, 700, 525, 350, 175, 0], "{emitted:?}");
        assert_eq!(sweep.geometry(), (175, 4));
    }

    #[test]
    fn caps_stop_when_they_are_spent() {
        // With one cap the second unmeasured point (+112 of the 28 step pass)
        // is skipped as in NINA, and the geometry stays at the first cap.
        let (emitted, _end, sweep) = drive_limited(FocusSweep::new(capping_cfg(1), CAP_START), 84);
        assert_eq!(offsets_of(&emitted)[..3], [224, 112, 84]);
        assert_eq!(sweep.geometry(), (28, 4));
    }

    #[test]
    fn a_sweep_that_measures_nothing_pays_its_caps_and_fails_as_before() {
        let (emitted, end, sweep) = drive_limited(FocusSweep::new(capping_cfg(2), CAP_START), -1);
        assert_eq!(
            offsets_of(&emitted),
            [224, 112, 50, 25, 0, 0],
            "two caps, the 25 x 2 pass, then the restore to the start"
        );
        assert!(
            matches!(end, Step::Failed(FailReason::NotEnoughSpread)),
            "{end:?}"
        );
        assert_eq!(sweep.geometry(), (25, 2));
    }

    #[test]
    fn a_sweep_that_measures_everywhere_never_caps() {
        let (emitted, end, sweep) =
            drive_limited(FocusSweep::new(capping_cfg(2), CAP_START), i32::MAX);
        assert!(matches!(end, Step::Done(_)), "{end:?}");
        assert_eq!(sweep.geometry(), (56, 4));
        assert_eq!(
            offsets_of(&emitted)[..9],
            [224, 168, 112, 56, 0, -56, -112, -168, -224]
        );
        let plain = drive_limited(FocusSweep::new(capping_cfg(0), CAP_START), i32::MAX).0;
        assert_eq!(
            emitted, plain,
            "caps enabled changes nothing when none fires"
        );
    }

    #[test]
    fn a_peek_never_caps() {
        let mut sweep = FocusSweep::new(capping_cfg(2), CAP_START);
        let Step::MoveTo(first) = sweep.next() else {
            panic!("first step is a move");
        };
        let _ = sweep.peek_next(first, 24.0, 0.1, 30);
        let _ = sweep.peek_next(first, 0.0, 0.1, 0);
        assert_eq!(sweep.geometry(), (56, 4));
    }

    #[test]
    fn the_capped_geometry_rule() {
        // (distance, offset_steps, min_step) -> (step, offset_steps)
        assert_eq!(capped_geometry(224, 4, 25), Some((28, 4)));
        assert_eq!(capped_geometry(112, 4, 25), Some((25, 2)));
        assert_eq!(capped_geometry(1400, 4, 25), Some((175, 4)));
        // Nothing smaller left: a sweep already at the floor stays.
        assert_eq!(capped_geometry(50, 2, 25), None);
        assert_eq!(capped_geometry(0, 4, 25), None);
        // The side count never rises past the configured one.
        assert_eq!(capped_geometry(300, 1, 25), Some((150, 1)));
    }

    // ---- a host that never measures an extension position (#1396) ----

    fn tries_cfg(max_unmeasured_tries: u32) -> FocusConfig {
        FocusConfig {
            max_unmeasured_tries,
            ..cfg()
        }
    }

    fn move_of(step: Step) -> i32 {
        match step {
            Step::MoveTo(p) => p,
            other => panic!("expected a MoveTo, got {other:?}"),
        }
    }

    /// Measure the whole initial pass (every position at or above `start`) and
    /// return the first extension position: the low side, `start - STEP`.
    fn reach_the_extension(sweep: &mut FocusSweep, start: i32) -> i32 {
        let curve = hyperbola(start);
        for _ in 0..100 {
            let pos = move_of(sweep.next());
            if pos < start {
                return pos;
            }
            let (hfr, sd, n) = curve(pos);
            sweep.add_measurement(pos, hfr, sd, n);
        }
        panic!("the initial pass never ended");
    }

    #[test]
    fn an_extension_position_that_never_measures_fails_after_k_tries() {
        let start = 12_000;
        let mut sweep = FocusSweep::new(tries_cfg(3), start);
        let p = reach_the_extension(&mut sweep, start);
        assert_eq!(p, start - STEP);

        let mut emitted = vec![p];
        let mut end = None;
        for _ in 0..100 {
            match sweep.next() {
                Step::MoveTo(pos) => emitted.push(pos),
                Step::Failed(reason) => {
                    end = Some(reason);
                    break;
                }
                other => panic!("unexpected {other:?}"),
            }
        }
        assert_eq!(
            emitted,
            [p, p, p, start],
            "three hand-outs, then the restore"
        );
        assert_eq!(end, Some(FailReason::NoMeasurement));
        assert_eq!(sweep.stuck(), Some((p, 3)));
        assert_eq!(sweep.pending_kind(), PendingKind::None);
    }

    #[test]
    fn k_minus_one_unmeasured_then_a_measurement_goes_on() {
        let start = 12_000;
        let mut sweep = FocusSweep::new(tries_cfg(3), start);
        let p = reach_the_extension(&mut sweep, start);
        assert_eq!(move_of(sweep.next()), p);
        assert_eq!(move_of(sweep.next()), p);

        let (hfr, sd, n) = hyperbola(start)(p);
        sweep.add_measurement(p, hfr, sd, n);
        match sweep.next() {
            Step::MoveTo(next) => assert_ne!(next, p, "the machine went on"),
            Step::Done(_) => {}
            Step::Failed(reason) => panic!("failed {reason:?} after a measurement"),
        }
        assert_eq!(sweep.stuck(), None);
    }

    #[test]
    fn the_count_restarts_after_a_measurement() {
        let start = 12_000;
        let curve = hyperbola(start);
        let mut sweep = FocusSweep::new(tries_cfg(3), start);
        let mut p = reach_the_extension(&mut sweep, start);
        for _ in 0..2 {
            // Two positions in a row, each handed out three times in all: two
            // unmeasured returns and a measurement. Neither reaches K.
            assert_eq!(move_of(sweep.next()), p);
            assert_eq!(move_of(sweep.next()), p);
            let (hfr, sd, n) = curve(p);
            sweep.add_measurement(p, hfr, sd, n);
            p = match sweep.next() {
                Step::MoveTo(next) => next,
                other => panic!("expected the next extension position, got {other:?}"),
            };
            assert!(p < start, "an extension position below the start: {p}");
        }
        assert_eq!(sweep.stuck(), None);
    }

    #[test]
    fn with_the_option_off_the_machine_repeats_as_today() {
        let start = 12_000;
        let mut sweep = FocusSweep::new(cfg(), start);
        let p = reach_the_extension(&mut sweep, start);
        for _ in 0..50 {
            assert_eq!(move_of(sweep.next()), p);
        }
        assert_eq!(sweep.stuck(), None);
    }

    #[test]
    fn a_peek_does_not_count() {
        let start = 12_000;
        let mut sweep = FocusSweep::new(tries_cfg(3), start);
        let p = reach_the_extension(&mut sweep, start);
        assert_eq!(move_of(sweep.next()), p, "the second hand-out");
        for _ in 0..10 {
            let _ = sweep.peek_next(p, 9.0, 0.1, 30);
            let _ = sweep.peek_next(p, 0.0, 0.1, 0);
        }
        assert_eq!(
            move_of(sweep.next()),
            p,
            "ten peeks later the third hand-out still comes, not the failure"
        );
    }

    #[test]
    fn the_initial_pass_skip_is_not_a_repeat() {
        // Three unmeasured initial positions in a row are skipped, as NINA
        // does; they are not one position handed out again.
        let start = 12_000;
        let curve = hyperbola(start);
        let mut sweep = FocusSweep::new(tries_cfg(3), start);
        let mut end = None;
        for _ in 0..100 {
            match sweep.next() {
                Step::MoveTo(pos) => {
                    if pos == start + 4 * STEP || pos == start + 3 * STEP {
                        let (hfr, sd, n) = curve(pos);
                        sweep.add_measurement(pos, hfr, sd, n);
                    }
                }
                Step::Failed(reason) => {
                    end = Some(reason);
                    break;
                }
                other => panic!("unexpected {other:?}"),
            }
        }
        assert_eq!(end, Some(FailReason::NotEnoughSpread));
        assert_eq!(sweep.stuck(), None);
    }

    // ---- a validation or baseline move that never measures (#1433) ----

    /// Measure everything the machine asks for until it hands out the
    /// validation move, and return that move.
    fn reach_the_validation(sweep: &mut FocusSweep, start: i32) -> i32 {
        let curve = hyperbola(start);
        for _ in 0..100 {
            let pos = move_of(sweep.next());
            if sweep.pending_kind() == PendingKind::Validation {
                return pos;
            }
            let (hfr, sd, n) = curve(pos);
            sweep.add_measurement(pos, hfr, sd, n);
        }
        panic!("the machine never asked for the validation");
    }

    /// Call `next()` with no measurement until the run ends; return the moves
    /// handed out, the failure and how many calls it took.
    fn drive_unmeasured(
        sweep: &mut FocusSweep,
        limit: usize,
    ) -> (Vec<i32>, Option<FailReason>, usize) {
        let mut emitted = Vec::new();
        for calls in 1..=limit {
            match sweep.next() {
                Step::MoveTo(pos) => emitted.push(pos),
                Step::Failed(reason) => return (emitted, Some(reason), calls),
                other => panic!("unexpected {other:?}"),
            }
        }
        (emitted, None, limit)
    }

    #[test]
    fn a_validation_move_that_never_measures_fails_after_k_tries() {
        let start = 12_000;
        let mut sweep = FocusSweep::new(tries_cfg(3), start);
        let v = reach_the_validation(&mut sweep, start);

        let (emitted, end, calls) = drive_unmeasured(&mut sweep, 100);
        assert_eq!(
            emitted,
            [v, v, start],
            "the first hand-out was returned above; two more, then the restore"
        );
        assert_eq!(end, Some(FailReason::NoMeasurement));
        assert_eq!(calls, 4, "three unmeasured returns and the failure");
        assert_eq!(sweep.stuck(), Some((v, 3)));
        assert_eq!(sweep.pending_kind(), PendingKind::None);
    }

    #[test]
    fn a_validation_measured_on_the_last_try_still_finishes() {
        let start = 12_000;
        let mut sweep = FocusSweep::new(tries_cfg(3), start);
        let v = reach_the_validation(&mut sweep, start);
        assert_eq!(move_of(sweep.next()), v);
        assert_eq!(move_of(sweep.next()), v);
        let (hfr, sd, n) = hyperbola(start)(v);
        sweep.add_measurement(v, hfr, sd, n);
        assert!(matches!(sweep.next(), Step::Done(_)));
        assert_eq!(sweep.stuck(), None);
    }

    #[test]
    fn a_validation_gets_all_its_tries_after_an_unmeasured_extension() {
        // One unmeasured extension return, then the extension measures and the
        // sweep reaches validation: the validation still gets all K tries (the
        // measurement restarted the count).
        let start = 12_000;
        let curve = hyperbola(start);
        let mut sweep = FocusSweep::new(tries_cfg(3), start);
        let p = reach_the_extension(&mut sweep, start);
        assert_eq!(move_of(sweep.next()), p);
        let mut pos = p;
        for _ in 0..100 {
            let (hfr, sd, n) = curve(pos);
            sweep.add_measurement(pos, hfr, sd, n);
            pos = move_of(sweep.next());
            if sweep.pending_kind() == PendingKind::Validation {
                break;
            }
        }
        assert_eq!(sweep.pending_kind(), PendingKind::Validation);
        assert_eq!(move_of(sweep.next()), pos);
        assert_eq!(
            move_of(sweep.next()),
            pos,
            "the third hand-out, not a failure"
        );
    }

    #[test]
    fn with_the_option_off_the_validation_repeats_as_today() {
        let start = 12_000;
        let mut sweep = FocusSweep::new(cfg(), start);
        let v = reach_the_validation(&mut sweep, start);
        for _ in 0..50 {
            assert_eq!(move_of(sweep.next()), v);
        }
        assert_eq!(sweep.stuck(), None);
    }

    fn baseline_cfg(max_unmeasured_tries: u32) -> FocusConfig {
        FocusConfig {
            r_squared_threshold: 0.0,
            max_unmeasured_tries,
            ..cfg()
        }
    }

    #[test]
    fn a_baseline_that_never_measures_fails_after_k_tries() {
        let start = 12_000;
        let mut sweep = FocusSweep::new(baseline_cfg(3), start);
        assert_eq!(move_of(sweep.next()), start);
        assert_eq!(sweep.pending_kind(), PendingKind::Baseline);

        let (emitted, end, calls) = drive_unmeasured(&mut sweep, 100);
        assert_eq!(
            emitted, [start; 3],
            "two more hand-outs, then the restore (also to the start)"
        );
        assert_eq!(end, Some(FailReason::NoMeasurement));
        assert_eq!(calls, 4);
        assert_eq!(sweep.stuck(), Some((start, 3)));
    }

    #[test]
    fn a_baseline_that_never_measures_repeats_with_the_option_off() {
        let start = 12_000;
        let mut sweep = FocusSweep::new(baseline_cfg(0), start);
        for _ in 0..50 {
            assert_eq!(move_of(sweep.next()), start);
        }
        assert_eq!(sweep.stuck(), None);
    }

    #[test]
    fn a_measured_baseline_goes_on_to_the_sweep() {
        let start = 12_000;
        let mut sweep = FocusSweep::new(baseline_cfg(3), start);
        assert_eq!(move_of(sweep.next()), start);
        assert_eq!(move_of(sweep.next()), start);
        sweep.add_measurement(start, 2.5, 0.1, 30);
        let first = move_of(sweep.next());
        assert_ne!(first, start, "the initial pass began");
        assert_eq!(sweep.pending_kind(), PendingKind::Point);
    }

    // ---- a pass that lost its outer points tries further positions (#1370) ----

    fn spread_cfg(spread_extensions: u32) -> FocusConfig {
        FocusConfig {
            step_size: 56,
            offset_steps: 4,
            curve_fitting: CurveFitting::Hyperbolic,
            r_squared_threshold: 0.7,
            spread_extensions,
            ..FocusConfig::default()
        }
    }

    /// The field of `capping_cfg`: a hyperbola with a 3.3 px waist at
    /// `CAP_START`.
    fn field_hfr(pos: i32) -> f64 {
        let d = (pos - CAP_START) as f64;
        (3.3f64 * 3.3 + (0.106 * d) * (0.106 * d)).sqrt()
    }

    /// Measure only the offsets +56 and 0 of that field.
    fn measure_the_inner_two(sweep: &mut FocusSweep, pos: i32) {
        if pos == CAP_START + 56 || pos == CAP_START {
            sweep.add_measurement(pos, field_hfr(pos), 0.1, 30);
        }
    }

    /// Drive the five initial emissions (+224 down to 0) and return the sweep
    /// with its next step, the first extension position (offset -56).
    fn pass_that_lost_its_outer_points(cfg: FocusConfig) -> (FocusSweep, Step) {
        let mut sweep = FocusSweep::new(cfg, CAP_START);
        for _ in 0..5 {
            let pos = move_of(sweep.next());
            measure_the_inner_two(&mut sweep, pos);
        }
        let first = sweep.next();
        (sweep, first)
    }

    #[test]
    fn repeating_next_without_a_measurement_does_not_spend_the_allowance() {
        let (mut sweep, first) = pass_that_lost_its_outer_points(spread_cfg(2));
        let p = move_of(first);
        assert_eq!(p, CAP_START - 56);
        for _ in 0..4 {
            assert_eq!(move_of(sweep.next()), p, "the same position, not a failure");
        }
        sweep.add_measurement(p, field_hfr(p), 0.1, 30);
        assert_eq!(
            move_of(sweep.next()),
            CAP_START - 112,
            "the measurement moved the machine on to the second extension"
        );
    }

    #[test]
    fn a_reattempt_forgets_the_spread_limit() {
        let cfg = FocusConfig {
            total_number_of_attempts: 2,
            ..spread_cfg(2)
        };
        let (mut sweep, first) = pass_that_lost_its_outer_points(cfg);
        assert_eq!(move_of(first), CAP_START - 56);
        assert_eq!(sweep.spread_limit, Some(4), "two points measured, plus two");

        sweep.fail_or_reattempt(FailReason::RSquaredBelowThreshold);
        assert_eq!(sweep.attempt(), 2);
        assert!(sweep.spread_limit.is_none());
        assert!(sweep.points().is_empty());
    }
}
