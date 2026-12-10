// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// lib/engineBehind.ts - the one line the update panels show when the native
// engine installed beside the server does not match the release (#1470).
//
// `engine` rides /api/version and /api/update/status (server:
// `native_engine.engine_report`). `match` is true / false, or null when no engine
// is installed at all (optional, so nothing to say). The self-updater replaces
// the Python tree only; the engine is a separate wheel whose file is locked
// while the server runs, so the way out is to reinstall it with the server
// stopped, and the line says exactly that.

import type { EngineReport } from "../types";

export const ENGINE_BEHIND_NOTE =
  "The native engine is behind this release and must be reinstalled with the "
  + "server stopped. The updater replaces the Python files only, so the "
  + "engine keeps its old build until you do.";

/** The sentence for the update panel, or null when there is nothing to say: no
 *  report, no engine installed, or an engine that matches. An engine NEWER than
 *  the release (`status` "ahead") gets the server's own sentence, because
 *  "behind" would be false of it. */
export function engineLine(engine: EngineReport | null | undefined): string | null {
  if (!engine || engine.match !== false) return null;
  if (engine.status === "ahead") return engine.message || null;
  return ENGINE_BEHIND_NOTE;
}
