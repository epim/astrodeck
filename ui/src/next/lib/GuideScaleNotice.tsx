// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// GuideScaleNotice.tsx - the #/next notice that no guide scale is set (#1284).
// The sentence and the rule for showing it are in `lib/guideScaleNotice.ts`,
// shared with the classic UI; this binds them to the store and to the
// `.nx-guidescale-note` class in next.css.
import type { JSX } from "react";
import { useConfig, useGuideRms } from "../../store";
import {
  guideScaleNotice, type GuideScaleNoticeKind,
} from "../../lib/guideScaleNotice";

export function GuideScaleNotice({ kind, ceiling }: {
  kind: GuideScaleNoticeKind;
  /** The reject ceiling in arcsec; "reject" only. */
  ceiling?: number;
}): JSX.Element | null {
  const config = useConfig();
  const live = useGuideRms();
  const text = guideScaleNotice(kind, config?.guide_scale, live?.is_arcsec, ceiling);
  if (!text) return null;
  return (
    <p className="nx-guidescale-note" data-testid="guide-scale-notice" data-kind={kind}>
      {text}
    </p>
  );
}
