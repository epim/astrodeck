// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// WP 16.3 (#1201 item 3): the replay adapter exports what the scan report already says about a ring closure, by name
// and with no arithmetic of its own, so the simulator's scorer can record it (tools/photosphere_sim/sim/score.py).
//
//   focal.closure_pct   the report's focal.closurePct, in PERCENT: (fClosed / fLock - 1) * 100 (scanner.ts, the report's
//                       focal block). Null unless the ring closed by image: `Tracker.closureFocal` is set once, when a
//                       closure solve settles (tracker.ts adoptSolve), so a ring closed by gyro, one still open, and one
//                       whose solve was dropped all report null.
//   loop.match_zncc     the report's loop.matchZncc: the settled match's zncc when the ring closed by image, otherwise
//                       the best refused read that reached the zncc test, null when none did.
//   loop.why            the report's loop.why: null once a ring closed by image, else the reason it did not.
//
// The adapter reads the report and nothing else, so the report is the input here: a real report from an unstarted
// scanner with its focal and loop blocks replaced by the values a closed ring and a fallen-back ring would carry.
// The three values of each case are distinct, so two exports swapped under each other's names cannot pass.
//
// Mutants this file must catch (each applied from a byte backup of `panoAdapter.ts`):
//   * `matchZncc` exported under `closure_pct`'s name, and the reverse (the two numbers swapped): the first case fails
//     on 'the report value, to the bit', the second on the swapped numbers;
//   * `why` read from a different field of the loop (`method`): the first two cases fail on `why`;
//   * the `?? null` of the three exports replaced by a type assertion (so tsc is quiet): 'a report without the fields'
//     finds `undefined`, which JSON drops, so the scorer could not tell absent from unknown. Without the assertion tsc
//     itself refuses the missing `?? null`.
import assert from 'node:assert/strict';
import { PanoramaScanner } from '../pano/scanner';
import type { ScanReport } from '../pano/types';
import { panoFactory } from '../__sim__/panoAdapter';

let passed = 0, failed = 0;
async function test(name: string, fn: () => void | Promise<void>): Promise<void> {
  try {
    await fn();
    passed++;
    console.log(`PASS ${name}`);
  } catch (e) {
    failed++;
    console.log(`FAIL ${name}\n     ${(e as Error).message.split('\n')[0]}`);
  }
}

type Diag = NonNullable<ReturnType<ReturnType<typeof panoFactory.create>['diagnostics']>>;

/** The adapter reading `edit` applied to a real report of an unstarted scanner, finished as far as the adapter cares. */
function diagnosticsOf(edit: (report: ScanReport) => ScanReport): Diag {
  const real = new PanoramaScanner({ focalPriorScale: 1, sensorOnly: false });
  const adapter = panoFactory.create({ focalPriorScale: 1, sensorOnly: false, declinationDeg: null }) as unknown as Record<string, unknown>;
  adapter.scanner = {
    report: () => edit(real.report()),
    inspect: () => real.inspect(),
  };
  adapter.result = {};   // the scan counts as finished, so the adapter does not try to finish the stub
  const d = (adapter as unknown as { diagnostics(): Diag | null }).diagnostics();
  assert.ok(d !== null);
  return d;
}

await test('a ring closed by image exports the closure percent, the match score and a null reason, each under its own name', () => {
  const d = diagnosticsOf(r => ({
    ...r,
    focal: { ...r.focal, closurePct: 3.141592653589793 },
    loop: { ...r.loop, closed: true, method: 'image', why: null, matchZncc: 0.9731 },
  }));
  assert.equal(d.focal.closure_pct, 3.141592653589793, 'the report value, to the bit: the adapter does no arithmetic');
  assert.equal(d.loop.match_zncc, 0.9731);
  assert.equal(d.loop.why, null);
});

await test('a ring that fell back exports a null closure percent, the best refused read and the reason', () => {
  const d = diagnosticsOf(r => ({
    ...r,
    focal: { ...r.focal, closurePct: null },
    loop: { ...r.loop, closed: true, method: 'gyro', why: 'low-zncc', matchZncc: 0.835 },
  }));
  assert.equal(d.focal.closure_pct, null);
  assert.equal(d.loop.match_zncc, 0.835);
  assert.equal(d.loop.why, 'low-zncc');
});

await test('a report without the fields exports null, never undefined', () => {
  const d = diagnosticsOf(r => {
    const loop = { ...r.loop } as Record<string, unknown>;
    delete loop.why;
    delete loop.matchZncc;
    const focal = { ...r.focal } as Record<string, unknown>;
    delete focal.closurePct;
    return { ...r, focal, loop } as unknown as ScanReport;
  });
  assert.equal(d.focal.closure_pct, null);
  assert.equal(d.loop.match_zncc, null);
  assert.equal(d.loop.why, null);
  const text = JSON.stringify(d);
  assert.ok(text.includes('"closure_pct":null') && text.includes('"match_zncc":null') && text.includes('"why":null'),
    'the keys are written, so the scorer can tell an unknown from a diagnostics that predates them');
});

await test('an unstarted scanner, unedited, carries the three keys as null', () => {
  const d = diagnosticsOf(r => r);
  assert.deepEqual([d.focal.closure_pct, d.loop.match_zncc, d.loop.why], [null, null, null]);
});

console.log(`w16_3ClosureExports.test: ${passed}/${passed + failed} passed`);
export const result = { passed, failed, total: passed + failed };
