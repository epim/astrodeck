// Copyright (c) 2026 James Penick
// SPDX-License-Identifier: Apache-2.0
// FlowNodeEditor.tsx - the selected stage: what it is, what it does, its
// parameters, and DELETE STAGE (parity row A11's node half).
//
// Shared by the 284 px inspector column and the `flowNode` sheet, because they
// are the same object at two widths - `variant` carries the touch floor, not a
// second implementation.
//
// THE CALIBRATION MATRIX IS A SLOT, NOT AN IMPORT. The legacy inspector renders
// `<CalibrationMatrix>` inside a `calib` node's block. That component is rebuilt
// by T-R7-3 in a sibling directory this task may not import (wave R7 section 5:
// the batch-1 flows tasks import nothing from each other; T-R7-20 composes). So
// the slot is a prop: the cutover passes the rebuilt matrix in and the control
// arrives with it. Named in this task's report as the one row it cannot close
// alone.
//
// THE FRAME SLOT SITS BESIDE IT, FOR A TARGET (#189 S4 item 5; spec 2.1). A
// TARGET's framing - where on the sky, how many panels, at what angle - is
// edited in the Target modal, and this is its door: FRAME ON SKY opens the
// `flowFrame` sheet on this stage, with the flow as `?open=`. Unlike
// `calibSlot` it is not a prop: the door names nothing heavier than the
// router (the modal itself arrives lazily, `framing/FlowFrameSheet.tsx`), and
// a prop both callers had to remember - the docked column and the `flowNode`
// sheet - is how one breakpoint loses the door. The plain field rows stay
// below it for keyboard editing, as the classic inspector keeps them.

import { Fragment } from "react";
import type { CSSProperties, JSX, ReactNode } from "react";

import { useStore } from "../../../../../store";
import { NODE_DEFS, fieldValue } from "../../../../../components/flows/nodeDefs";
import { redoReason, undoReason } from "../../../../../components/flows/flowsTypes";
import { NxIcon } from "../../../../icons";
import { ActionButton, Label, ListRow, LockNote, Mono } from "../../../../ui";
import { GuideScaleNotice } from "../../../../lib/GuideScaleNotice";
import { openFlowFrame } from "../framing/FlowFrameSheet";
import { FlowFieldRow, type FlowFieldVariant } from "./FlowFieldRow";
import { PoolSetAsideNext } from "./PoolSetAsideNext";
import { RIG_VALUE_PREFIX, rigValueFor } from "./issues";

/** The TARGET's door to the Target modal, and what it opens onto. The modal
 *  is where the grid, the angle and the panels are laid out against the sky;
 *  the field rows below the door edit the same params one at a time. */
export const FRAME_ON_SKY = "FRAME ON SKY";
export const FRAME_ON_SKY_SUB = "grid, angle and panels against the sky";

export interface FlowNodeEditorProps {
  id: string;
  variant?: FlowFieldVariant;
  /** Rendered above the field rows for a `calib` node - see the file header. */
  calibSlot?: ReactNode;
  lockedReason?: string | null;
  onExplain?: (reason: string) => void;
}

export function FlowNodeEditor({
  id, variant = "column", calibSlot, lockedReason = null, onExplain,
}: FlowNodeEditorProps): JSX.Element | null {
  // The one subscription to the node record on this surface; every field row
  // gets its value passed down rather than opening its own.
  const node = useStore((s) => s.flows.graph.nodes.find((n) => n.id === id));
  const select = useStore((s) => s.flowsSelect);
  const deleteSel = useStore((s) => s.flowsDeleteSel);
  // The stage's own type is not in scope until `node` resolves, and a hook
  // cannot be called conditionally - so the selector takes the type off the
  // store too and returns a string or null, which is exact under Object.is.
  const rigValue = useStore((s) => {
    const n = s.flows.graph.nodes.find((x) => x.id === id);
    return n ? rigValueFor(n.type, s.status) : null;
  });

  if (!node) return null;
  const def = NODE_DEFS[node.type];
  if (!def) return null;
  const ink = { "--nx-node-ink": `var(${def.colorVar})` } as CSSProperties;

  const onDelete = () => {
    // `flowsDeleteSel` deletes `sel`, and in the sheet the node on screen is
    // `editNode` - which is NOT necessarily the selection. Pointing the
    // selection at the node being shown first is what stops DELETE STAGE from
    // deleting a different stage than the one whose name is at the top of the
    // sheet. (The slice then clears `editNode` itself, which closes the sheet.)
    select({ kind: "node", id });
    deleteSel();
  };

  return (
    <>
      <div className="nx-flowins-head" style={ink}>
        <span className="nx-flowins-dot" aria-hidden="true" />
        <span className="nx-flowins-name">
          <Label size={11}>{def.label}</Label>
        </span>
        {/* DOME CONTROL and FLAT PANEL read RIG here while the palette files
            them under EQUIPMENT. Both sides agree; it is not a bug. */}
        <span className="nx-flowins-cat">{def.cat}</span>
      </div>

      {variant === "sheet" && <SheetHistoryRow onExplain={onExplain} />}

      <p className="nx-flowins-desc">{def.desc}</p>

      {/* The reason is stated on the surface that refuses, not only on the one
          the operator came from: the sheet can be opened on a phone without ever
          passing the column's FLOW overview. */}
      <LockNote reason={lockedReason} data-testid="flow-node-readonly-note" />

      {node.type === "calib" && calibSlot}

      {node.type === "target" && <FrameSlot id={node.id} />}

      {/* A POOL's set-aside candidates and their retry, from a dormant
          session or a running one (#1336); nothing when none is set aside. */}
      {node.type === "pool" && <PoolSetAsideNext nodeId={node.id} variant={variant} />}

      {def.fields.map((f) => (
        <Fragment key={`${node.id}:${f.key}`}>
        <FlowFieldRow
          // The Fragment above is KEYED BY NODE, not just by field. Two nodes
          // of the same type have the same field list, so a bare `f.key`
          // reconciles the rows in place when the selection moves between
          // them - and a row's in-progress text buffer would survive the switch
          // and show the previous node's half typed value over this one's
          // stored param.
          nodeId={node.id}
          nodeType={node.type}
          field={f}
          // `fieldValue`, not the raw param: TARGET's `angle` has no missing-
          // key default (the server derives it from `rotation`), so a stored
          // block with a real PA and no `angle` key would show no choice here
          // while the run commands "Rotate to PA". Display only; nothing is
          // written until the operator picks (mosaic S3, spec 3.1).
          value={fieldValue(f, node.params)}
          variant={variant}
          lockedReason={lockedReason}
          onExplain={onExplain}
        />
        {/* Where a guide RMS ceiling is set: the rule's threshold (#1284). */}
        {node.type === "condition" && f.key === "threshold"
          && node.params.when === "Guide RMS above" && (
          <GuideScaleNotice kind="rule" />
        )}
        </Fragment>
      ))}

      <div className="nx-flowins-delete">
        <ActionButton
          kind="danger"
          size={variant === "sheet" ? "lg" : "md"}
          full
          // Two-tap, unlike the legacy single-tap button: deleting a stage takes
          // every wire into and out of it with it, the docked column has no
          // undo row of its own, and the same `arm` idiom already guards RUN. The first press
          // says what the second one will do.
          arm={{ label: "CONFIRM DELETE" }}
          onPress={onDelete}
          lockedReason={lockedReason}
          onExplain={onExplain}
          data-testid="flow-node-delete"
        >
          DELETE STAGE
        </ActionButton>
      </div>

      {/* The card footer the canvas draws, restated where the parameters are
          edited: it is the one line that says what these numbers add up to. */}
      <Mono size={10} tone="dim">{def.sum(node.params)}</Mono>

      {/* And, for the two stages whose stored params name a PROVIDER the rig
          overrides (GUIDE ships "PHD2", SLEW ships "ASTAP"), what the rig will
          really use. Read from the server's own per-capability resolution, so a
          rig that guides natively stops reading PHD2 off its own canvas. Absent
          when the rig has not said - the line is never invented. */}
      {rigValue && (
        <p className="nx-flowins-rig" data-testid="flow-node-rig">
          {RIG_VALUE_PREFIX}{rigValue}
        </p>
      )}
    </>
  );
}

/** UNDO and REDO side by side, each half the row, not shrunk by a long field
 *  list (the sheet body is a scrolling flex column; see the stage sheet's
 *  NO_SHRINK note). */
const HISTORY_ROW_STYLE = { display: "flex", gap: 8, flexShrink: 0 } as const;

/** UNDO and REDO at the top of the phone's stage sheet (#1153).
 *
 *  A field row writes through `flowsSetParam`, which commits to the flow's one
 *  history, so an edit made here is already an undo step, and a burst on one
 *  field is one step exactly as it is on the desktop (the slice's `commit`
 *  joins writes of one kind to one field). What was missing was a way to take
 *  it back without leaving the sheet, so these two press the same
 *  `flowsUndo` and `flowsRedo` the stage list's pair and the toolbar press.
 *  At the top, not under the fields: the sheet scrolls, and a slip in the last
 *  field should not need a scroll to reach the control that fixes it. */
function SheetHistoryRow({ onExplain }: {
  onExplain?: (reason: string) => void;
}): JSX.Element {
  const undoWhy = useStore((s) => undoReason(s.flows));
  const redoWhy = useStore((s) => redoReason(s.flows));
  const undo = useStore((s) => s.flowsUndo);
  const redo = useStore((s) => s.flowsRedo);
  return (
    <div style={HISTORY_ROW_STYLE}>
      <ActionButton
        kind="ghost"
        size="lg"
        full
        data-testid="flow-node-undo"
        lockedReason={undoWhy}
        onExplain={onExplain}
        onPress={undo}
        ariaLabel="Undo the last edit"
      >
        UNDO
      </ActionButton>
      <ActionButton
        kind="ghost"
        size="lg"
        full
        data-testid="flow-node-redo"
        lockedReason={redoWhy}
        onExplain={onExplain}
        onPress={redo}
        ariaLabel="Redo the edit you undid"
      >
        REDO
      </ActionButton>
    </div>
  );
}

/** FRAME ON SKY: the `flowFrame` sheet on this stage.
 *
 *  `?open=` is the flow the store holds, which is the flow this stage belongs
 *  to, rather than whatever the route happens to carry: the pencil on a canvas
 *  card opens `flowNode` with `{ node }` alone, so on that path the route has
 *  already lost it. On a phone this door is inside `flowNode` at depth 2, and
 *  the router puts `flowFrame` in its place (`openFlowFrame`).
 *
 *  Never locked: a read-only Example opens the modal in view mode and the
 *  modal says why (spec 2.1), which is more than a locked row could say. */
function FrameSlot({ id }: { id: string }): JSX.Element {
  const open = useStore((s) => s.flows.record?.id ?? null);
  return (
    <ListRow
      icon={<NxIcon name="sky" size={16} />}
      title={FRAME_ON_SKY}
      sub={FRAME_ON_SKY_SUB}
      chevron
      onPress={() => openFlowFrame(id, open)}
      data-testid="flow-node-frame"
    />
  );
}

export default FlowNodeEditor;
