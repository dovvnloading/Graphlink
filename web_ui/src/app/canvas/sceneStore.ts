import type { WorkflowCanvasState, WorkflowContents, WorkflowHistoryPage, WorkflowRunDetail, WorkflowScope } from "./workflowRunTypes";
/**
 * Scene-topic client store (Qt-removal plan R1).
 *
 * Binds the WS transport's "scene" topic to a validated, subscribable local
 * snapshot, and exposes the intent surface backend/canvas.py registers.
 * Deliberately framework-free (plain listeners, no React import) so the
 * store logic is unit-testable without rendering; React consumes it through
 * useSyncExternalStore in SceneCanvas.
 *
 * ADR-003 stage 3.1: every mutating intent call site below goes through
 * transport.fireIntent() (id-tracked, surfaces a genuine server-side
 * rejection via the notification banner), not the old fire-and-forget
 * transport.intent() - see transport.ts's own module doc for the mechanism.
 * fetchGitlinkRepositories/fetchGitlinkContext are the two pre-existing
 * exceptions, using transport.request() directly since their callers need
 * the actual return value, not just a fire-and-track.
 */

import { validateSceneState } from "../../lib/bridge-core/generated/scene-state";
import { validateAppSettingsState } from "../../lib/bridge-core/generated/app-settings-state";
import { bindTopic, type LiveTopicName } from "../../lib/api-contract/bindTopic";
import {
  hydrateSceneNodeRow,
  type SceneEdgeRow,
  type SceneNodeRow,
  type SceneState,
  type InvestigationItemRow,
  type InvestigationLinkRow,
} from "../../lib/bridge-core/generated/scene-state";
import type { GridControlState } from "../../lib/bridge-core/generated/grid-control-state";
import type { DragSpeedState } from "../../lib/bridge-core/generated/drag-speed-state";
import type { FontControlState } from "../../lib/bridge-core/generated/font-control-state";
import type { ScenePatch, StateListener, StreamListener, WsTransport } from "../../lib/ws/transport";
import type { BridgeRejection } from "../../lib/bridge-core/islandState";
import { WsTimeoutError, WsUnavailableError } from "../../lib/ws/transport";
import { isScienceAttempt, type EditorDraft, type Sources, type ScienceResult } from "./scientificWorkbench";
import type { HarnessHook } from "./HarnessNodeView";
import { announce } from "../announcer";
import { describeNodeRunTransition } from "./nodeRunAnnouncements";
import {
  parseMcpApprovals, parseMcpAttempts, parseMcpCatalog, parseMcpParents, parseMcpPreview, parseMcpToolStatus,
  type McpApproval, type McpAttempt, type McpCatalog, type McpConfigureArgs, type McpParent, type McpPreview, type McpToolStatus,
} from "./mcpConnect";
import {
  parseHarnessWorkspaceDocument,
  parseHarnessWorkspaceListing,
  type HarnessWorkspaceDocument,
  type HarnessWorkspaceListing,
} from "./harnessWorkspaceFiles";

// ADR-003 stage 3.1 review-fix: matches composerStore's own
// NATIVE_DIALOG_TIMEOUT_MS - pickGitlinkLocalRoot opens a native OS folder
// dialog server-side and waits on the user, not the network.
const NATIVE_DIALOG_TIMEOUT_MS = 5 * 60_000;

export const initialSceneState: SceneState = {
  schemaVersion: 1,
  minCompatibleSchemaVersion: 1,
  revision: 0,
  nodes: [],
  edges: [],
  pins: [],
  snapToGrid: false,
  fadeConnectionsEnabled: false,
  orthogonalRouting: false,
  smartGuides: false,
  hasSavedChat: false,
  dragFactor: 1,
  fontFamily: "Segoe UI",
  fontSizePt: 9,
  // "" = follow the theme (see useCanvasFontVars.ts); matches the backend
  // default in backend/domain/graph.py.
  fontColor: "",
  // ADR-010 stage 10.2: nothing is undoable before the first real scene
  // frame arrives - a fresh client has no history of its own, and the
  // backend's is what counts.
  canUndo: false,
  canRedo: false,
  undoLabel: "",
  redoLabel: "",
};

export const initialDragSpeedState: DragSpeedState = {
  schemaVersion: 1,
  minCompatibleSchemaVersion: 1,
  revision: 0,
  percentPresets: [25, 50, 75, 100],
  percentMin: 5,
  percentMax: 100,
};

export const initialFontControlState: FontControlState = {
  schemaVersion: 1,
  minCompatibleSchemaVersion: 1,
  revision: 0,
  fontFamilies: ["Segoe UI"],
  colorPresets: [],
  sizeMin: 8,
  sizeMax: 16,
};

export const initialGridState: GridControlState = {
  schemaVersion: 1,
  minCompatibleSchemaVersion: 1,
  revision: 0,
  gridSize: 10,
  gridOpacityPercent: 30,
  gridStyle: "Dots",
  gridColor: "#555555",
  sizePresets: [10, 20, 50, 100],
  stylePresets: ["Dots", "Lines", "Cross"],
  colorPresets: [],
};

type Listener = () => void;

/** ADR-003 stage 3.4 review-fix: op-BODY shape guards.
 *
 * Validating the resulting scene (see applyScenePatch) catches an op that
 * corrupts a VALUE, but not one that silently does nothing: `new Set(null)`
 * is an empty set, so `{"op":"removeNodes","ids":null}` removes nothing and
 * leaves a perfectly valid scene behind - while still advancing the
 * revision, which is what makes the divergence permanently undetectable.
 * The two checks are complementary and both are needed. */
function isPlainObject(value: unknown): value is Record<string, unknown> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

/** A node/edge row body: an object carrying at least a string `id`, which is
 * the field every op is keyed on. Field-level types are deliberately NOT
 * checked here - they are the job of the scene validator that runs over the
 * result (see applyScenePatch), and duplicating them would mean
 * hand-maintaining a second copy of the generated schema.
 *
 * A real type predicate rather than a bare boolean, specifically so callers
 * narrow instead of casting: `op.node as unknown as SceneNodeRow` is the
 * exact wire-type-widening cast stage 3.3's own CI ratchet
 * (wireTypeCastGuard.test.ts) exists to forbid, and it correctly caught
 * this file when the checks were first written that way. */
function isWireRow<T extends { id: string }>(value: unknown): value is T {
  return isPlainObject(value) && typeof value.id === "string";
}

function isIdList(value: unknown): boolean {
  return Array.isArray(value) && value.every((id) => typeof id === "string");
}


/** A backend-computed preview; positions are display-only, never trusted writes. */
export type ChatRerunScope = "this_path" | "all_branches_below";

export interface ChatRerunPreview {
  previewToken: string;
  replies: Array<{
    nodeId: string;
    title: string;
    provider: string;
    model: string;
    estimatedInputTokens: number;
    estimatedInputCostUsd: number | null;
  }>;
  /** All excluded nodes are server-selected, never guessed from canvas layout. */
  skipped: Array<{
    nodeId: string;
    title: string;
    kind: string;
    category: "manual" | "bound";
    reason: string;
  }>;
  count: number;
  requiresConfirmation: boolean;
}

export interface ChatRerunStatus {
  jobId: string;
  status: "running" | "completed" | "cancelled" | "failed";
  completed: number;
  total: number;
  currentNodeId: string | null;
  error: string;
  cancelRequested: boolean;
}

export interface OrganizationPreview {
  fingerprint: string;
  planId: string;
  scope: "all" | "selection" | "branch" | "group";
  layoutStyle?: "tree" | "dag";
  effectiveLayoutStyle?: "tree" | "dag";
  layoutNote?: string;
  selectedCount: number;
  movedCount: number;
  areaBefore: number;
  areaAfter: number;
  crossingsBefore?: number | null;
  crossingsAfter?: number | null;
  meanEdgeLengthBefore?: number | null;
  meanEdgeLengthAfter?: number | null;
  measuredEdges?: number;
  nodes: Array<{
    id: string;
    kind: string;
    title: string;
    x: number;
    y: number;
    width: number;
    height: number;
    previousX: number;
    previousY: number;
    previousWidth: number;
    previousHeight: number;
    changed: boolean;
  }>;
  edges: Array<{ id: string; source: string; target: string }>;
}

export type EdgeRole = "legacy" | "primary" | "secondary" | "reference" | "association";

/** Resolved by the backend from this branch and its workspace collection. */
/** Lazily retrieved pair; historical bodies never ride scene snapshots. */
export interface ChatVersionSnapshot {
  index: number;
  content: string;
  provider: string | null;
  model: string | null;
  createdAt: string;
}

export interface ChatVersionComparison {
  left: ChatVersionSnapshot;
  right: ChatVersionSnapshot;
  versionCount: number;
}

function parseChatVersionSnapshot(value: unknown, index: number): ChatVersionSnapshot {
  if (!value || typeof value !== "object") throw new Error("Invalid chat version response.");
  const row = value as Record<string, unknown>;
  if (row.index !== index || typeof row.content !== "string" ||
    (row.provider !== null && typeof row.provider !== "string") ||
    (row.model !== null && typeof row.model !== "string") ||
    typeof row.createdAt !== "string") {
    throw new Error("Invalid chat version response.");
  }
  return {
    index, content: row.content, provider: row.provider,
    model: row.model, createdAt: row.createdAt,
  };
}

export interface ChatKnowledgePreference {
  nodeId: string | null;
  hasDocuments: boolean;
  enabled: boolean;
  override: boolean | null;
}

export interface GraphRunExternalAttempt {
  requestId: string;
  kind: "model" | "tool";
  provider: string;
  model: string;
  tool: string;
  inputRef: string;
  inputHash: string;
  phase: "dispatched" | "completed" | "reconciliation-required";
}

export interface GraphRunStep {
  childRun?: import("./workflowLibrary").WorkflowChildRun;
  nodeId: string;
  sourceId: string;
  sourceIds?: string[];
  label: string;
  kind: string;
  operation: string;
  status: string;
  detail: string;
  inputHash?: string;
  outputHash?: string;
  elapsedMs?: number;
  errorType?: "timeout" | "cancelled" | "invalid_input" | "worker_error" | "validation" | "conflict";
  scientificResult?: ScienceResult;
  externalAttempt?: GraphRunExternalAttempt;
  provider?: string;
  modelId?: string;
  serverId?: string;
  toolName?: string;
}

export interface GraphRunPreview {
  previewToken: string;
  steps: GraphRunStep[];
}

export interface GraphModelBinding {
  sourceId: string;
  targetId: string;
  provider: "Ollama";
  modelId: string;
  nodeKind?: "model" | "note";
  version: number;
  inputType: "text";
  outputType: "text";
  status: "unrun" | "current" | "stale" | "edited" | "invalid";
}

export type TableOutputKind = "table" | "chart" | "artifact";

export interface GraphRun {
  runId: string;
  startedAt: string;
  status: string;
  steps: GraphRunStep[];
}

export interface LatestGraphRun extends GraphRun {
  history?: GraphRun[];
}

export interface OrganizationOptions {
  scope: OrganizationPreview["scope"];
  rootId: string | null;
  nodeIds: string[] | null;
  fixedNodeIds: string[] | null;
  preserveFrameSizes: boolean;
  layoutStyle?: "tree" | "dag";
}

type SubmissionPhase = "submitting" | "running" | "checking" | "finished";
type ScienceSubmission = { id: string; operationId: string; draft: EditorDraft; phase: SubmissionPhase };

export class ScienceEditorSession {
  selected?: string;
  private submitted?: ScienceSubmission;
  private readonly submissionListeners = new Set<() => void>();
  submission = () => this.submitted;
  onSubmission = (listener: () => void) => {
    this.submissionListeners.add(listener);
    return () => { this.submissionListeners.delete(listener); };
  };
  beginSubmission(id: string, operationId: string, draft: EditorDraft) {
    this.submitted = { id, operationId, draft, phase: "submitting" };
    for (const listener of this.submissionListeners) listener();
  }
  setSubmissionPhase(id: string, phase: SubmissionPhase) {
    if (!this.submitted || this.submitted.id !== id || this.submitted.phase === phase) return;
    this.submitted = { ...this.submitted, phase };
    for (const listener of this.submissionListeners) listener();
  }
  readonly drafts = new Map<string, EditorDraft>();
  readonly replacedExamples = new Map<string, { before: EditorDraft; example: EditorDraft }>();
  constructor(readonly nodeKey?: string) {}
  selectOperation(id: string) { this.selected = id; }
}

export class SceneStore {
  private scene: SceneState = initialSceneState;
  // React Flow unmounts cards outside the viewport. Keep unsubmitted science inputs
  // in this session across virtualization, zoom changes and operation switches.
  private readonly scientificEditors = new Map<string, ScienceEditorSession>();
  // An unknown harness/send outcome must keep the same idempotency key,
  // even when React Flow unmounts/remounts the Agent card.
  private readonly uncertainHarnessSends = new Map<string, { text: string; operationId: string }>();

  scientificEditor(nodeId: string, nodeKey?: string): ScienceEditorSession {
    let session = this.scientificEditors.get(nodeId);
    if (!session || session.nodeKey !== nodeKey) {
      session = new ScienceEditorSession(nodeKey);
      this.scientificEditors.set(nodeId, session);
    }
    return session;
  }

  private pruneScientificEditors() {
    if (!this.scientificEditors.size) return;
    const active = new Set(this.scene.nodes.filter((n) => n.pluginState.science).map((n) => n.id));
    for (const id of this.scientificEditors.keys()) {
      if (!active.has(id)) this.scientificEditors.delete(id);
    }
  }
  private grid: GridControlState = initialGridState;
  private dragConfig: DragSpeedState = initialDragSpeedState;
  private fontConfig: FontControlState = initialFontControlState;
  private readonly listeners = new Set<Listener>();
  private readonly unsubscribers: Array<() => void> = [];
  // A change to the persisted trust list invalidates displayed workspace
  // listings (and in-flight previews), but unrelated Settings publishes
  // must not tear down each Agent's Files browser.
  private trustedWorkspaceDirs: readonly string[] | null = null;
  private readonly workspaceTrustListeners = new Set<Listener>();
  // Shared across all Agent cards: only the most recently requested
  // workspace preview may open the global Document View panel.
  private workspacePreviewGeneration = 0;
  // R5.1: the currently-selected canvas node id, mirrored from React Flow's
  // own onSelectionChange (see SceneCanvas.tsx) - local UI state only, never
  // sent over the wire on its own. Exists so PluginPicker can attach "which
  // node was selected when a plugin was launched" to executePlugin without
  // either component reaching into the other's internals.
  private selectedNodeId: string | null = null;
  // Transient handoff to Graph Runner's existing preview/approval dialog.
  // This is UI-only selection; it never dispatches a graph execution.
  private graphRunnerRequestedIds: readonly string[] | null = null;
  private graphRunnerScope: WorkflowScope | undefined;
  private graphRunnerSourceRunId: string | undefined;
  // ADR-002 Workstream 1 ("Branch from here"): which chat node the NEXT
  // sendMessage should reply to instead of the current branch tip - local
  // UI state only, same posture as selectedNodeId above. Set by a chat
  // node's own context-menu action (ChatNodeView.tsx, wired in
  // toFlowNodes below), read by Composer.tsx to show a "Replying to"
  // indicator, and consumed-then-cleared by sendMessage itself so it never
  // silently applies to a later, unrelated send.
  private replyTargetNodeId: string | null = null;
  // ADR-002 Workstream 1 ("Synthesize Branches"): which 2+ chat nodes the
  // NEXT sendMessage should synthesize instead of sending an ordinary
  // reply - the list-valued sibling of replyTargetNodeId above, same local-
  // UI-state-only posture. Set by App.tsx's Synthesize Branches shortcut
  // (which already gathers React Flow's own multi-selection, the same
  // mechanism compareBranches below uses), read by Composer.tsx to show a
  // "Synthesizing N branches" indicator, and consumed-then-cleared by
  // sendMessage itself so it never silently applies to a later, unrelated
  // send. Mutually exclusive with replyTargetNodeId - setting one clears
  // the other (see both setters below) since a send cannot simultaneously
  // be "a reply to X" and "a synthesis of X, Y" - showing both indicators
  // at once would be confusing and only one intent can actually fire.
  private synthesizeTargetNodeIds: string[] | null = null;
  // ADR-002 Workstream 1 ("Branch status and lifecycle"): "reduce a complex
  // graph to its accepted paths" - a view-only review lens, NOT persisted
  // scene state (same "local UI state only" posture as branchFocusOriginId,
  // which lives as plain useState inside SceneCanvas.tsx for the sibling
  // "Hide Other Branches" feature). Lives HERE rather than as component
  // state because its trigger (a checkbox in ViewPopover.tsx) and its
  // consumer (SceneCanvas.tsx's toFlowNodes) are two separate components -
  // the same reason selectedNodeId/replyTargetNodeId already live on this
  // store rather than in whichever single component happens to set them.
  private focusAcceptedPaths = false;
  // ADR-012 stage 12.5 ("node filter-by-kind/status"): the same "local,
  // unpersisted, view-only lens" posture as focusAcceptedPaths just above -
  // its trigger (ViewPopover.tsx's own FILTER section) and consumer
  // (SceneCanvas.tsx's toFlowNodes) are two separate components, hence
  // living here rather than as either one's own component state. An EMPTY
  // set means "no filter active, show every kind/status" (mirrors
  // focusAcceptedPaths=false's own "off" semantics) - a non-empty set means
  // "only nodes matching one of these are shown at full opacity, everything
  // else is dimmed the same way Focus Accepted Paths already dims a
  // rejected branch." Two independent sets, not one combined predicate: a
  // user filtering to kind="code" AND status="accepted" wants the
  // intersection, which computeFilteredOutNodeIds (SceneCanvas.tsx)
  // implements by dimming a node excluded by EITHER axis.
  private filterKinds: ReadonlySet<string> = new Set();
  private filterStatuses: ReadonlySet<string> = new Set();
  // ADR-011 stage 11.2: true for exactly the duration of one
  // exportCanvasAsPng capture (exportCanvasPng.ts) - local UI state only,
  // same posture as focusAcceptedPaths above (its trigger, the app bar's
  // Export PNG button/command-palette entry, and its consumer,
  // SceneCanvas.tsx's <ReactFlow onlyRenderVisibleElements>, are two
  // separate components). Suspends virtualization for the capture's
  // duration - see that field's own comment in SceneCanvas.tsx for why a
  // full-canvas export needs every node mounted regardless of the live
  // on-screen container's actual size.
  private exportInProgress = false;
  // ADR-003 stage 3.4 review-fix: true while a scene resync request is
  // outstanding, so a burst of refused patches asks once rather than once
  // per patch - see requestSceneResync for the measured failure this
  // prevents.
  private sceneResyncPending = false;
  // ADR-003 stage 3.5: non-null while the transport has withheld the scene
  // topic's LAST WIRE FRAME for failing schema-version negotiation - see
  // WsTransport.onVersionRejection. `scene` above simply stops being
  // updated while this is non-null (see connect() below), so it is correct
  // but stale by definition the moment this becomes non-null.
  //
  // Review-fix: this alone is NOT the store's full "safe to act on scene
  // data" signal - see sceneVersionRecovering below and
  // getSceneBlockingRejection, which is what SceneCanvas.tsx actually
  // gates on. A 4-lens adversarial review additionally found that ONLY
  // SceneCanvas checked any form of this signal: every sibling chrome
  // surface (ViewPopover, Composer, PinOverlay, the command palette) read
  // `scene` directly and fired real mutating intents completely
  // unguarded. That gap is closed at the transport layer instead
  // (WsTransport.setTopicBlocked, kept in sync by updateSceneBlockedState
  // below) precisely because "never read `scene` without checking this
  // first" is not enforceable per-reader - a transport-level send-side
  // gate is.
  private sceneVersionRejection: BridgeRejection | null = null;

  constructor(private readonly transport: WsTransport) {}

  private bind<T>(topic: LiveTopicName, assign: (value: T) => void): () => void {
    return bindTopic(this.transport, topic, assign, () => this.emit());
  }

  /** ADR-003 stage 3.4: apply one `kind:"patch"` frame's ops on top of the
   * current scene, in place of a full snapshot.
   *
   * Returns false when the patch cannot be safely applied - the caller then
   * re-snapshots. There is no partial/best-effort application: the result is
   * either committed whole or discarded whole, so the store can never hold a
   * scene that never existed server-side. Three things cause a refusal:
   *
   * 1. baseRevision does not match the revision this client is at - a frame
   *    was missed, and the missing ops are by construction the only thing
   *    that could close the gap, so only a fresh snapshot can.
   * 2. An op kind this client does not understand - a real protocol gap.
   * 3. The RESULT fails the generated scene validator (review-fix, below).
   *
   * REVIEW-FIX - the result is validated before it is committed. Ops used to
   * be applied straight from bare TypeScript casts with no runtime check,
   * which was not merely "unvalidated data can enter the store" but
   * something strictly worse than the pre-3.4 behavior it replaced: a
   * malformed op that does not happen to throw would ALSO advance
   * `revision`, so every later patch's baseRevision matched and the gap
   * detector could never notice. `{"op":"removeNodes","ids":null}` is the
   * sharp case - `new Set(null)` is an empty set, so it removes nothing,
   * returns true, and the client shows a node the server deleted with no
   * mechanism able to detect it, permanently, until a reconnect. A snapshot
   * carrying the same corruption was always caught loudly by this same
   * validator and dropped whole. Validating the result restores exactly that
   * property, and costs what the snapshot path already cost per publish (one
   * validateSceneState over the scene) - this stage's win is bytes on the
   * wire, which is untouched by it.
   *
   * Untouched nodes keep their EXACT existing object references (only
   * changed/added ones are new objects), and a meta-only patch leaves the
   * `nodes` ARRAY itself identical too. Nothing in the app benefits from
   * that today - SceneCanvas.tsx's toFlowNodes still rebuilds every flow
   * node on every scene change, and the SPA has no React.memo anywhere -
   * but it is the property ADR-011 stage 11.1's memoization depends on, and
   * preserving it here costs nothing while retrofitting it later would mean
   * revisiting this code. */
  /** Log why a patch was rejected and refuse it whole. Always returns false
   * so an op case can `return this.refusePatch(...)` in one line. */
  private refusePatch(reason: string, op: unknown): boolean {
    console.error("[scene] malformed patch op, re-snapshotting:", reason, op);
    return false;
  }

  private applyScenePatch(patch: ScenePatch): boolean {
    if (patch.baseRevision !== this.scene.revision) return false;
    let nodes = this.scene.nodes;
    let edges = this.scene.edges;
    let meta: Record<string, unknown> = {};
    // ADR-012 stage 12.3: collected during the loop below, fired only after
    // the whole patch is confirmed valid and committed (see the bottom of
    // this method) - a patch that gets refused mid-loop or fails the
    // post-loop TOPIC_VALIDATORS check must never announce a transition for
    // a mutation that didn't actually land.
    const runAnnouncements: string[] = [];
    try {
      for (const op of patch.ops) {
        switch (op.op) {
          case "upsertNode": {
            if (!isWireRow<SceneNodeRow>(op.node)) return this.refusePatch("upsertNode.node is not a row", op);
            // Rows arrive sparse - every field at its default is omitted
            // (backend/domain/node_wire.py). Restored here, before anything
            // reads the row, exactly as validateSceneState restores a
            // snapshot's; an upsert REPLACES the old row, so a field reset to
            // its default must come back as the default, not the old value.
            const node = hydrateSceneNodeRow(op.node) as SceneNodeRow;
            const index = nodes.findIndex((n) => n.id === node.id);
            // ADR-012 stage 12.3: diffed against the row this patch is about
            // to REPLACE (undefined for a genuinely new node, which
            // describeNodeRunTransition treats as "say nothing" - a create
            // is not a running->done transition).
            const message = describeNodeRunTransition(index === -1 ? undefined : nodes[index], node);
            if (message) runAnnouncements.push(message);
            nodes = index === -1 ? [...nodes, node] : nodes.map((n, i) => (i === index ? node : n));
            break;
          }
          case "removeNodes": {
            if (!isIdList(op.ids)) return this.refusePatch("removeNodes.ids is not a string[]", op);
            const ids = new Set(op.ids as string[]);
            nodes = nodes.filter((n) => !ids.has(n.id));
            break;
          }
          case "upsertEdge": {
            if (!isWireRow<SceneEdgeRow>(op.edge)) return this.refusePatch("upsertEdge.edge is not a row", op);
            const edge = op.edge;
            const index = edges.findIndex((e) => e.id === edge.id);
            edges = index === -1 ? [...edges, edge] : edges.map((e, i) => (i === index ? edge : e));
            break;
          }
          case "removeEdges": {
            if (!isIdList(op.ids)) return this.refusePatch("removeEdges.ids is not a string[]", op);
            const ids = new Set(op.ids as string[]);
            edges = edges.filter((e) => !ids.has(e.id));
            break;
          }
          case "setView":
            if (!isPlainObject(op.view)) return this.refusePatch("setView.view is not an object", op);
            meta = { ...meta, ...(op.view as Record<string, unknown>) };
            break;
          case "setMeta":
            if (!isPlainObject(op.meta)) return this.refusePatch("setMeta.meta is not an object", op);
            meta = { ...meta, ...(op.meta as Record<string, unknown>) };
            break;
          default:
            console.error("[scene] unknown patch op, re-snapshotting:", op.op);
            return false;
        }
      }
    } catch (error) {
      // Review-fix: a malformed op body can THROW rather than merely produce
      // wrong data (`new Set(7)` is "number 7 is not iterable"; a null
      // `op.node` dereferences). Without this the exception escaped through
      // the listener fan-out to socket.onmessage, so the `if
      // (!applyScenePatch(...))` resync never ran and any sibling listener
      // was skipped - the exact "refuse whole and self-heal" contract this
      // method advertises, silently not holding.
      console.error("[scene] patch op threw, re-snapshotting:", error);
      return false;
    }
    // Review-fix: `nodes`/`edges`/`revision` are listed after `...meta` so a
    // meta key can never overwrite them, and `pins`/`schemaVersion`/
    // `minCompatibleSchemaVersion` are restated for the same reason - a
    // `setMeta` carrying `{"pins": null}` would otherwise blank the pin list
    // and crash PinOverlay's `scene.pins.filter(...)` on every render. The
    // backend sends no such key today; this makes the guard structural
    // rather than one backend field name away from being needed.
    const candidate: SceneState = {
      ...this.scene,
      ...meta,
      nodes,
      edges,
      pins: this.scene.pins,
      schemaVersion: this.scene.schemaVersion,
      minCompatibleSchemaVersion: this.scene.minCompatibleSchemaVersion,
      revision: patch.revision,
    };
    const validated = validateSceneState(candidate as unknown as Record<string, unknown>);
    if (!validated.ok) {
      console.error("[scene] patch produced an invalid scene, re-snapshotting:", validated.errors);
      return false;
    }
    this.scene = candidate;
    this.pruneScientificEditors();
    // Review-fix: a successfully-applied patch is proof this client is
    // caught up, same as a fresh snapshot landing - see
    // sceneVersionRecovering's own doc for the recovery-edge race this
    // closes.
    this.sceneVersionRecovering = false;
    this.updateSceneBlockedState();
    // ADR-012 stage 12.3: only now, after the patch is confirmed committed -
    // see runAnnouncements' own doc above for why this can't fire earlier.
    for (const message of runAnnouncements) announce(message);
    this.emit();
    return true;
  }

  connect(): void {
    this.unsubscribers.push(
      this.bind<SceneState>("scene", (v) => {
        // A full canvas replacement/resync invalidates reads started in
        // the previous canvas context, even if they resolve later.
        this.cancelWorkspacePreview();
        this.scene = v;
        this.pruneScientificEditors();
        // ADR-003 stage 3.4 review-fix: the snapshot that closes an
        // outstanding resync request - see requestSceneResync below.
        this.sceneResyncPending = false;
        // Review-fix: a full snapshot is also proof of being caught up.
        this.sceneVersionRecovering = false;
        this.updateSceneBlockedState();
      }),
      this.transport.subscribe("app-settings", (payload) => {
        const validated = validateAppSettingsState(payload);
        if (!validated.ok) return;
        const dirs = validated.value.harnessTrustedDirs;
        const previous = this.trustedWorkspaceDirs;
        this.trustedWorkspaceDirs = dirs;
        if (previous !== null &&
            (previous.length !== dirs.length || previous.some((dir, i) => dir !== dirs[i]))) {
          this.cancelWorkspacePreview();
          for (const listener of this.workspaceTrustListeners) listener();
        }
      }),
      this.bind<GridControlState>("grid-control", (v) => (this.grid = v)),
      this.bind<DragSpeedState>("drag-speed", (v) => (this.dragConfig = v)),
      this.bind<FontControlState>("font-control", (v) => (this.fontConfig = v)),
      // ADR-003 stage 3.4: patches ride the SAME server-side subscription
      // the snapshot bind above established, so this adds a listener, not a
      // second subscribe. Snapshots remain the reconnect/resync answer.
      this.transport.subscribePatch("scene", (patch) => {
        if (!this.applyScenePatch(patch)) this.requestSceneResync();
      }),
      // ADR-003 stage 3.5: fires immediately with the current (usually null)
      // state on subscribe, then again on every change - see
      // onVersionRejection's own doc for why that matters for a component
      // mounting after the first frame already arrived.
      //
      // Review-fix (2 findings from a 4-lens adversarial review, fixed
      // together since they share the same root cause):
      //
      // HIGH: sceneResyncPending is cleared only by the scene bind above,
      // which a version-rejected frame never reaches (checkVersionAndMaybeReject
      // withholds it before dispatch) - so a resync whose own answer gets
      // version-rejected wedges gap-recovery shut for the rest of the
      // connection: requestSceneResync's `if (this.sceneResyncPending)
      // return` guard silently no-ops for every LATER, unrelated gap too,
      // with no timeout or fallback except a full transport reconnect.
      // Fixed by clearing it here the moment a rejection fires: the
      // resync's answer (if one was in flight) is never coming through the
      // normal channel, so there is nothing left to wait for.
      //
      // MEDIUM: clearing sceneVersionRejection the instant a COMPATIBLE
      // frame arrives is correct for a snapshot (SceneCanvas can safely
      // unblock immediately - the bind above just replaced `scene`
      // wholesale) but wrong for a patch: WsTransport clears the rejection
      // synchronously in handleMessage BEFORE dispatching the patch to
      // this store's own patchListener, so SceneCanvas can unblock and
      // mount CanvasInner against the OLD, frozen-during-the-outage
      // `scene` object for one tick, before applyScenePatch (a few lines
      // below) even runs to discover the patch doesn't apply (its
      // baseRevision reflects everything that happened server-side during
      // the outage) and request a resync - transiently reproducing the
      // exact "stale canvas" failure mode this whole stage exists to
      // prevent, on the recovery edge instead of the entry edge. Fixed by
      // sceneVersionRecovering: set true here whenever a rejection fires,
      // cleared only once a frame is actually confirmed applied (the scene
      // bind above, or applyScenePatch's own success path) - SceneCanvas
      // gates on getSceneBlockingRejection(), which stays non-null across
      // that whole window, not on the raw wire-level rejection alone.
      this.transport.onVersionRejection("scene", (rejection) => {
        this.sceneVersionRejection = rejection;
        if (rejection !== null) {
          this.sceneVersionRecovering = true;
          this.sceneResyncPending = false;
        }
        this.updateSceneBlockedState();
        this.emit();
      }),
    );
  }

  /** ADR-003 stage 3.5 review-fix: true from the moment a rejection fires
   * until a frame is CONFIRMED applied (not merely until the wire-level
   * check passes) - see onVersionRejection's own doc above for the
   * recovery-edge race this closes. */
  private sceneVersionRecovering = false;

  private isSceneBlocked(): boolean {
    return this.sceneVersionRejection !== null || this.sceneVersionRecovering;
  }

  /** ADR-003 stage 3.5 review-fix: keeps the transport's topic-block gate
   * (WsTransport.setTopicBlocked) in sync with this store's own combined
   * blocked signal, so every scene-mutating call site - not just the
   * canvas viewport - refuses to send while this client cannot currently
   * trust the scene topic's data. A 4-lens adversarial review found this
   * gap: only SceneCanvas checked getSceneVersionRejection; ViewPopover,
   * Composer, PinOverlay, and the command palette all kept firing real
   * scene-topic intents completely unguarded. */
  private updateSceneBlockedState(): void {
    this.transport.setTopicBlocked("scene", this.isSceneBlocked());
  }

  /** ADR-003 stage 3.4: recover from a detected patch gap by asking for a
   * fresh full snapshot.
   *
   * Re-uses the EXISTING `subscribe` message rather than adding a resync
   * intent: its server-side handler (app.py's _handle_message) already does
   * exactly and only what a resync needs - send this topic's current
   * snapshot to THIS connection, without advancing the shared revision or
   * disturbing any other connection. A new intent would have had to
   * re-derive that from scratch, and intents cannot address the requesting
   * connection anyway (dispatch_intent has no connection handle), so it
   * would have had to broadcast to everyone instead.
   *
   * Deliberately fire-and-forget: a resync is this client's own recovery
   * bookkeeping, not a user action, so a transient failure must not raise
   * an error banner at someone who did nothing wrong.
   *
   * REVIEW-FIX (measured against a real backend): at most ONE request is in
   * flight at a time. Without that guard a single dropped frame during a
   * burst of mutations was catastrophic rather than self-healing - the
   * client refuses EVERY subsequent patch until its snapshot arrives, and
   * each refusal fired another resync, each answered with another FULL
   * snapshot. Measured: one dropped frame inside a 15-mutation burst
   * produced 14 resync requests and 14 full snapshots (602 KiB on a small
   * scene; ~22 MB at the 500-node workload) - dramatically WORSE than the
   * full-snapshot protocol this stage replaced, turning a momentary blip
   * into a self-inflicted flood. Suppressing duplicates makes it one
   * request and one snapshot. The flag is cleared by the scene snapshot
   * bind in connect() above, i.e. by the very frame that closes the gap, so
   * a resync that never arrives (connection died) cannot wedge recovery
   * permanently shut: reconnecting re-subscribes every topic from scratch
   * and delivers a fresh snapshot through that same bind. */
  private requestSceneResync(): void {
    if (this.sceneResyncPending) return;
    this.sceneResyncPending = true;
    this.transport.resubscribe("scene");
  }

  dispose(): void {
    this.cancelWorkspacePreview();
    this.workspaceTrustListeners.clear();
    this.scientificEditors.clear();
    for (const unsubscribe of this.unsubscribers) unsubscribe();
    this.unsubscribers.length = 0;
  }

  subscribe = (listener: Listener): (() => void) => {
    this.listeners.add(listener);
    return () => this.listeners.delete(listener);
  };

  // A preview is selected on click, not on completion of its async read.
  // Opening another document or closing Document View also cancels reads.
  beginWorkspacePreview(): number { return ++this.workspacePreviewGeneration; }
  isCurrentWorkspacePreview(generation: number): boolean {
    return generation === this.workspacePreviewGeneration;
  }
  cancelWorkspacePreview(): void { ++this.workspacePreviewGeneration; }

  subscribeWorkspaceTrust = (listener: Listener): (() => void) => {
    this.workspaceTrustListeners.add(listener);
    return () => this.workspaceTrustListeners.delete(listener);
  };

  getScene = (): SceneState => this.scene;
  /** Raw wire-level signal: was the LAST frame received for the scene topic
   * incompatible? Kept for direct inspection/tests; SceneCanvas.tsx itself
   * gates on getSceneBlockingRejection below, not this. */
  getSceneVersionRejection = (): BridgeRejection | null => this.sceneVersionRejection;
  // ADR-003 stage 3.5 review-fix: a single stable instance, not allocated
  // fresh inside the getter below - useSyncExternalStore compares
  // successive getSnapshot() results with Object.is, so a fresh object
  // literal on every call reads as "changed" on every render and drives
  // React into "Maximum update depth exceeded" (caught by this stage's own
  // SceneCanvas.test.tsx recovery test, not by inspection).
  private static readonly RECOVERING_REJECTION: BridgeRejection = {
    kind: "version",
    reason: "Recovering the canvas after a version mismatch…",
    details: [],
  };

  /** ADR-003 stage 3.5 review-fix: what SceneCanvas.tsx actually renders
   * BridgeErrorState from. Combines the raw wire-level rejection with the
   * brief post-recovery window (sceneVersionRecovering) where a compatible
   * frame has arrived but scene data has not yet been confirmed caught up
   * - see connect()'s onVersionRejection callback for the race this
   * closes. */
  getSceneBlockingRejection = (): BridgeRejection | null => {
    if (this.sceneVersionRejection) return this.sceneVersionRejection;
    if (this.sceneVersionRecovering) return SceneStore.RECOVERING_REJECTION;
    return null;
  };
  getGrid = (): GridControlState => this.grid;
  getDragConfig = (): DragSpeedState => this.dragConfig;
  getFontConfig = (): FontControlState => this.fontConfig;
  getSelectedNodeId = (): string | null => this.selectedNodeId;
  getGraphRunnerRequestedIds = (): readonly string[] | null => this.graphRunnerRequestedIds;
  getGraphRunnerRequestScope = (): WorkflowScope | undefined => this.graphRunnerScope;
  getGraphRunnerSourceRunId = (): string | undefined => this.graphRunnerSourceRunId;
  getReplyTargetNodeId = (): string | null => this.replyTargetNodeId;
  getSynthesizeTargetNodeIds = (): string[] | null => this.synthesizeTargetNodeIds;
  getFocusAcceptedPaths = (): boolean => this.focusAcceptedPaths;
  getFilterKinds = (): ReadonlySet<string> => this.filterKinds;
  getFilterStatuses = (): ReadonlySet<string> => this.filterStatuses;
  getExportInProgress = (): boolean => this.exportInProgress;

  /** Where a node created with nothing selected should be placed, in scene
   * coordinates. SceneCanvas registers a provider (it owns the React Flow
   * transform; nothing outside the provider tree can convert screen to
   * scene coordinates), and callers ask at ACTION time rather than reading
   * a stored value, so a pan or zoom between renders can never hand out a
   * stale point. Falls back to the origin before the canvas has mounted. */
  private viewportCenterProvider: (() => { x: number; y: number }) | null = null;

  setViewportCenterProvider(provider: (() => { x: number; y: number }) | null): void {
    this.viewportCenterProvider = provider;
  }

  getSpawnPoint = (): { x: number; y: number } =>
    this.viewportCenterProvider?.() ?? { x: 0, y: 0 };

  // R5.1: no-op-if-unchanged, same discipline as every other setter here that
  // guards a redundant assignment before paying for an emit() fan-out.
  setSelectedNodeId(id: string | null): void {
    if (id === this.selectedNodeId) return;
    this.selectedNodeId = id;
    this.emit();
  }

  requestGraphRunnerNodes(ids: readonly string[], scope?: WorkflowScope, sourceRunId?: string): void {
    if (ids.length === 0) return;
    // No arbitrary Graph Runner execution here: the receiving dialog still
    // requires its backend preview followed by a separate approval click.
    this.graphRunnerScope = scope;
    this.graphRunnerSourceRunId = sourceRunId;
    this.graphRunnerRequestedIds = [...new Set(ids)];
    this.emit();
  }

  clearGraphRunnerRequestedIds(): void {
    if (this.graphRunnerRequestedIds === null) return;
    this.graphRunnerRequestedIds = null;
    this.graphRunnerScope = undefined;
    this.graphRunnerSourceRunId = undefined;
    this.emit();
  }

  setReplyTargetNodeId(id: string | null): void {
    if (id === this.replyTargetNodeId && this.synthesizeTargetNodeIds === null) return;
    this.replyTargetNodeId = id;
    this.synthesizeTargetNodeIds = null;
    this.emit();
  }

  setSynthesizeTargetNodeIds(ids: string[] | null): void {
    this.synthesizeTargetNodeIds = ids;
    this.replyTargetNodeId = null;
    this.emit();
  }

  setFocusAcceptedPaths(value: boolean): void {
    if (value === this.focusAcceptedPaths) return;
    this.focusAcceptedPaths = value;
    this.emit();
  }

  // Toggles membership rather than exposing a raw setter - ViewPopover.tsx's
  // FILTER buttons only ever need "flip this one kind/status," never a bulk
  // replace, so the read-modify-write lives here (one place) rather than in
  // every caller. A fresh Set each time (not a mutate-in-place add/delete on
  // the existing one) keeps getFilterKinds' returned reference stable
  // between calls that don't change anything, matching useSyncExternalStore's
  // snapshot-stability requirement the same way every other Set/array-typed
  // getter on this store already does.
  toggleFilterKind(kind: string): void {
    const next = new Set(this.filterKinds);
    if (next.has(kind)) next.delete(kind);
    else next.add(kind);
    this.filterKinds = next;
    this.emit();
  }

  toggleFilterStatus(status: string): void {
    const next = new Set(this.filterStatuses);
    if (next.has(status)) next.delete(status);
    else next.add(status);
    this.filterStatuses = next;
    this.emit();
  }

  // Drops both filter axes at once - the View popover's Clear affordance.
  // No-op (no emit) when nothing is filtered, matching every other
  // guard-before-emit setter on this store.
  clearFilters(): void {
    if (this.filterKinds.size === 0 && this.filterStatuses.size === 0) return;
    this.filterKinds = new Set();
    this.filterStatuses = new Set();
    this.emit();
  }

  setExportInProgress(value: boolean): void {
    if (value === this.exportInProgress) return;
    this.exportInProgress = value;
    this.emit();
  }

  private emit(): void {
    for (const listener of [...this.listeners]) listener();
  }

  // -- intents (backend/canvas.py's registered surface, 1:1) ---------------

  addNode(x: number, y: number, title = ""): void {
    this.transport.fireIntent("scene", "addNode", [x, y, title]);
  }

  // R3.1: real chat nodes - createChatNode/deleteChatNode/setChatCollapsed
  // mirror backend/canvas.py's intent names 1:1 (same convention as every
  // other scene intent above).
  addChatNode(x: number, y: number, content: string, isUser: boolean, parentId?: string): void {
    const args: unknown[] = [x, y, content, isUser];
    if (parentId !== undefined) args.push(parentId);
    this.transport.fireIntent("scene", "addChatNode", args);
  }

  deleteChatNode(id: string): void {
    this.transport.fireIntent("scene", "deleteChatNode", [id]);
  }

  /** The server reads and checks the result receipt; never send browser-owned result JSON. */
  discussScientificResult(nodeId: string, resultHash: string, receiptHash = resultHash): void {
    // The new discussion becomes the backend's active chat tip. An earlier
    // composer "Replying to" / "Synthesizing" pick must not override it on
    // the next Send. Only clear after the create succeeds, and never erase
    // a newer selection made while the request was in flight.
    const replyTarget = this.replyTargetNodeId;
    const synthesisTargets = this.synthesizeTargetNodeIds;
    this.transport.fireIntent(
      "scene", "discussScientificResult", [nodeId, resultHash, receiptHash],
      undefined, false, undefined, (succeeded) => {
        if (succeeded && (replyTarget !== null || synthesisTargets !== null)
            && this.replyTargetNodeId === replyTarget
            && this.synthesizeTargetNodeIds === synthesisTargets) {
          this.setReplyTargetNodeId(null);
        }
      },
    );
  }

  // R3.5: real code nodes - deletion has no dedicated intent (code nodes are
  // never branch points/reparented, so the generic removeNodes intent below
  // already covers it).
  addCodeNode(x: number, y: number, code: string, language: string, parentId?: string): void {
    const args: unknown[] = [x, y, code, language];
    if (parentId !== undefined) args.push(parentId);
    this.transport.fireIntent("scene", "addCodeNode", args);
  }

  // A user action should not replay from the offline queue after a later
  // removal/addition. Use an explicit setter, not a client-side toggle intent.
  setChatIndexIntoKnowledge(nodeId: string, enabled: boolean): void {
    this.transport.fireIntent("scene", "setChatIndexIntoKnowledge", [nodeId, enabled], undefined, false);
  }

  setChatCollapsed(id: string, collapsed: boolean): void {
    this.transport.fireIntent("scene", "setChatCollapsed", [id, collapsed], undefined, true);
  }

  // R7.5e: legacy's "Collapse All Nodes"/"Expand All Nodes" (graphlink_
  // window_navigation.py:12-13) - a bulk is_collapsed change restricted
  // server-side to chat/conversation/html-kind nodes only. Same plain
  // fire-and-forget shape as setChatCollapsed above and every other no-arg
  // scene intent (organizeNodes, ...): the new is_collapsed values arrive
  // through the next scene snapshot, nothing synchronous needed here.
  collapseAllNodes(): void {
    this.transport.fireIntent("scene", "collapseAllNodes", [], undefined, true);
  }

  expandAllNodes(): void {
    this.transport.fireIntent("scene", "expandAllNodes", [], undefined, true);
  }

  // R3.9/R3.10: real document nodes (attachments). Unlike chat/code,
  // parentId is REQUIRED - the backend's add_document_node signature has no
  // default for it (a document node can never exist without a parent chat
  // node in the legacy app). The five backend keyword-only fields
  // (file_path/mime_type/duration_seconds/byte_size/preview_label) are
  // bundled into one optional `options` object rather than five trailing
  // optional parameters: unlike addChatNode/addCodeNode's single optional
  // trailing parentId (conditionally omitted from the wire args so the
  // backend's own default kicks in), omitting only SOME of five trailing
  // positional slots while supplying a later one is not well-formed over
  // dispatch_intent's plain `handler(*args)` positional call - so this
  // always sends the full 11-arg positional list, filling any field the
  // caller didn't supply with the exact same default the backend method
  // itself uses. Same intent name reused for collapse - see setChatCollapsed
  // below this method's call sites in SceneCanvas.tsx for why.
  addDocumentNode(
    x: number,
    y: number,
    title: string,
    content: string,
    attachmentKind: string,
    parentId: string,
    options: {
      filePath?: string;
      mimeType?: string;
      durationSeconds?: number | null;
      byteSize?: number | null;
      previewLabel?: string;
    } = {},
  ): void {
    const {
      filePath = "",
      mimeType = "",
      durationSeconds = null,
      byteSize = null,
      previewLabel = "",
    } = options;
    this.transport.fireIntent("scene", "addDocumentNode", [
      x,
      y,
      title,
      content,
      attachmentKind,
      parentId,
      filePath,
      mimeType,
      durationSeconds,
      byteSize,
      previewLabel,
    ]);
  }

  // R3.13/R3.14: real thinking nodes + generic docking. addThinkingNode has
  // no real UI creation trigger yet - same situation addCodeNode/
  // addDocumentNode were in when they landed; real creation is R4's agent
  // layer. setNodeDocked is intentionally generic (any node kind, either
  // direction) rather than a thinking-node-specific intent - it backs both
  // ThinkingNodeView's "Dock to Parent Node" and ChatNodeView's per-child
  // "Reveal Docked Items" undock action.
  addThinkingNode(x: number, y: number, thinkingText: string, parentId: string): void {
    this.transport.fireIntent("scene", "addThinkingNode", [x, y, thinkingText, parentId]);
  }

  // R3.17/R3.18: real HTML view nodes. Same posture as addThinkingNode/
  // addDocumentNode - parentId is REQUIRED (the backend's add_html_node has
  // no default for it), and there is no real UI creation trigger yet (R4's
  // agent/plugin layer). The html source string rides the same `content`
  // field every other node kind's text lives in - no new wire field.
  addHtmlNode(x: number, y: number, htmlContent: string, parentId: string): void {
    this.transport.fireIntent("scene", "addHtmlNode", [x, y, htmlContent, parentId]);
  }

  // R3.21/R3.22: real image nodes. Same posture as addThinkingNode/
  // addHtmlNode - no real UI creation trigger yet (R4's agent/plugin layer);
  // this method exists so the intent shape is testable now. The image bytes
  // themselves are never sent over this (or any) WS topic - only the small
  // imageAssetId reference string SceneNodeRow carries rides the wire; the
  // caller is responsible for having already uploaded/generated the bytes
  // and obtained imageBytesBase64 some other way (out of scope here).
  // mimeType defaults to "image/png" to match the backend's own default.
  addImageNode(
    x: number,
    y: number,
    imageBytesBase64: string,
    prompt: string,
    parentId: string,
    mimeType = "image/png",
  ): void {
    this.transport.fireIntent("scene", "addImageNode", [x, y, imageBytesBase64, prompt, parentId, mimeType]);
  }

  // Native Fal Media Studio: browser never receives an API key or directly
  // calls the Fal API. All paid requests require a backend quote nonce.
  saveFalMediaDraft(nodeId: string, draft: {
    mode: string; operation: string; modelId: string; modelName: string; prompt: string; argumentsJson: string;
  }): void {
    this.transport.fireIntent("scene", "saveFalMediaDraft", [
      nodeId, draft.mode, draft.operation, draft.modelId, draft.modelName, draft.prompt, draft.argumentsJson,
    ]);
  }

  searchFalMediaCatalog(nodeId: string, mode: string, operation: string, query: string, cursor = ""): void {
    this.transport.fireIntent("scene", "searchFalMediaCatalog", [nodeId, mode, operation, query, cursor]);
  }

  inspectFalMediaModel(nodeId: string, modelId: string): void {
    this.transport.fireIntent("scene", "inspectFalMediaModel", [nodeId, modelId]);
  }

  setFalMediaFavorite(nodeId: string, modelId: string, enabled: boolean): void {
    this.transport.fireIntent("scene", "setFalMediaFavorite", [nodeId, modelId, enabled]);
  }

  prepareFalMedia(nodeId: string, draft: {
    mode: string; operation: string; modelId: string; modelName: string; prompt: string; argumentsJson: string;
  }): void {
    this.transport.fireIntent("scene", "prepareFalMedia", [
      nodeId, draft.mode, draft.operation, draft.modelId, draft.modelName, draft.prompt, draft.argumentsJson,
    ]);
  }

  generateFalMedia(nodeId: string, approvalId: string): void {
    this.transport.fireIntent("scene", "generateFalMedia", [nodeId, approvalId]);
  }

  refreshFalMedia(nodeId: string): void {
    this.transport.fireIntent("scene", "refreshFalMedia", [nodeId]);
  }

  cancelFalMedia(nodeId: string): void {
    this.transport.fireIntent("scene", "cancelFalMedia", [nodeId]);
  }

  acknowledgeFalMediaSubmission(nodeId: string): void {
    this.transport.fireIntent("scene", "acknowledgeFalMediaSubmission", [nodeId]);
  }

  // R3.25/R3.26: real conversation nodes - the only R3 kind shaped like a
  // growing message LIST (data.history) rather than one scalar content
  // field. addConversationNode has no real UI creation trigger yet, same
  // posture as addThinkingNode/addHtmlNode/addImageNode before it. Deletion
  // has no dedicated intent (a conversation node is never a branch
  // point/reparented, so the generic removeNodes intent below already
  // covers it, same as code/thinking/html/image); collapse reuses the
  // existing generic setChatCollapsed intent below (see its own comment)
  // rather than inventing a setConversationCollapsed the backend doesn't
  // register.
  addConversationNode(x: number, y: number, parentId: string): void {
    this.transport.fireIntent("scene", "addConversationNode", [x, y, parentId]);
  }

  // sendConversationMessage appends a real user message AND triggers the
  // existing app-wide deferred notification ("AI response generation lands
  // in R4.") over the same notification WS topic the Composer/ChatNode's
  // own sendMessage already flows through - nothing new to wire on the
  // frontend for that half of it.
  async sendConversationMessage(id: string, text: string): Promise<boolean> {
    // Only a confirmed admission may clear the editor draft. A chat can be
    // refused because the Composer is busy or no provider is configured;
    // request() returns the accepted node ID, or null on refusal, and does
    // not queue a stale send for replay after disconnection.
    const accepted: unknown = await this.transport.request(
      "scene", "sendConversationMessage", [id, text],
    );
    return accepted === id;
  }

  // No live caller yet this increment (same posture as addThinkingNode when
  // it first landed) - exists so the intent shape is testable now. Will
  // back the real agent reply once R4's agent layer can call it.
  appendConversationAssistantMessage(id: string, text: string): void {
    this.transport.fireIntent("scene", "appendConversationAssistantMessage", [id, text]);
  }

  deleteConversationMessage(id: string, messageIndex: number): void {
    this.transport.fireIntent("scene", "deleteConversationMessage", [id, messageIndex]);
  }

  // R4.3: real per-node Cancel for a conversation node's own in-flight reply.
  // A second, independent registration of the same "cancelChatRequest" intent
  // name the Composer already sends on the "app-composer" topic (see
  // composerStore.ts's own cancelChatRequest) - not the same call site, just
  // two topics sharing one action name, so this is named distinctly
  // (cancelConversationRequest) to avoid implying otherwise.
  cancelConversationRequest(requestId: string): void {
    this.transport.fireIntent("scene", "cancelChatRequest", [requestId]);
  }

  setNodeDocked(id: string, docked: boolean): void {
    this.transport.fireIntent("scene", "setNodeDocked", [id, docked], undefined, true);
  }

  // R4.3c: real Regenerate Response, for both ChatNodeView's own menu and
  // CodeNodeView's menu (which resolves to its parent chat node's id before
  // calling this - see toFlowNodes below; the backend never kind-sniffs).
  regenerateResponse(chatNodeId: string): void {
    this.transport.fireIntent("scene", "regenerateResponse", [chatNodeId]);
  }

  /** Server-validated preview; these requests are never offline-replayed. */
  previewChatRerun(nodeId: string, scope: ChatRerunScope): Promise<ChatRerunPreview> {
    return this.transport.request("scene", "previewChatRerun", [nodeId, scope]) as Promise<ChatRerunPreview>;
  }

  startChatRerun(
    nodeId: string, scope: ChatRerunScope, previewToken: string, confirmLarge: boolean,
  ): Promise<{ jobId: string }> {
    return this.transport.request(
      "scene", "startChatRerun", [nodeId, scope, previewToken, confirmLarge],
    ) as Promise<{ jobId: string }>;
  }

  getChatRerunStatus(jobId: string, afterCompleted?: number): Promise<ChatRerunStatus> {
    // Opt-in cursor replays intermediate completions even if the job finishes
    // between polls. Existing callers without a cursor retain live-status reads.
    const args = afterCompleted === undefined ? [jobId] : [jobId, afterCompleted];
    return this.transport.request("scene", "getChatRerunStatus", args) as Promise<ChatRerunStatus>;
  }

  cancelChatRerun(jobId: string): Promise<{ ok: boolean }> {
    return this.transport.request("scene", "cancelChatRerun", [jobId]) as Promise<{ ok: boolean }>;
  }

  /** Message edits append versions; neither operation is safe for offline replay. */
  editChatMessage(
    chatNodeId: string, content: string, expectedContent: string,
    onSettled: (success: boolean) => void,
  ): void {
    this.transport.fireIntent(
      "scene", "editChatMessage", [chatNodeId, content, expectedContent],
      undefined, false, undefined, onSettled,
    );
  }

  editChatMessageAsNewBranch(
    chatNodeId: string, content: string, expectedContent: string,
    onSettled: (success: boolean) => void,
  ): void {
    this.transport.fireIntent(
      "scene", "editChatMessageAsNewBranch", [chatNodeId, content, expectedContent],
      undefined, false, undefined, onSettled,
    );
  }

  /** Select an existing chat alternative as an undoable scene command.
   * Version indices can be evicted by later replies; do not replay an
   * offline selection against a different saved-history ordering. */
  setChatVersion(chatNodeId: string, index: number): void {
    this.transport.fireIntent("scene", "setChatVersion", [chatNodeId, index], undefined, false);
  }

  async compareChatVersions(
    chatNodeId: string, leftIndex: number, rightIndex: number,
  ): Promise<ChatVersionComparison> {
    // Deliberately request(), not fireIntent(): the caller needs the two
    // selected snapshots and this path MUST NOT select a current version.
    const response: unknown = await this.transport.request(
      "scene", "compareChatVersions", [chatNodeId, leftIndex, rightIndex],
    );
    if (!response || typeof response !== "object") throw new Error("Invalid chat comparison response.");
    const row = response as Record<string, unknown>;
    if (typeof row.versionCount !== "number" || !Number.isSafeInteger(row.versionCount) ||
        row.versionCount < 2) throw new Error("Invalid chat comparison response.");
    return {
      left: parseChatVersionSnapshot(row.left, leftIndex),
      right: parseChatVersionSnapshot(row.right, rightIndex),
      versionCount: row.versionCount,
    };
  }

  // R4.4a: real "Generate Image from Text", for ChatNodeView's own menu -
  // resolves purely from the ChatNode's id (backend reads its own .content
  // as the prompt, mirroring legacy's node.text).
  generateImage(chatNodeId: string): void {
    this.transport.fireIntent("scene", "generateImage", [chatNodeId]);
  }

  // R4.4a: real "Regenerate Image", for ImageNodeView's own menu - resolves
  // purely from the ImageNode's id (backend reads ITS OWN .content as the
  // prompt and its parent chat node as the new sibling's parent - see
  // backend/canvas.py's resolve_regenerate_image docstring for why this is a
  // deliberate improvement over legacy's parent-.text reuse).
  regenerateImage(imageNodeId: string): void {
    this.transport.fireIntent("scene", "regenerateImage", [imageNodeId]);
  }

  // R5.1: real Web Research plugin - runWebResearch starts (or restarts) a
  // research run for an existing web_research node; cancelWebResearchRequest
  // targets it by its own in-flight requestId, the same
  // requestId-not-nodeId shape cancelConversationRequest above already
  // established for the conversation node's own per-node cancel.
  runWebResearch(nodeId: string, query: string): void {
    this.transport.fireIntent("scene", "runWebResearch", [nodeId, query]);
  }

  // ADR-021 stage 21.5: the per-node "keep these sources" preference. Its
  // whole retention pipeline (WebResearchRequest.retain_to_knowledge ->
  // _retain_documents -> the knowledge store) shipped at ADR-017 with no
  // caller ever setting the flag; this is that caller.
  setWebResearchRetainToKnowledge(nodeId: string, retain: boolean): void {
    this.transport.fireIntent("scene", "setWebResearchRetainToKnowledge", [nodeId, retain]);
  }

  cancelWebResearchRequest(requestId: string): void {
    this.transport.fireIntent("scene", "cancelWebResearchRequest", [requestId]);
  }

  async listMcpTools(serverId: string): Promise<McpCatalog> {
    return parseMcpCatalog(await this.transport.request("scene", "listMcpTools", [serverId], 120_000));
  }

  async getMcpToolSources(nodeId: string): Promise<McpParent[]> {
    return parseMcpParents(await this.transport.request("scene", "getMcpToolSources", [nodeId]));
  }

  async getMcpToolStatus(nodeId: string): Promise<McpToolStatus> {
    return parseMcpToolStatus(await this.transport.request("scene", "getMcpToolStatus", [nodeId]));
  }

  async configureMcpTool(nodeId: string, configuration: McpConfigureArgs): Promise<void> {
    await this.transport.request("scene", "configureMcpTool", [nodeId, configuration], 120_000);
  }

  async previewMcpTool(nodeId: string): Promise<McpPreview> {
    return parseMcpPreview(await this.transport.request("scene", "previewMcpTool", [nodeId], 120_000));
  }

  /** Explicit external calls are never queued or retried after a lost reply. */
  runMcpTool(nodeId: string, previewToken: string, operationId: string): Promise<GraphRun> {
    return this.transport.request("scene", "runMcpTool", [nodeId, previewToken, operationId], 10 * 60_000) as Promise<GraphRun>;
  }

  async cancelMcpTool(nodeId: string): Promise<void> {
    await this.transport.request("scene", "cancelMcpTool", [nodeId]);
  }

  async getMcpToolApprovals(): Promise<McpApproval[]> {
    return parseMcpApprovals(await this.transport.request("scene", "getMcpToolApprovals", []));
  }

  async approveMcpTool(approvalId: string, approved: boolean): Promise<void> {
    await this.transport.request("scene", "approveMcpTool", [approvalId, approved]);
  }

  async getMcpToolAttempts(nodeId: string): Promise<McpAttempt[]> {
    return parseMcpAttempts(await this.transport.request("scene", "getMcpToolAttempts", [nodeId]));
  }

  async reconcileMcpTool(nodeId: string, requestId: string): Promise<void> {
    await this.transport.request("scene", "reconcileMcpTool", [nodeId, requestId]);
  }

  // ADR-008 stage 8.3: the Builder's run controls - same requestId-shaped
  // cancel and the shared approval-future resolvers, plus the plan node's
  // own start/resume trigger (node-id-shaped: which BUILD, not which run).
  startBuilderExecution(nodeId: string): void {
    this.transport.fireIntent("builder", "startExecution", [nodeId]);
  }

  cancelBuilderRun(requestId: string): void {
    this.transport.fireIntent("builder", "cancel", [requestId]);
  }

  async approveBuilderTool(requestId: string, approvalId: string): Promise<boolean> {
    return await this.transport.request("builder", "approveTool", [requestId, approvalId]) === true;
  }

  async denyBuilderTool(requestId: string, approvalId: string): Promise<boolean> {
    return await this.transport.request("builder", "denyTool", [requestId, approvalId]) === true;
  }

  /** Resolves true only when the backend applied the edit (#1149). */
  async setPlanSteps(nodeId: string, steps: { id: string; title: string; status: string; detail: string }[]): Promise<boolean> {
    return (await this.transport.request("scene", "setPlanSteps", [nodeId, steps])) === true;
  }

  saveBuilderRecipe(nodeId: string): void {
    this.transport.fireIntent("builder", "saveRecipe", [nodeId, ""]);
  }

  // PLAN-2026-08-24 H1: the workspace agent's run controls - node-id-shaped
  // follow-up (which AGENT, not which run; the backend claims a fresh run
  // per task) and the standard requestId-shaped cancel. `harness/start`
  // itself is fired by HarnessLaunchDialog via transport.request (it
  // answers with the new node's id - the BuilderLaunchDialog precedent).
  /** The transport can time out AFTER the backend claims the run.
   * Retain its operation ID on an uncertain outcome and replay that ID,
   * never a fresh run, even after the first task finishes. A definitive
   * backend rejection releases the key for a later explicit attempt. */
  async sendHarnessMessage(nodeId: string, text: string): Promise<boolean> {
    const previous = this.uncertainHarnessSends.get(nodeId);
    const send = previous?.text === text ? previous : {
      text, operationId: `send-${Array.from(
        globalThis.crypto.getRandomValues(new Uint8Array(16)),
        (byte) => byte.toString(16).padStart(2, "0"),
      ).join("")}`,
    };
    this.uncertainHarnessSends.set(nodeId, send);
    // Timeout/disconnect is not a server refusal. Leave the key cached so a
    // subsequent Send is a deduplicated lookup, not a second execution.
    const requestId = await this.transport.request("harness", "send", [nodeId, text, true, send.operationId]);
    if (this.uncertainHarnessSends.get(nodeId) === send) this.uncertainHarnessSends.delete(nodeId);
    return typeof requestId === "string" && requestId.length > 0;
  }

  /** One-shot composer dispatch: reuse the selected harness node, otherwise
   * create one with the requested first-task execution profile. This is not
   * queueable or replayable: callers clear the draft only on admission.
   * The backend resolves the live composer model itself at dispatch time. */
  async sendComposerAgentMessage(
    text: string, newAgentProfile: "host" | "isolated" = "host",
  ): Promise<boolean> {
    const selected = this.scene.nodes.find((node) =>
      node.id === this.selectedNodeId && node.kind === "harness",
    );
    // Existing agents keep their saved profile; only new agents get a
    // launch-time choice, validated on the backend before task claim.
    const args = selected ? [text, selected.id] : [text, null, newAgentProfile];
    const nodeId = await this.transport.request("harness", "composerSend", args);
    return typeof nodeId === "string" && nodeId.length > 0;
  }

  cancelHarnessRun(requestId: string): void {
    this.transport.fireIntent("harness", "cancel", [requestId]);
  }

  // Decisions report delivery (#1155) so a definitely undelivered choice
  // can be made again; they are never resent automatically.
  approveHarnessNetwork(requestId: string, approvalId: string, scope: "once" | "task", onSettled?: (delivered: boolean) => void): void {
    this.transport.fireIntent(
      "harness", scope === "task" ? "approveNetworkForTask" : "approveNetworkOnce",
      [requestId, approvalId], undefined, false, undefined, onSettled,
    );
  }

  approveHarnessTool(requestId: string, approvalId?: string, onSettled?: (delivered: boolean) => void): void {
    this.transport.fireIntent("harness", "approveTool", approvalId ? [requestId, approvalId] : [requestId],
      undefined, false, undefined, onSettled);
  }

  denyHarnessTool(requestId: string, approvalId?: string, onSettled?: (delivered: boolean) => void): void {
    this.transport.fireIntent("harness", "denyTool", approvalId ? [requestId, approvalId] : [requestId],
      undefined, false, undefined, onSettled);
  }

  // PLAN §2.4 graded consent: approve AND stop asking for this tool for the
  // rest of the agent's session. A separate intent from approveHarnessTool
  // by design - two decisions with different blast radii should not share
  // one call shape a UI could send by accident.
  approveHarnessToolForSession(requestId: string, approvalId?: string, onSettled?: (delivered: boolean) => void): void {
    this.transport.fireIntent("harness", "approveToolForSession", approvalId ? [requestId, approvalId] : [requestId],
      undefined, false, undefined, onSettled);
  }

  // §2.3's user.ask resolution. A blank answer is a deliberate dismissal,
  // which the tool reports to the model as "declined to answer".
  answerHarnessQuestion(requestId: string, answer: string, onSettled?: (delivered: boolean) => void): void {
    this.transport.fireIntent("harness", "answer", [requestId, answer], undefined, false, undefined, onSettled);
  }

  pickHarnessWorkspace(nodeId: string): void {
    this.transport.fireIntent("harness", "pickWorkspace", [nodeId]);
  }

  useHarnessScratch(nodeId: string): void {
    this.transport.fireIntent("harness", "useScratch", [nodeId]);
  }

  // Read-only workspace browsing is request/response: a file list or preview
  // belongs to the Files panel, not to the persisted canvas scene snapshot.
  async listHarnessWorkspaceFiles(nodeId: string, path = "", cursor?: string): Promise<HarnessWorkspaceListing> {
    const args = cursor === undefined ? [nodeId, path] : [nodeId, path, cursor];
    const result: unknown = await this.transport.request("harness", "listWorkspaceFiles", args);
    return parseHarnessWorkspaceListing(result);
  }

  async readHarnessWorkspaceFile(nodeId: string, path: string, expectedRoot?: string): Promise<HarnessWorkspaceDocument> {
    const args = expectedRoot === undefined ? [nodeId, path] : [nodeId, path, expectedRoot];
    const result: unknown = await this.transport.request("harness", "readWorkspaceFile", args);
    return parseHarnessWorkspaceDocument(result);
  }

  /** Import a file from this agent's currently authorized Files root. */
  addHarnessWorkspaceFileToKnowledge(nodeId: string, path: string, expectedRoot: string): Promise<unknown> {
    return this.transport.request("knowledge", "addWorkspaceFile", [nodeId, path, expectedRoot]);
  }

  subscribeKnowledgeIngest(listener: StateListener): () => void {
    return this.transport.subscribe("knowledge-ingest", listener);
  }

  /** Library changes are independent of canvas revisions (including empty scenes). */
  subscribeKnowledgeLibrary(listener: StateListener): () => void {
    return this.transport.subscribe("knowledge-library", listener);
  }

  revealHarnessWorkspace(nodeId: string): void {
    this.transport.fireIntent("harness", "revealWorkspace", [nodeId]);
  }

  async getHarnessHooks(nodeId: string): Promise<HarnessHook[]> {
    const raw: unknown = await this.transport.request("harness", "getHooks", [nodeId]);
    if (!Array.isArray(raw)) throw new Error("Invalid agent hooks response.");
    return raw.map((item: unknown): HarnessHook => {
      if (item === null || typeof item !== "object") throw new Error("Invalid agent hook.");
      const row = item as Record<string, unknown>;
      if ((row.phase !== "before_tool" && row.phase !== "after_tool" && row.phase !== "end_run")
          || typeof row.command !== "string" || typeof row.enabled !== "boolean") {
        throw new Error("Invalid agent hook.");
      }
      return { phase: row.phase, command: row.command, enabled: row.enabled };
    });
  }

  async setHarnessHooks(nodeId: string, hooks: HarnessHook[]): Promise<void> {
    await this.transport.request("harness", "setHooks", [nodeId, hooks]);
  }

  setHarnessShell(nodeId: string, shell: string): void {
    this.transport.fireIntent("harness", "setShell", [nodeId, shell]);
  }

  removeHarnessShellAllowRule(nodeId: string, rule: string): void {
    this.transport.fireIntent("harness", "removeShellAllowRule", [nodeId, rule]);
  }

  setHarnessPermissionMode(nodeId: string, mode: string): void {
    this.transport.fireIntent("harness", "setPermissionMode", [nodeId, mode]);
  }

  setHarnessExecutionProfile(nodeId: string, profile: string): void {
    this.transport.fireIntent("harness", "setExecutionProfile", [nodeId, profile]);
  }

  setHarnessNetworkAlways(nodeId: string, enabled: boolean): void {
    this.transport.fireIntent("harness", "setNetworkAlways", [nodeId, enabled]);
  }

  async getHarnessIsolationEngine(): Promise<string | null> {
    const found: unknown = await this.transport.request("harness", "getIsolationEngine", []);
    return found === "docker" || found === "podman" ? found : null;
  }

  // R5.2: real Artifact/Drafter plugin - sendArtifactMessage appends a real
  // user instruction AND triggers ArtifactAgent.get_response(current_artifact,
  // history) for an existing artifact node; cancelArtifactRequest targets it
  // by its own in-flight requestId, the same requestId-not-nodeId shape
  // cancelConversationRequest/cancelWebResearchRequest above already
  // established for their own per-node cancel.
  sendArtifactMessage(nodeId: string, text: string): void {
    this.transport.fireIntent("scene", "sendArtifactMessage", [nodeId, text]);
  }

  setArtifactContent(
    nodeId: string, content: string, expectedContent: string,
    onSettled: (success: boolean) => void,
  ): void {
    // Never queue stale document writes while offline: the server checks
    // expectedContent, and the editor holds the unsaved draft on failure.
    this.transport.fireIntent(
      "scene", "setArtifactContent", [nodeId, content, expectedContent],
      undefined, false, undefined, onSettled,
    );
  }

  async fetchArtifactProposal(nodeId: string): Promise<{
    proposalId: string; content: string; baseSha256: string; baseMatchesCurrent: boolean; summary: string;
  } | null> {
    // Proposal Markdown can be large, so it must be fetched by explicit
    // review. Do not silently accept arbitrary unvalidated WS data.
    const value: unknown = await this.transport.request("scene", "fetchArtifactProposal", [nodeId]);
    if (value === null) return null;
    if (!isPlainObject(value) ||
        typeof value.proposalId !== "string" ||
        typeof value.content !== "string" || value.content.length > 256_000 ||
        typeof value.baseSha256 !== "string" ||
        typeof value.baseMatchesCurrent !== "boolean" ||
        typeof value.summary !== "string") {
      throw new Error("Artifact proposal response was malformed.");
    }
    return {
      proposalId: value.proposalId,
      content: value.content,
      baseSha256: value.baseSha256,
      baseMatchesCurrent: value.baseMatchesCurrent,
      summary: value.summary,
    };
  }

  acceptArtifactProposal(nodeId: string, proposalId: string, onSettled: (success: boolean) => void): void {
    this.transport.fireIntent(
      "scene", "acceptArtifactProposal", [nodeId, proposalId],
      undefined, false, undefined, onSettled,
    );
  }

  discardArtifactProposal(nodeId: string, proposalId: string, onSettled: (success: boolean) => void): void {
    this.transport.fireIntent(
      "scene", "discardArtifactProposal", [nodeId, proposalId],
      undefined, false, undefined, onSettled,
    );
  }

  cancelArtifactRequest(requestId: string): void {
    this.transport.fireIntent("scene", "cancelArtifactRequest", [requestId]);
  }

  // R5.3: real Gitlink plugin - nine intents backing the three-tab
  // Setup/Context/Proposal flow (see GitlinkNodeView.tsx's own module doc for
  // the full per-tab breakdown). fetchGitlinkRepositories/fetchGitlinkContext
  // are the only two of the nine that need a REPLY (a repo name list / the
  // lazily-fetched context XML body) rather than a fire-and-forget push
  // through the next scene snapshot - transport.fireIntent()/intent() are
  // both declared `: void` (confirmed by reading transport.ts: neither
  // returns a value), so neither can be what "returns a Promise" means here.
  // transport.request() is the real request/response primitive for that (the
  // same one transport.test.ts's own "system"/"ping" round-trip exercises) -
  // these two ride that instead. Every other Gitlink method below stays on
  // the ordinary fireIntent() path (ADR-003 stage 3.1), exactly like every
  // other scene intent above.
  fetchGitlinkRepositories(nodeId: string): Promise<string[]> {
    return this.transport.request("scene", "fetchGitlinkRepositories", [nodeId]) as Promise<string[]>;
  }

  loadGitlinkRepoTree(nodeId: string, repo: string, branch: string): void {
    this.transport.fireIntent("scene", "loadGitlinkRepoTree", [nodeId, repo, branch]);
  }

  setGitlinkLocalRoot(nodeId: string, localRoot: string): void {
    this.transport.fireIntent("scene", "setGitlinkLocalRoot", [nodeId, localRoot], undefined, true);
  }

  // Opens the real native OS folder picker (backend/native_dialogs.py, the
  // same primitive Settings' Ollama/Llama.cpp Scan Folder buttons already
  // use) and, on a folder being picked, sets it server-side exactly like
  // setGitlinkLocalRoot above - fire-and-forget, the new value arrives back
  // through the next scene snapshot rather than a direct reply.
  pickGitlinkLocalRoot(nodeId: string): void {
    // ADR-003 stage 3.1 review-fix: opens a native OS folder dialog
    // server-side and waits on the user, not the network - see
    // NATIVE_DIALOG_TIMEOUT_MS's own doc.
    this.transport.fireIntent("scene", "pickGitlinkLocalRoot", [nodeId], NATIVE_DIALOG_TIMEOUT_MS);
  }

  importGitlinkSnapshot(nodeId: string, repo: string, branch: string): void {
    this.transport.fireIntent("scene", "importGitlinkSnapshot", [nodeId, repo, branch]);
  }

  // scopeMode/selectedPaths are never independently mirrored server-side via
  // their own setter intent (see GitlinkNodeView.tsx's Setup tab doc) - they
  // only ever travel as parameters of this one call, read from local
  // component state at the moment Build Context is clicked.
  buildGitlinkContext(nodeId: string, scopeMode: string, selectedPaths: string[]): void {
    this.transport.fireIntent("scene", "buildGitlinkContext", [nodeId, scopeMode, selectedPaths]);
  }

  fetchGitlinkContext(nodeId: string): Promise<string> {
    return this.transport.request("scene", "fetchGitlinkContext", [nodeId]) as Promise<string>;
  }

  runGitlinkChangeSet(nodeId: string, taskPrompt: string): void {
    this.transport.fireIntent("scene", "runGitlinkChangeSet", [nodeId, taskPrompt]);
  }

  // Same requestId-not-nodeId shape cancelConversationRequest/
  // cancelWebResearchRequest/cancelArtifactRequest above already established
  // for their own per-node cancel.
  cancelGitlinkRequest(requestId: string): void {
    this.transport.fireIntent("scene", "cancelGitlinkRequest", [requestId]);
  }

  // Pass only the server's full-proposal fingerprint and selected FILE PATHS.
  // The backend determines all file contents and validates membership,
  // optimistic baselines, local root, and the approval fingerprint.
  applyGitlinkChanges(nodeId: string, fingerprint: string, selectedPaths: string[]): void {
    this.transport.fireIntent("scene", "applyGitlinkChanges", [nodeId, fingerprint, selectedPaths]);
  }

  // Review Lens node - seven intents backing the Setup/Walkthrough/
  // Findings flow (see CodeReviewNodeView.tsx's own module doc for the
  // per-tab breakdown). fetchCodeReviewDiffText is the one lazy
  // read-after-fetch (the fetchGitlinkContext precedent): the full
  // unified diff never rides the scene snapshot, so the Walkthrough tab
  // pulls it on demand keyed by codeReviewDiffVersion. Every other
  // Review Lens method below stays on fireIntent - only the two
  // request/response reads need the id synchronously.
  setCodeReviewPrUrl(nodeId: string, prUrl: string): void {
    this.transport.fireIntent("scene", "setCodeReviewPrUrl", [nodeId, prUrl], undefined, true);
  }

  fetchCodeReviewDiff(nodeId: string, prUrl: string): void {
    this.transport.fireIntent("scene", "fetchCodeReviewDiff", [nodeId, prUrl]);
  }

  fetchCodeReviewDiffText(nodeId: string): Promise<string> {
    return this.transport.request("scene", "fetchCodeReviewDiffText", [nodeId]) as Promise<string>;
  }

  runCodeReview(nodeId: string): void {
    this.transport.fireIntent("scene", "runCodeReview", [nodeId]);
  }

  cancelCodeReviewRequest(requestId: string): void {
    this.transport.fireIntent("scene", "cancelCodeReviewRequest", [requestId]);
  }

  askCodeReviewQuestion(nodeId: string, question: string): void {
    this.transport.fireIntent("scene", "askCodeReviewQuestion", [nodeId, question]);
  }

  dismissCodeReviewFinding(nodeId: string, findingId: string): void {
    this.transport.fireIntent("scene", "dismissCodeReviewFinding", [nodeId, findingId]);
  }

  /** Preview & approval are request/response only: NEVER queue or replay posting. */
  previewCodeReviewComment(
    nodeId: string, findingId: string,
  ): Promise<
    | { previewId: string; body: string; path: string; line: number; pr: string }
    | { error: string }
  > {
    return this.transport.request("scene", "previewCodeReviewComment", [nodeId, findingId]) as Promise<
      | { previewId: string; body: string; path: string; line: number; pr: string }
      | { error: string }
    >;
  }

  postCodeReviewComment(nodeId: string, previewId: string): Promise<{ posted?: boolean; error?: string }> {
    // Neither comment contents nor credentials cross the wire. This is
    // intentionally NOT fireIntent(queueable=true): a lost reply must
    // never cause a second GitHub comment on reconnect.
    return this.transport.request("scene", "postCodeReviewComment", [nodeId, previewId]) as Promise<{
      posted?: boolean; error?: string;
    }>;
  }

  proposeCodeReviewFix(nodeId: string, findingId: string): Promise<{ nodeId?: string; error?: string }> {
    return this.transport.request("scene", "proposeCodeReviewFix", [nodeId, findingId]) as Promise<{
      nodeId?: string; error?: string;
    }>;
  }

  // R5.4: Execution Sandbox node - setCodeSandboxRequirements/
  // runCodeSandbox/cancelCodeSandboxRequest mirror backend/canvas.py's
  // registered intent names 1:1, same convention as every scene intent
  // above. backend/canvas.py's start_code_sandbox_run has no
  // mode-dependent field split (see its own docstring); a run's input_text
  // always lands in code_sandbox_prompt, and an empty prompt is a legitimate
  // "re-run the existing code_sandbox_code" request, not an error, at the
  // WS-intent layer - CodeSandboxNodeView is the one that decides whether
  // that's currently sensible to allow (see its own Run-enablement comment).
  setCodeSandboxRequirements(nodeId: string, requirementsText: string): void {
    this.transport.fireIntent("scene", "setCodeSandboxRequirements", [nodeId, requirementsText], undefined, true);
  }

  setCodeSandboxCode(
    nodeId: string, code: string, expectedCode: string,
    onSettled: (success: boolean) => void,
  ): void {
    // Human code writes cannot be replayed after a disconnect: the server
    // checks expectedCode and refuses edits during approval or execution.
    this.transport.fireIntent(
      "scene", "setCodeSandboxCode", [nodeId, code, expectedCode],
      undefined, false, undefined, onSettled,
    );
  }

  // ADR-005 stage 5.5: the approval panel's own source-build opt-in
  // checkbox - fires immediately on toggle, same posture as
  // setCodeSandboxRequirements above, not deferred to Approve.
  setCodeSandboxAllowSourceBuilds(nodeId: string, allow: boolean): void {
    this.transport.fireIntent("scene", "setCodeSandboxAllowSourceBuilds", [nodeId, allow]);
  }

  runCodeSandbox(nodeId: string, inputText: string): void {
    this.transport.fireIntent("scene", "runCodeSandbox", [nodeId, inputText]);
  }

  cancelCodeSandboxRequest(requestId: string): void {
    this.transport.fireIntent("scene", "cancelCodeSandboxRequest", [requestId]);
  }

  // R5.4: the shared human-approval gate for Execution Sandbox
  // (backend/agents.py's AgentDispatcher._resolve_approval - the same
  // primitive the harness's own approveTool/denyTool intents reuse, on the
  // separate "harness" topic rather than duplicating these two here). Both take
  // ONLY a requestId - never a node id, never the code itself - mirroring
  // applyGitlinkChanges's own "this store method has no opinion on the
  // content, it just forwards the caller's requestId" posture; the caller
  // (CodeExecutionApprovalPanel via SceneCanvas's toFlowNodes closures) is
  // responsible for that requestId always being the CURRENT
  // pendingRequestId the scene snapshot says is in flight for that node,
  // never anything UI-supplied.
  approveCodeExecution(requestId: string): void {
    this.transport.fireIntent("scene", "approveCodeExecution", [requestId]);
  }

  denyCodeExecution(requestId: string): void {
    this.transport.fireIntent("scene", "denyCodeExecution", [requestId]);
  }

  // R5.4: NOT one of the 8 registered WS intents above - a thin passthrough
  // to the transport's own subscribeStream() (already exercised by R4.4's
  // token streaming through composerStore.ts's own syncStream), exposed here
  // so CodeSandboxNodeView's live terminal pane can subscribe to a run's
  // stream frames (keyed by its own pendingRequestId) without needing direct
  // access to the private `transport` field. No backend registration is
  // needed for this - subscribeStream is a pure client-side fan-out over
  // `kind:"stream"` frames the server already broadcasts unconditionally
  // (see transport.ts's own doc comment on it).
  subscribeStream(requestId: string, listener: StreamListener): () => void {
    return this.transport.subscribeStream(requestId, listener);
  }

  // R3.3: the Composer's real Send action - a real user ChatNode. The
  // assistant's reply is deferred to R4 (graphlink_config.py's Qt/non-Qt
  // split is a prerequisite for calling the real agent layer); the backend
  // surfaces that honestly via the existing notification topic, no fake
  // response synthesized here.
  //
  // ADR-002 Workstream 1: consumes replyTargetNodeId (if a "Branch from
  // here" pick is pending) as this one send's branch_from_node_id override,
  // then clears it - so it applies to exactly one send, never lingers onto
  // a later, unrelated one. Callers never pass a branch target directly;
  // they call setReplyTargetNodeId first (see that setter's own comment).
  //
  // ADR-002 Workstream 1 ("Synthesize Branches"): checked FIRST, ahead of
  // replyTargetNodeId - if a synthesis selection is staged, this send's
  // text is the user's synthesis instructions, not an ordinary message, so
  // it fires the dedicated synthesizeBranches intent instead of sendMessage
  // and returns early. The two staging fields are already kept mutually
  // exclusive by their own setters, so this branch and the replyTargetNodeId
  // branch below it can never both apply to the same call.
  sendMessage(
    text: string,
    useKnowledge: boolean | null = null,
    onSettled?: (admitted: boolean) => void,
  ): void {
    const synthesizeNodeIds = this.synthesizeTargetNodeIds;
    if (synthesizeNodeIds !== null) {
      // REVIEW-FIX: this used to clear the staged synthesize-target selection
      // synchronously, in the same stack frame as firing the intent - before
      // the request had any chance to succeed or fail. fireIntent's own send
      // is always async (a WS send cannot settle synchronously), so the
      // clear was provably racing ahead of any real signal. Deferred to
      // onSettled and gated on success: a failed/dropped send (e.g. offline,
      // since this intent is deliberately non-queueable - synthesizing
      // branches creates new data, so it must not be replayed) leaves the
      // staged selection in place so the user can retry it, instead of
      // silently losing it.
      this.transport.fireIntent(
        "scene",
        "synthesizeBranches",
        [synthesizeNodeIds, text],
        undefined,
        false,
        undefined,
        (succeeded) => {
          if (succeeded) this.setSynthesizeTargetNodeIds(null);
          onSettled?.(succeeded);
        },
      );
      return;
    }
    const branchFromNodeId = this.replyTargetNodeId;
    const args: unknown[] = [text];
    if (branchFromNodeId !== null || useKnowledge !== null) args.push(branchFromNodeId);
    if (useKnowledge !== null) args.push(useKnowledge);
    // REVIEW-FIX: same optimistic-clear-before-confirm bug as above, for the
    // "Branch from here" reply target. Cleared only once the send has
    // actually settled successfully, so a failure leaves the staged branch
    // target in effect for a retry rather than silently dropping it (a
    // retry sent with no branch_from_node_id falls through to the current
    // tip server-side - see backend/branches.py's send_message - silently
    // misplacing the message the user meant to branch).
    this.transport.fireIntent("scene", "sendMessage", args, undefined, false, undefined, (succeeded) => {
      if (succeeded && branchFromNodeId !== null) this.setReplyTargetNodeId(null);
      onSettled?.(succeeded);
    });
  }

  getChatKnowledgePreference(nodeId: string | null = null): Promise<ChatKnowledgePreference> {
    return this.transport.request(
      "scene", "getChatKnowledgePreference", [nodeId],
    ) as Promise<ChatKnowledgePreference>;
  }

  async setChatUseKnowledge(nodeId: string, enabled: boolean): Promise<void> {
    await this.transport.request("scene", "setChatUseKnowledge", [nodeId, enabled]);
  }

  moveNode(id: string, x: number, y: number): void {
    this.transport.fireIntent("scene", "moveNode", [id, x, y], undefined, true);
  }

  // R6.1 follow-up: a group drag's commit (the group's own node PLUS every
  // transitive member) uses this instead of N individual moveNode calls -
  // see backend/canvas.py's SceneDocument.move_nodes for why calling
  // moveNode once per node published a scene snapshot after EACH one
  // landed, rendering as a visible stretch-then-resettle glitch on every
  // group drag release once the group-bounds recompute could genuinely
  // grow a box (rather than staying frozen, the bug the growth logic
  // itself was fixing).
  moveNodes(positions: Array<{ id: string; x: number; y: number }>): void {
    // ADR-003 stage 3.6: queueable - a position commit is idempotent
    // last-write-wins, the ADR's own literal "move" example, and the
    // exit-criterion scenario (kill the server mid-drag) this stage names.
    this.transport.fireIntent(
      "scene",
      "moveNodes",
      [positions.map((p) => [p.id, p.x, p.y])],
      undefined,
      true,
    );
  }

  // The backend owns all frame/container bounds math but cannot measure a
  // node's rendered height itself, so the canvas reports what it actually
  // laid out (SceneCanvas's own dimension-change handler, debounced and
  // diffed - only genuinely changed sizes reach here). Queueable and
  // idempotent last-write-wins for the same reason moveNodes is: a size
  // report is a statement about the present, so a stale queued one is
  // harmlessly superseded by the next.
  reportNodeSizes(sizes: Array<[string, number, number]>): void {
    if (sizes.length === 0) return;
    this.transport.fireIntent("scene", "reportNodeSizes", [sizes], undefined, true);
  }

  removeNodes(ids: string[]): void {
    if (ids.length > 0) this.transport.fireIntent("scene", "removeNodes", [ids]);
  }

  connectNodes(source: string, target: string): void {
    this.transport.fireIntent("scene", "connectNodes", [source, target]);
  }

  removeEdges(ids: string[]): void {
    if (ids.length > 0) this.transport.fireIntent("scene", "removeEdges", [ids]);
  }

  addPin(title: string, x: number, y: number, note = ""): void {
    this.transport.fireIntent("scene", "addPin", [title, x, y, note]);
  }

  updatePin(id: string, title: string, note: string): void {
    this.transport.fireIntent("scene", "updatePin", [id, title, note], undefined, true);
  }

  removePin(id: string): void {
    this.transport.fireIntent("scene", "removePin", [id]);
  }

  setSnapToGrid(enabled: boolean): void {
    this.transport.fireIntent("scene", "setSnapToGrid", [enabled], undefined, true);
  }

  // R7.5b-1: same bare-bool/"scene"-topic shape as setSnapToGrid above.
  setFadeConnections(enabled: boolean): void {
    this.transport.fireIntent("scene", "setFadeConnections", [enabled], undefined, true);
  }

  // R7.5b-2: same shape again - intent name matches the legacy
  // GridControlBridge's own setOrthogonalConnections Slot name 1:1.
  setOrthogonalConnections(enabled: boolean): void {
    this.transport.fireIntent("scene", "setOrthogonalConnections", [enabled], undefined, true);
  }

  // R7.5b-3: the fourth and final legacy grid-control toggle.
  setSmartGuides(enabled: boolean): void {
    this.transport.fireIntent("scene", "setSmartGuides", [enabled], undefined, true);
  }

  setDragFactor(factor: number): void {
    this.transport.fireIntent("scene", "setDragFactor", [factor], undefined, true);
  }

  // ADR-010 stage 10.2: undo/redo. NOT queueable (the 5th fireIntent arg) -
  // replaying an undo minutes later against a scene the user has since
  // changed would reverse whatever happens to be on the stack THEN, not what
  // they asked to undo. A refused/dropped undo is safe; a mis-replayed one
  // is exactly the silent data damage this whole feature exists to prevent.
  undo(): void {
    this.transport.fireIntent("scene", "undo", []);
  }

  redo(): void {
    this.transport.fireIntent("scene", "redo", []);
  }

  /** ADR-010 stage 10.5: reverse an entire agent build in one action. */
  undoRun(runId: string): void {
    this.transport.fireIntent("scene", "undoRun", [runId]);
  }

  organizeNodes(): void {
    this.transport.fireIntent("scene", "organizeNodes", []);
  }

  /** Read the explicit semantic classification of saved graph connections. */
  async getEdgeRoles(): Promise<Record<string, EdgeRole>> {
    return this.transport.request("scene", "getEdgeRoles", []) as Promise<Record<string, EdgeRole>>;
  }

  /** Change an edge's ancestry semantics without deleting its connection. */
  async setEdgeRole(edgeId: string, role: EdgeRole): Promise<void> {
    await this.transport.request("scene", "setEdgeRole", [edgeId, role]);
  }

  async startInvestigation(question: string, successCriteria: string, template: "blank" | "starter" | "example",
    expectedQuestion = "", expectedSuccessCriteria = ""): Promise<void> {
    await this.transport.request("scene", "startInvestigation", [question, successCriteria, template, expectedQuestion, expectedSuccessCriteria]);
  }

  async setInvestigationItem(nodeId: string, role: InvestigationItemRow["role"], sourceLabel = "", sourceUrl = "", sourceExcerpt = "", expectedFingerprint?: string): Promise<void> {
    const args = [nodeId, role, sourceLabel, sourceUrl, sourceExcerpt];
    if (expectedFingerprint !== undefined) args.push(expectedFingerprint);
    await this.transport.request("scene", "setInvestigationItem", args);
  }

  async addInvestigationNote(role: InvestigationItemRow["role"], title: string, content: string): Promise<string> {
    const value: unknown = await this.transport.request("scene", "addInvestigationNote", [role, title, content]);
    if (typeof value !== "string" || !value) throw new Error("The new investigation item was not returned. Refresh the canvas before trying again.");
    return value;
  }

  async updateInvestigationNote(nodeId: string, content: string, expectedContent: string): Promise<void> {
    await this.transport.request("scene", "setNoteContent", [nodeId, content, expectedContent]);
  }

  async removeInvestigationItem(nodeId: string, expectedFingerprint: string, expectedReviewedAt: string): Promise<void> {
    await this.transport.request("scene", "removeInvestigationItem", [nodeId, expectedFingerprint, expectedReviewedAt]);
  }

  async addInvestigationLink(sourceId: string, targetId: string, relation: InvestigationLinkRow["relation"]): Promise<void> {
    await this.transport.request("scene", "addInvestigationLink", [sourceId, targetId, relation]);
  }

  async removeInvestigationLink(linkId: string): Promise<void> {
    await this.transport.request("scene", "removeInvestigationLink", [linkId]);
  }

  async reviewInvestigationItem(nodeId: string, expectedFingerprint: string, note = ""): Promise<void> {
    await this.transport.request("scene", "reviewInvestigationItem", [nodeId, expectedFingerprint, note]);
  }

  async exportInvestigation(): Promise<string> {
    const value: unknown = await this.transport.request("scene", "exportInvestigation", []);
    if (typeof value !== "string") throw new Error("The investigation report was not returned. Try exporting again.");
    return value;
  }

  async startInvestigationBuilder(goal: string): Promise<string> {
    // Redact the investigation snapshot before it becomes a persistent plan goal.
    const value: unknown = await this.transport.request("builder", "start", [goal, "copilot", 12, 150_000, 900, null, true]);
    if (typeof value !== "string" || !value) throw new Error("The investigation plan could not be started. Select a model and try again.");
    return value;
  }

  workflowLibrary<T = unknown>(action: string, payload: Record<string, unknown> = {}): Promise<T> {
    return this.transport.request("scene", "workflowLibrary", [action, payload]) as Promise<T>;
  }

  mutateWorkflowNode<T = unknown>(action: string, payload: Record<string, unknown>): Promise<T> {
    return this.transport.request("scene", "mutateWorkflowNode", [action, payload]) as Promise<T>;
  }

  previewGraphRun(nodeIds: string[], scope?: WorkflowScope, sourceRunId?: string): Promise<GraphRunPreview> {
    const args = scope ? [nodeIds, scope, sourceRunId ?? null] : [nodeIds];
    return this.transport.request("scene", "previewGraphRun", args) as Promise<GraphRunPreview>;
  }

  getWorkflowHistory(offset = 0): Promise<WorkflowHistoryPage> {
    return this.transport.request("scene", "getWorkflowHistory", [offset]) as Promise<WorkflowHistoryPage>;
  }

  getWorkflowRunDetail(graphId: number, runId: string): Promise<WorkflowRunDetail> {
    return this.transport.request("scene", "getWorkflowRunDetail", [graphId, runId]) as Promise<WorkflowRunDetail>;
  }

  showWorkflowStep(graphId: number, runId: string, index: number): Promise<WorkflowContents> {
    return this.transport.request("scene", "showWorkflowStep", [graphId, runId, index]) as Promise<WorkflowContents>;
  }

  showWorkflowPreviewStep(nodeIds: string[], token: string, index: number, scope?: WorkflowScope,
                          sourceRunId?: string): Promise<WorkflowContents> {
    return this.transport.request("scene", "showWorkflowPreviewStep",
      [nodeIds, token, index, scope ?? null, sourceRunId ?? null]) as Promise<WorkflowContents>;
  }

  getWorkflowCanvasState(): Promise<WorkflowCanvasState> {
    return this.transport.request("scene", "getWorkflowCanvasState", []) as Promise<WorkflowCanvasState>;
  }

  connectModelInput(sourceId: string, targetId: string): void {
    // Same fireIntent error surface as note text ports. Rejected drags must
    // show the server's cycle/type validation rather than an unhandled promise.
    this.transport.fireIntent("scene", "connectModelInput", [sourceId, targetId]);
  }

  addModelNode(sourceId: string, provider: string, modelId: string): Promise<string> {
    return this.transport.request("scene", "addModelNode", [sourceId, provider, modelId]) as Promise<string>;
  }

  configureModelNode(sourceId: string, provider: string, modelId: string, targetId: string): Promise<GraphModelBinding[]> {
    return this.transport.request(
      "scene", "configureModelNode", [sourceId, provider, modelId, targetId],
    ) as Promise<GraphModelBinding[]>;
  }

  getGraphModelBindings(): Promise<GraphModelBinding[]> {
    return this.transport.request("scene", "getGraphModelBindings", []) as Promise<GraphModelBinding[]>;
  }

  bindGraphModel(sourceId: string, targetId: string, provider: string, modelId: string): Promise<GraphModelBinding[]> {
    return this.transport.request("scene", "bindGraphModel", [sourceId, targetId, provider, modelId]) as Promise<GraphModelBinding[]>;
  }

  unbindGraphModel(targetId: string): Promise<GraphModelBinding[]> {
    return this.transport.request("scene", "unbindGraphModel", [targetId]) as Promise<GraphModelBinding[]>;
  }

  previewGraphModel(sourceId: string, targetId: string, provider: string, modelId: string): Promise<GraphRunPreview> {
    return this.transport.request("scene", "previewGraphModel", [sourceId, targetId, provider, modelId]) as Promise<GraphRunPreview>;
  }

  executeGraphModel(
    sourceId: string, targetId: string, provider: string, modelId: string,
    previewToken: string, operationId: string,
  ): Promise<GraphRun> {
    return this.transport.request(
      "scene", "executeGraphModel", [sourceId, targetId, provider, modelId, previewToken, operationId],
    ) as Promise<GraphRun>;
  }

  executeGraphRun(nodeIds: string[], previewToken: string, operationId: string, scientific = false,
                  scope?: WorkflowScope, sourceRunId?: string): Promise<GraphRun> {
    const args = scope
      ? [nodeIds, previewToken, operationId, null, scope, sourceRunId ?? null]
      : [nodeIds, previewToken, operationId];
    // A Scientific Workbench operation may use its full 600-second isolated
    // worker budget. The ordinary graph timeout is unchanged for other runs.
    return (scientific
      ? this.transport.request("scene", "executeGraphRun", args, 3_600_000)
      : this.transport.request("scene", "executeGraphRun", args)) as Promise<GraphRun>;
  }

  getGraphRun(): Promise<LatestGraphRun | null> {
    return this.transport.request("scene", "getGraphRun", []) as Promise<LatestGraphRun | null>;
  }

  resumeGraphRun(runId: string, scientific = false): Promise<GraphRun> {
    return (scientific
      ? this.transport.request("scene", "resumeGraphRun", [runId], 3_600_000)
      : this.transport.request("scene", "resumeGraphRun", [runId])) as Promise<GraphRun>;
  }

  cancelGraphRun(runId: string): Promise<{ ok: boolean }> {
    return this.transport.request("scene", "cancelGraphRun", [runId]) as Promise<{ ok: boolean }>;
  }

  /** Request the current server-side layout without changing the canvas. */
  async previewOrganize(options: OrganizationOptions): Promise<OrganizationPreview> {
    const args: unknown[] = [
      options.scope, options.rootId, options.nodeIds, options.fixedNodeIds,
      options.preserveFrameSizes,
    ];
    // Omit the optional tail for existing tree callers/protocol fixtures.
    if (options.layoutStyle === "dag") args.push("dag");
    return this.transport.request("scene", "previewOrganize", args) as Promise<OrganizationPreview>;
  }

  /** Apply only if the same backend-calculated plan still matches the graph. */
  async applyOrganize(options: OrganizationOptions, planId: string): Promise<void> {
    const args: unknown[] = [
      options.scope, options.rootId, options.nodeIds, options.fixedNodeIds,
      options.preserveFrameSizes, planId,
    ];
    if (options.layoutStyle === "dag") args.push("dag");
    await this.transport.request("scene", "applyOrganize", args);
  }


  // ADR-012 stage 12.6: the bundled sample workspace - a small, fixed 3-node
  // demo the backend hardcodes (see backend/api/intents_onboarding.py's own
  // docstring). Called from both SceneCanvas.tsx's empty-canvas hint and
  // OnboardingDialog.tsx's "load the sample workspace" step.
  loadSampleWorkspace(): void {
    this.transport.fireIntent("scene", "loadSampleWorkspace", []);
  }

  // R6.5: session save - targets "app-chat-library", not "scene", since
  // Save is a chat-library concern (it needs chat_id/title bookkeeping the
  // scene topic has no notion of), matching loadChat's own home despite
  // being triggered from a different UI surface (the app bar's Save
  // button, not the library dialog) - an intent's topic is about which
  // backend module owns it, not which component happens to dispatch it
  // (see this file's own "grid-control" calls just below for the same
  // precedent: not every method here targets "scene").
  saveChat(): void {
    this.transport.fireIntent("app-chat-library", "saveChat", []);
  }

  // R7.5a: command-palette's "New Chat" - same "app-chat-library", not
  // "scene", topic-ownership reasoning as saveChat above; newChat already
  // exists and is wired from the chat-library dialog, this just gives the
  // command palette a second entry point to the same real intent.
  newChat(): void {
    this.cancelWorkspacePreview();
    this.transport.fireIntent("app-chat-library", "newChat", []);
  }

  // -- R6.1: Notes/Frames/Containers ----------------------------------------
  //
  // Mirrors backend/canvas.py's register_canvas() intent names/argument
  // order 1:1, same convention as every scene intent above. addNote/
  // createFrame/createContainer all return the new node's id server-side
  // (register_canvas's own handlers `return node.id`), but - same posture as
  // every other addXNode method above (addChatNode, addThinkingNode,
  // addHtmlNode, addImageNode, addConversationNode, ...) - this stays a
  // plain fire-and-forget intent() call, not request(): the new node arrives
  // through the next scene snapshot like any other mutation, and nothing on
  // the frontend needs the id synchronously the way fetchGitlinkRepositories/
  // fetchGitlinkContext genuinely do.

  addNote(x: number, y: number, options: { isSystemPrompt?: boolean; isSummaryNote?: boolean } = {}): void {
    const { isSystemPrompt = false, isSummaryNote = false } = options;
    this.transport.fireIntent("scene", "addNote", [x, y, isSystemPrompt, isSummaryNote]);
  }

  private async scientificIntent(pluginId: string, name: string, args: Record<string, unknown>) {
    // The server kills each worker by 600 s at the latest. Do not let the
    // transport's generic 10 s timeout abandon a longer scientific run.
    const call = [pluginId, name, args];
    const answer = ["run", "export_table_csv", "preview_table", "import_table"].includes(name)
      ? await this.transport.request("app-plugins", "invokePluginIntent", call,
        name === "run" ? 615_000 : 120_000)
      : await this.transport.request("app-plugins", "invokePluginIntent", call);
    if (answer && typeof answer === "object" && "ok" in answer && answer.ok === true) return answer;
    if (answer && typeof answer === "object" && "error" in answer && typeof answer.error === "string") {
      throw new Error(answer.error);
    }
    throw new Error("Check this pack’s grant in Settings and the notification banner.");
  }

  async createScientificTableSource(packTitle: string, targetId: string): Promise<string> {
    const target = this.scene.nodes.find((node) => node.id === targetId);
    if (!target) throw new Error("The target workbench is no longer in this graph.");
    // Create upstream: launching with the target selected would make the reverse edge.
    const id = await this.transport.request("app-plugins", "executePlugin", [packTitle, null, target.x - 460, target.y]);
    if (typeof id !== "string" || !id) throw new Error("Source creation was not confirmed. Check the graph and pack grant.");
    return id;
  }

  async connectScientificSource(sourceId: string, targetId: string): Promise<void> {
    const id = await this.transport.request("scene", "connectNodes", [sourceId, targetId]);
    if (typeof id !== "string" || !id) throw new Error("The connection was not confirmed. Check the graph and retry.");
  }

  async scientificTableIntent(pluginId: string, action: "preview_table" | "import_table" | "table_column",
    args: Record<string, unknown>): Promise<Record<string, unknown>> {
    return this.scientificIntent(pluginId, action, args);
  }

  async configureScientificRunner(pluginId: string, nodeId: string, operationId: string,
    inputs: Record<string, unknown>, sources: Sources, expectedRun?: string,
    uncertaintyMethod: "auto" | "gum" | "monte_carlo" = "auto"): Promise<void> {
    await this.scientificIntent(pluginId, "configure_runner", {
      ...(uncertaintyMethod !== "auto" && { uncertainty_method: uncertaintyMethod }),
      node_id: nodeId, operation_id: operationId, inputs, sources, ...(expectedRun && { expected_run: expectedRun }),
    });
  }

  async runScientificOperation(pluginId: string, nodeId: string, operationId: string,
    inputs: Record<string, unknown>, sources: Sources, expectedRun?: string,
    uncertaintyMethod: "auto" | "gum" | "monte_carlo" = "auto", attemptId?: string): Promise<void> {
    const args = {
      node_id: nodeId, operation_id: operationId, inputs, sources, ...(expectedRun && { expected_run: expectedRun }),
      ...(uncertaintyMethod !== "auto" && { uncertainty_method: uncertaintyMethod }),
    };
    if (!attemptId) {
      await this.scientificIntent(pluginId, "run", args);
      return;
    }
    const session = this.scientificEditors.get(nodeId);
    const setPhase = (phase: SubmissionPhase) => session?.setSubmissionPhase(attemptId, phase);
    try {
      await this.followScientificAttempt(pluginId, operationId, args, attemptId, setPhase,
        () => !session || this.scientificEditors.get(nodeId) === session);
    } finally {
      setPhase("finished");
    }
  }

  private async followScientificAttempt(pluginId: string, operationId: string,
    args: { node_id: string }, attemptId: string, setPhase: (phase: SubmissionPhase) => void,
    isCurrentSession: () => boolean): Promise<void> {
    const identity = { node_id: args.node_id, attempt_id: attemptId };
    const uncertain = (error: unknown) => error instanceof WsTimeoutError || error instanceof WsUnavailableError;
    // Only the first call can launch work. After an ambiguous acknowledgement,
    // query the exact attempt; never replay a calculation on reconnect.
    let reply: unknown;
    try { reply = await this.scientificIntent(pluginId, "start_attempt", { ...args, ...identity }); }
    catch (error) { if (!uncertain(error)) throw error; setPhase("checking"); }
    const deadline = Date.now() + 615_000;
    for (;;) {
      if (reply !== undefined) {
        const attempt = (reply as { attempt?: unknown }).attempt;
        if (attempt === null) throw new Error("This attempt is no longer available. Review the last successful result before running again.");
        if (!isScienceAttempt(attempt) || attempt.attemptId !== attemptId || attempt.operationId !== operationId)
          throw new Error("The calculation status did not match the submitted attempt.");
        if (attempt.status === "succeeded") return;
        if (attempt.status === "cancelled" || attempt.status === "failed")
          throw new Error(attempt.error ?? "The calculation did not finish.");
        setPhase("running");
      }
      if (Date.now() >= deadline)
        throw new Error("The attempt could not be confirmed. Reconnect and review its status before running again.");
      await new Promise((resolve) => setTimeout(resolve, 500));
      if (!isCurrentSession()) throw new Error("This workbench was closed or its plugin was disabled.");
      try { reply = await this.scientificIntent(pluginId, "status_attempt", identity); }
      catch (error) {
        if (!uncertain(error)) throw error;
        setPhase("checking");
        reply = undefined;
      }
    }
  }

  async cancelScientificOperation(pluginId: string, nodeId: string, operationId: string, attemptId?: string): Promise<void> {
    if (attemptId) {
      await this.scientificIntent(pluginId, "cancel_attempt", { node_id: nodeId, attempt_id: attemptId });
    } else {
      await this.scientificIntent(pluginId, "cancel", { node_id: nodeId, operation_id: operationId });
    }
  }

  async exportScientificResult(pluginId: string, nodeId: string, expectedRun?: string): Promise<string> {
    const answer = await this.scientificIntent(pluginId, "export_result", {
      node_id: nodeId, ...(expectedRun && { expected_run: expectedRun }),
    });
    if (!("json" in answer) || typeof answer.json !== "string") throw new Error("The result export could not be read.");
    return answer.json;
  }

  /** Methods must come from a server-verified saved result, not the SPA's wire JSON. */
  async exportScientificMethods(pluginId: string, nodeId: string, expectedRun?: string): Promise<string> {
    const answer = await this.scientificIntent(pluginId, "export_methods", {
      node_id: nodeId, ...(expectedRun && { expected_run: expectedRun }),
    });
    if (!("markdown" in answer) || typeof answer.markdown !== "string")
      throw new Error("The methods export could not be read.");
    return answer.markdown;
  }

  /** Workspace-wide snapshot: the scene checks every enabled pack and receipt. */
  async exportWorkspaceMethods(): Promise<string> {
    const answer: unknown = await this.transport.request("scene", "exportScientificWorkspaceMethods", []);
    if (typeof answer !== "string" || !answer.startsWith("# Graphlink workspace"))
      throw new Error("The workspace methods export could not be read.");
    return answer;
  }

  /** Download every row without putting a large dataset on the scene wire. */
  async exportScientificTableCsv(pluginId: string, nodeId: string,
    tableSource: "result" | "import", expectedRun?: string): Promise<Blob> {
    const chunks: ArrayBuffer[] = [];
    let offset = 0;
    let expectedTotal: number | undefined;
    for (;;) {
      const answer = await this.scientificIntent(pluginId, "export_table_csv", {
        node_id: nodeId, table_source: tableSource, offset,
        ...(expectedRun && { expected_run: expectedRun }),
      }) as Record<string, unknown>;
      if (typeof answer.chunk !== "string" || typeof answer.nextOffset !== "number"
          || typeof answer.totalBytes !== "number" || typeof answer.done !== "boolean"
          || !Number.isSafeInteger(answer.nextOffset) || !Number.isSafeInteger(answer.totalBytes)
          || answer.totalBytes < 1 || answer.nextOffset <= offset
          || answer.nextOffset > answer.totalBytes
          || (expectedTotal !== undefined && answer.totalBytes !== expectedTotal)) {
        throw new Error("The CSV export returned an invalid page.");
      }
      let bytes: Uint8Array;
      try {
        bytes = Uint8Array.from(atob(answer.chunk), (char) => char.charCodeAt(0));
      } catch {
        throw new Error("The CSV export returned invalid encoded bytes.");
      }
      if (offset + bytes.byteLength !== answer.nextOffset
          || (answer.done && answer.nextOffset !== answer.totalBytes)
          || (!answer.done && answer.nextOffset === answer.totalBytes)) {
        throw new Error("The CSV export returned an incomplete page.");
      }
      // BlobPart requires ArrayBuffer rather than a possibly shared typed-array buffer.
      const copy = new Uint8Array(bytes.byteLength);
      copy.set(bytes);
      chunks.push(copy.buffer);
      offset = answer.nextOffset;
      expectedTotal = answer.totalBytes;
      if (answer.done) return new Blob(chunks, { type: "text/csv;charset=utf-8" });
    }
  }

  addTable(): void {
    const { x, y } = this.getSpawnPoint();
    this.transport.fireIntent("scene", "addTable", [x, y, "Team,Hours\nDesign,2\nEngineering,4\nDesign,3"]);
  }

  setTableCsv(sourceId: string, csv: string, expectedContent: string) {
    return this.transport.request("scene", "setTableCsv", [sourceId, csv, expectedContent]);
  }

  addTableOutput(sourceId: string, kind: TableOutputKind, groupColumn: string, valueColumn: string) {
    return this.transport.request("scene", "addTableOutput", [sourceId, kind, groupColumn, valueColumn]);
  }

  runTableOutput(targetId: string) {
    return this.transport.request("scene", "runTableOutput", [targetId]);
  }

  getTableOutputHistory(targetId: string) {
    return this.transport.request("scene", "getTableOutputHistory", [targetId]);
  }

  getTableContributors(targetId: string, group: string, offset: number) {
    return this.transport.request("scene", "getTableContributors", [targetId, group, offset]);
  }

  restoreTableOutput(targetId: string, revisionToken: string) {
    return this.transport.request("scene", "restoreTableOutput", [targetId, revisionToken]);
  }

  setNoteContent(
    nodeId: string, content: string, expectedContent?: string,
    onSettled?: (success: boolean) => void,
  ): void {
    if (expectedContent === undefined) {
      this.transport.fireIntent("scene", "setNoteContent", [nodeId, content], undefined, true);
      return;
    }
    // A guarded editor write (#1144): never queued while offline - the
    // editor keeps the draft on any refusal, like setArtifactContent.
    this.transport.fireIntent(
      "scene", "setNoteContent", [nodeId, content, expectedContent],
      undefined, false, undefined, onSettled,
    );
  }

  bindNoteTextInput(sourceId: string, targetId: string, operation: SceneNodeRow["textInputOperation"] = "copy"): void {
    this.transport.fireIntent("scene", "bindNoteTextInput", [sourceId, targetId, operation]);
  }

  runNoteTextInput(targetId: string, onSettled?: (success: boolean) => void): void {
    this.transport.fireIntent("scene", "runNoteTextInput", [targetId], undefined, false, undefined, onSettled);
  }

  unbindNoteTextInput(targetId: string): void {
    this.transport.fireIntent("scene", "unbindNoteTextInput", [targetId]);
  }

  createFrame(itemIds: string[]): void {
    this.transport.fireIntent("scene", "createFrame", [itemIds]);
  }

  createContainer(itemIds: string[]): void {
    this.transport.fireIntent("scene", "createContainer", [itemIds]);
  }

  // ADR-002 Workstream 1 ("Compare Branches") - same fire-and-forget shape
  // as createFrame/createContainer above: the frontend already gathered
  // React Flow's own multi-selection (App.tsx's GlobalShortcuts), the
  // backend validates/does the work, and the resulting note arrives
  // through the next scene snapshot like any other mutation.
  compareBranches(nodeIds: string[]): void {
    this.transport.fireIntent("scene", "compareBranches", [nodeIds]);
  }

  // ADR-002 Workstream 1 ("Branch status and lifecycle") - three plain
  // fire-and-forget setters, same posture as setGroupLabel/setGroupColor
  // below: the backend validates/does the work, and the new value arrives
  // through the next scene snapshot like any other mutation.
  setBranchStatus(nodeId: string, status: string): void {
    this.transport.fireIntent("scene", "setBranchStatus", [nodeId, status], undefined, true);
  }

  setFinalDeliverable(nodeId: string, isFinal: boolean): void {
    this.transport.fireIntent("scene", "setFinalDeliverable", [nodeId, isFinal], undefined, true);
  }

  collapseBranch(nodeId: string, collapsed: boolean): void {
    this.transport.fireIntent("scene", "collapseBranch", [nodeId, collapsed], undefined, true);
  }

  // Shared setter for frame/container header-note/title text (backend/
  // canvas.py's set_group_label) - reused verbatim for both kinds, same
  // posture as setGroupColor below.
  setGroupLabel(nodeId: string, text: string): void {
    this.transport.fireIntent("scene", "setGroupLabel", [nodeId, text], undefined, true);
  }

  // Shared color setter for note/frame/container kinds. Either argument may
  // be null to clear that half back to "derive from default" - the caller
  // (GroupColorPicker's "Reset to Default" item) passes (null, null) for a
  // full reset, or one real hex + null for a single-half set.
  setGroupColor(nodeId: string, color: string | null, headerColor: string | null): void {
    this.transport.fireIntent("scene", "setGroupColor", [nodeId, color, headerColor], undefined, true);
  }

  // ADR-003 stage 3.6: deliberately NOT queueable, unlike the set*/resize*
  // neighbours here. The backend handler flips (`is_locked = not is_locked`,
  // groups.py) rather than setting an explicit value, so it is not
  // idempotent - and fireIntent re-queues an intent that was genuinely in
  // flight when the socket died, a case where the server may well have
  // APPLIED it already and only the reply was lost. Replaying then toggles a
  // SECOND time and silently reverts the user's action. Same reasoning for
  // toggleGroupCollapsed and toggleChartAspectLock.
  toggleFrameLock(nodeId: string): void {
    this.transport.fireIntent("scene", "toggleFrameLock", [nodeId]);
  }

  toggleGroupCollapsed(nodeId: string): void {
    this.transport.fireIntent("scene", "toggleGroupCollapsed", [nodeId]);
  }

  resizeFrame(nodeId: string, width: number, height: number): void {
    this.transport.fireIntent("scene", "resizeFrame", [nodeId, width, height], undefined, true);
  }

  fitFrameToContent(nodeId: string): void {
    this.transport.fireIntent("scene", "fitFrameToContent", [nodeId], undefined, true);
  }

  ungroup(nodeId: string): void {
    this.transport.fireIntent("scene", "ungroup", [nodeId]);
  }

  // ADR-018 stage 18.3: the model-override pin. Idempotent (setting/
  // clearing the same value twice is safe), same queueable posture as
  // setGroupColor above.
  setModelOverride(nodeId: string, provider: string, modelId: string): void {
    this.transport.fireIntent("scene", "setModelOverride", [nodeId, provider, modelId], undefined, true);
  }

  clearModelOverride(nodeId: string): void {
    this.transport.fireIntent("scene", "clearModelOverride", [nodeId], undefined, true);
  }

  /** Navigate to the existing provider's per-task model setting. */
  openModelTaskSettings(section: string): void {
    this.transport.fireIntent("app-settings", "setActiveSection", [section], undefined, true);
  }

  // -- R6.2: Chart node -----------------------------------------------------
  //
  // Mirrors backend/canvas.py's register_canvas() intent names/argument order
  // 1:1, same convention as every scene intent above. generateChart returns
  // the new chart node's id server-side (or null + a notification on invalid
  // parent/chartType), but - same posture as every other addXNode-style
  // method above (addChatNode, addNote, createFrame, ...) - this stays a
  // plain fire-and-forget intent() call, not request(): the new node arrives
  // through the next scene snapshot, and nothing on the frontend needs the id
  // synchronously (ChatNodeView's Generate Chart submenu just fires-and-
  // forgets, same as its own onGenerateImage).

  generateChart(parentNodeId: string, chartType: string, expectedScienceReceipt?: string): void {
    const args = expectedScienceReceipt ? [parentNodeId, chartType, { expectedScienceReceipt }] : [parentNodeId, chartType];
    this.transport.fireIntent("scene", "generateChart", args);
  }

  // R8a: the Key Takeaway / Explainer Note agents, restored from the deleted
  // Qt app (their menu items had been disabled stubs blaming a missing agent
  // layer that had in fact shipped in R4). Both take only the source chat
  // node's id - the backend reads its own .content, exactly like
  // generateImage - and the resulting note arrives on the next scene
  // snapshot, so neither needs the new node id back here.
  generateKeyTakeaway(sourceNodeId: string): void {
    this.transport.fireIntent("scene", "generateKeyTakeaway", [sourceNodeId]);
  }

  generateExplainerNote(sourceNodeId: string): void {
    this.transport.fireIntent("scene", "generateExplainerNote", [sourceNodeId]);
  }

  resizeChart(nodeId: string, width: number, height: number): void {
    this.transport.fireIntent("scene", "resizeChart", [nodeId, width, height], undefined, true);
  }

  // Not queueable - flips rather than sets; see toggleFrameLock's own comment.
  toggleChartAspectLock(nodeId: string): void {
    this.transport.fireIntent("scene", "toggleChartAspectLock", [nodeId]);
  }

  // -- R6.3: Scene-level serialization gaps ---------------------------------
  //
  // Mirrors backend/canvas.py's register_canvas() intent names/argument order
  // 1:1, same convention as every scene intent above. These three back the
  // legacy session serializer's own view_state/HTML splitter_state/chat
  // scroll_value fields - not because anything reads them back INTO this
  // increment's UI yet, but because R6.4 (session LOAD) and R6.5 (session
  // SAVE) need somewhere real on the document/node model to persist and
  // restore them; without these, a value present in an old chats.db row (or
  // one a user sets by panning/zooming/dragging/scrolling in this session)
  // would have nowhere to land. Fire-and-forget, same posture as every other
  // plain setter intent above (setChatCollapsed, resizeChart, ...) - no reply
  // needed, the next scene snapshot is enough if the value round-trips
  // through it at all.

  setViewState(zoomFactor: number, scrollX: number, scrollY: number): void {
    this.transport.fireIntent("scene", "setViewState", [zoomFactor, scrollX, scrollY], undefined, true);
  }

  setHtmlSplitterState(nodeId: string, value: number): void {
    this.transport.fireIntent("scene", "setHtmlSplitterState", [nodeId, value], undefined, true);
  }

  // The HTML node's edited source - unlike the view-state setters around it,
  // real document content (an undoable command server-side, like
  // setNoteContent). Same fire-and-forget, queueable posture as
  // setNoteContent: a last-write-wins text field, so the offline queue may
  // hold it across a reconnect.
  setHtmlContent(nodeId: string, content: string): void {
    this.transport.fireIntent("scene", "setHtmlContent", [nodeId, content], undefined, true);
  }

  setChatScrollValue(nodeId: string, value: number): void {
    this.transport.fireIntent("scene", "setChatScrollValue", [nodeId, value], undefined, true);
  }

  // Grid intents ride the grid-control topic; font intents ride scene - both
  // keep the legacy bridges' @Slot names 1:1 (backend/canvas.py contract).
  setGridSize(size: number): void {
    this.transport.fireIntent("grid-control", "setGridSize", [size], undefined, true);
  }

  setGridOpacityPercent(percent: number): void {
    this.transport.fireIntent("grid-control", "setGridOpacityPercent", [percent], undefined, true);
  }

  setGridStyle(style: string): void {
    this.transport.fireIntent("grid-control", "setGridStyle", [style], undefined, true);
  }

  setGridColor(hex: string): void {
    this.transport.fireIntent("grid-control", "setGridColor", [hex], undefined, true);
  }

  setFontFamily(family: string): void {
    this.transport.fireIntent("scene", "setFontFamily", [family], undefined, true);
  }

  setFontSize(sizePt: number): void {
    this.transport.fireIntent("scene", "setFontSize", [sizePt], undefined, true);
  }

  setFontColor(hex: string): void {
    this.transport.fireIntent("scene", "setFontColor", [hex], undefined, true);
  }

  // Rides the notification topic, not scene - same "this store already
  // spans more than one topic" precedent as the grid-control intents above.
  // Document View's empty-content guard (SceneCanvas.tsx's toFlowNodes) is
  // the first caller: a genuinely frontend-only condition (the node's own
  // already-synced content is blank) that still needs the app's one shared
  // notification banner, which is server-authoritative state - see
  // backend/notifications.py's showInfo intent for why this exists instead
  // of a second, parallel client-local notification UI.
  showInfoNotification(message: string): void {
    this.transport.fireIntent("notification", "showInfo", [message]);
  }
}


