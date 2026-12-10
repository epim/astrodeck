// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// refusalSentence.ts - the sentence a server refusal carries (#1460).

/** The sentence a refusal carries, in either body shape the server uses
 *  (`{detail: "..."}` or `{detail: {detail: "...", code}}`), or null. */
export async function refusalSentence(
  res: { json?: () => Promise<unknown> },
): Promise<string | null> {
  try {
    const body = (await res.json?.()) as { detail?: unknown } | null;
    const d = body?.detail;
    if (typeof d === "string") return d;
    const inner = (d as { detail?: unknown } | null | undefined)?.detail;
    return typeof inner === "string" ? inner : null;
  } catch {
    return null;
  }
}
