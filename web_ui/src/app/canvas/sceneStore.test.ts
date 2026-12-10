import { describe, expect, it, vi } from "vitest";
import { SceneStore, initialSceneState } from "./sceneStore";
import type { ScenePatch, WsTransport } from "../../lib/ws/transport";
import type { BridgeRejection } from "../../lib/bridge-core/islandState";

type StateListener = (payload: Record<string, unknown>) => void;
type PatchListener = (patch: ScenePatch) => void;
type VersionRejectionListener = (rejection: BridgeRejection | null) => void;

describe("Workspace preview selection and list-root validation", () => {
  it("forwards the displayed root with reads so revocations cannot switch content", async () => {
    const { transport, requestResults, requests } = makeFakeTransport();
    const store = new SceneStore(transport);
    requestResults.push({ path: "notes.md", content: "# from project", truncated: false });
    await expect(store.readHarnessWorkspaceFile("agent-1", "notes.md", "/project"))
      .resolves.toMatchObject({ content: "# from project" });
    expect(requests).toContainEqual({
      topic: "harness", intent: "readWorkspaceFile", args: ["agent-1", "notes.md", "/project"],
    });
  });

  it("invalidates earlier previews when a newer request or close occurs", () => {
    const store = new SceneStore(makeFakeTransport().transport);
    const first = store.beginWorkspacePreview();
    const second = store.beginWorkspacePreview();
    expect(store.isCurrentWorkspacePreview(first)).toBe(false);
    expect(store.isCurrentWorkspacePreview(second)).toBe(true);
    store.cancelWorkspacePreview();
    expect(store.isCurrentWorkspacePreview(second)).toBe(false);
  });
});

describe("chat Knowledge Library intent forwarding", () => {
  it("sends explicit true/false setters without opting into offline replay", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setChatIndexIntoKnowledge("chat-1", true);
    store.setChatIndexIntoKnowledge("chat-1", false);
    expect(intents).toEqual([
      { topic: "scene", intent: "setChatIndexIntoKnowledge", args: ["chat-1", true] },
      { topic: "scene", intent: "setChatIndexIntoKnowledge", args: ["chat-1", false] },
    ]);
    expect(transport.fireIntent).toHaveBeenNthCalledWith(
      1, "scene", "setChatIndexIntoKnowledge", ["chat-1", true], undefined, false,
    );
    expect(transport.fireIntent).toHaveBeenNthCalledWith(
      2, "scene", "setChatIndexIntoKnowledge", ["chat-1", false], undefined, false,
    );
  });
});

describe("Agent settings intent forwarding", () => {
  it("sends the shell preference without starting or cancelling a task", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setHarnessShell("agent-1", "git-bash");
    store.removeHarnessShellAllowRule("agent-1", "bash\tgit status");
    expect(intents).toEqual([
      { topic: "harness", intent: "setShell", args: ["agent-1", "git-bash"] },
      { topic: "harness", intent: "removeShellAllowRule", args: ["agent-1", "bash\tgit status"] },
    ]);
  });
});

describe("Composer workspace-agent dispatch", () => {
  it("passes the selected harness node id and only succeeds with a real node reply", async () => {
    const { transport, listeners, requestResults, requests } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.connect();
    const node = validScenePayload().nodes[0];
    listeners.get("scene")?.(validScenePayload({
      nodes: [{ ...node, id: "agent-1", kind: "harness" }],
    }));
    store.setSelectedNodeId("agent-1");
    requestResults.push("agent-1");

    await expect(store.sendComposerAgentMessage("Inspect the files")).resolves.toBe(true);
    expect(requests).toContainEqual({
      topic: "harness", intent: "composerSend", args: ["Inspect the files", "agent-1"],
    });
  });

  it("routes non-agent and stale selection to a new node, and reports rejection", async () => {
    const { transport, listeners, requestResults, requests } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.connect();
    listeners.get("scene")?.(validScenePayload());
    store.setSelectedNodeId("n0"); // existing but not a harness node
    requestResults.push("new-agent");

    await expect(store.sendComposerAgentMessage("Work on this", "isolated")).resolves.toBe(true);
    expect(requests[0]).toEqual({
      topic: "harness", intent: "composerSend", args: ["Work on this", null, "isolated"],
    });

    store.setSelectedNodeId("deleted");
    requestResults.push(null);
    await expect(store.sendComposerAgentMessage("Try again")).resolves.toBe(false);
    expect(requests[1]).toEqual({
      topic: "harness", intent: "composerSend", args: ["Try again", null, "host"],
    });
  });
});

describe("Agent-card follow-up admission", () => {
  it("requests the backend run claim and reports rejection rather than firing and forgetting", async () => {
    const { transport, requests, intents, requestResults } = makeFakeTransport();
    const store = new SceneStore(transport);
    requestResults.push("run-accepted", null, 0);

    await expect(store.sendHarnessMessage("agent-a", "first follow-up")).resolves.toBe(true);
    await expect(store.sendHarnessMessage("agent-a", "busy with agent b")).resolves.toBe(false);
    await expect(store.sendHarnessMessage("agent-a", "invalid reply")).resolves.toBe(false);
    expect(requests).toEqual([
      { topic: "harness", intent: "send", args: ["agent-a", "first follow-up", true, expect.stringMatching(/^send-[a-f0-9]{32}$/)] },
      { topic: "harness", intent: "send", args: ["agent-a", "busy with agent b", true, expect.stringMatching(/^send-[a-f0-9]{32}$/)] },
      { topic: "harness", intent: "send", args: ["agent-a", "invalid reply", true, expect.stringMatching(/^send-[a-f0-9]{32}$/)] },
    ]);
    expect(intents).toEqual([]);
  });

  it("releases an operation key after an explicit backend refusal", async () => {
    const { transport, requestResults, requests } = makeFakeTransport();
    const store = new SceneStore(transport);
    requestResults.push(null, "accepted-on-retry");
    await expect(store.sendHarnessMessage("agent-a", "follow up")).resolves.toBe(false);
    await expect(store.sendHarnessMessage("agent-a", "follow up")).resolves.toBe(true);
    expect(requests).toHaveLength(2);
    expect(requests[0].args[3]).not.toBe(requests[1].args[3]);
  });

  it("retries a lost acknowledgment with the same key after the accepted run finishes", async () => {
    const { transport, requestImpl } = makeFakeTransport();
    const store = new SceneStore(transport);
    const receipts = new Map<string, string>();
    const executed: string[] = [];
    let dropAcknowledgment = true;
    requestImpl.mockImplementation((_topic, _intent, args) => {
      const [nodeId, text, _grants, operationId] = args as [string, string, boolean, string];
      const previous = receipts.get(operationId);
      if (!previous) {
        const runId = `run-${executed.length + 1}`;
        receipts.set(operationId, runId);
        executed.push(`${nodeId}:${text}`);
      }
      if (dropAcknowledgment) {
        dropAcknowledgment = false; // fake backend accepted, but WS reply vanished
        return Promise.reject(new Error("ack lost after run claim"));
      }
      return Promise.resolve(receipts.get(operationId));
    });

    await expect(store.sendHarnessMessage("agent-a", "write one file")).rejects.toThrow("ack lost");
    // The simulated run has already finished; a retry must NOT claim run-2.
    await expect(store.sendHarnessMessage("agent-a", "write one file")).resolves.toBe(true);
    expect(executed).toEqual(["agent-a:write one file"]);
    expect(requestImpl.mock.calls[0][2]![3]).toBe(requestImpl.mock.calls[1][2]![3]);

    // After the acknowledged run, an intentional new follow-up has a new key.
    await expect(store.sendHarnessMessage("agent-a", "write one file")).resolves.toBe(true);
    expect(executed).toHaveLength(2);
    expect(requestImpl.mock.calls[2][2]![3]).not.toBe(requestImpl.mock.calls[1][2]![3]);
  });

  it("propagates transport failure so the Agent card can preserve the draft", async () => {
    const { transport, requestImpl } = makeFakeTransport();
    requestImpl.mockRejectedValueOnce(new Error("socket closed"));
    const store = new SceneStore(transport);
    await expect(store.sendHarnessMessage("agent-a", "retry later")).rejects.toThrow("socket closed");
  });
});

describe("Builder approval identity forwarding", () => {
  it("sends a decision for one prompt and checks the server acknowledgment", async () => {
    const { transport, requests, requestResults } = makeFakeTransport();
    const store = new SceneStore(transport);
    requestResults.push(true, false);
    await expect(store.approveBuilderTool("build", "first")).resolves.toBe(true);
    await expect(store.denyBuilderTool("build", "second")).resolves.toBe(false);
    expect(requests).toEqual([
      { topic: "builder", intent: "approveTool", args: ["build", "first"] },
      { topic: "builder", intent: "denyTool", args: ["build", "second"] },
    ]);
  });
});

describe("Python approval identity forwarding", () => {
  it("forwards the displayed identity while preserving unrelated approval shapes", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.approveHarnessTool("run", "python-first");
    store.denyHarnessTool("run", "python-second");
    store.approveHarnessTool("other-run");
    store.approveHarnessToolForSession("shell-run", "shell-approval-1");
    expect(intents).toEqual([
      { topic: "harness", intent: "approveTool", args: ["run", "python-first"] },
      { topic: "harness", intent: "denyTool", args: ["run", "python-second"] },
      { topic: "harness", intent: "approveTool", args: ["other-run"] },
      { topic: "harness", intent: "approveToolForSession", args: ["shell-run", "shell-approval-1"] },
    ]);
  });
});

// REVIEW-FIX: fireIntent's optional 7th arg (onSettled) is now read by
// sendMessage (see sceneStore.ts's own comment on that call site) to defer
// clearing the staged reply/synthesize target until the request has
// actually settled, rather than synchronously before it's even sent.
// Defaulting to a synchronous onSettled(true) here keeps every existing
// `expect(intents/state).toEqual(...)` assertion in this file working
// unchanged - they all still observe the post-clear state immediately after
// calling the store method, exactly as before. A test that specifically
// needs to exercise the "not yet settled" or "settled as a failure" window
// (see the reply-target tests below) opts out via
// `{ autoSettleFireIntent: false }` and drives the captured
// `fireIntentSettlers` callbacks itself.
function makeFakeTransport(opts: { autoSettleFireIntent?: boolean } = {}) {
  const autoSettleFireIntent = opts.autoSettleFireIntent ?? true;
  const fireIntentSettlers: Array<(succeeded: boolean) => void> = [];
  const listeners = new Map<string, StateListener>();
  const patchListeners = new Map<string, PatchListener>();
  // ADR-003 stage 3.5: mirrors the real WsTransport's own map - kept
  // separate so a test can fire a rejection independently of the
  // state/patch listeners above, exactly like patchListeners already does
  // relative to listeners.
  const versionRejectionListeners = new Map<string, VersionRejectionListener>();
  const blockedTopics = new Set<string>();
  const resubscribes: string[] = [];
  const intents: Array<{ topic: string; intent: string; args: unknown[] }> = [];
  const requests: Array<{ topic: string; intent: string; args: unknown[] }> = [];
  // A queue rather than mockResolvedValueOnce: the latter REPLACES the
  // implementation for that call (skipping the requests.push below
  // entirely), which would make every request-based intent look
  // unsent. Shifting a pre-loaded result here keeps both the recorded call
  // AND a controllable resolved value.
  const requestResults: unknown[] = [];
  const requestImpl = vi.fn((topic: string, intent: string, args: unknown[] = []) => {
    requests.push({ topic, intent, args });
    return Promise.resolve(requestResults.length > 0 ? requestResults.shift() : undefined);
  });
  const transport = {
    subscribe: vi.fn((topic: string, listener: StateListener) => {
      listeners.set(topic, listener);
      return () => listeners.delete(topic);
    }),
    intent: vi.fn((topic: string, intent: string, args: unknown[] = []) => {
      intents.push({ topic, intent, args });
    }),
    // ADR-003 stage 3.1: SceneStore's own mutating intent call sites now go
    // through fireIntent, not the bare intent() above - recorded into the
    // SAME `intents` array (real WsTransport.fireIntent's own id-tracking/
    // error-recovery path is exercised by transport.test.ts, not re-tested
    // at every one of this file's call sites) so none of this file's many
    // existing `expect(intents).toEqual([...])` assertions needed to change.
    fireIntent: vi.fn(
      (
        topic: string,
        intent: string,
        args: unknown[] = [],
        _timeoutMs?: number,
        _queueable?: boolean,
        _offlineCoalesceKey?: unknown,
        onSettled?: (succeeded: boolean) => void,
      ) => {
        intents.push({ topic, intent, args });
        if (!onSettled) return;
        if (autoSettleFireIntent) onSettled(true);
        else fireIntentSettlers.push(onSettled);
      },
    ),
    request: requestImpl,
    // ADR-003 stage 3.4: the scene topic's delta channel. Kept in its own
    // map (mirroring the real WsTransport's own parallel registry) so a
    // test can drive patches and snapshots independently, which is exactly
    // what the baseRevision-gap cases below need.
    subscribePatch: vi.fn((topic: string, listener: PatchListener) => {
      patchListeners.set(topic, listener);
      return () => patchListeners.delete(topic);
    }),
    resubscribe: vi.fn((topic: string) => {
      resubscribes.push(topic);
    }),
    // ADR-003 stage 3.5: matches the real transport's contract - fires
    // immediately with the current (here, always-starts-null) state on
    // subscribe, same as subscribe()'s own StateListener does not but
    // onStatus already does; see WsTransport.onVersionRejection's own doc.
    onVersionRejection: vi.fn((topic: string, listener: VersionRejectionListener) => {
      versionRejectionListeners.set(topic, listener);
      listener(null);
      return () => versionRejectionListeners.delete(topic);
    }),
    // ADR-003 stage 3.5 review-fix: connect() calls this unconditionally
    // (updateSceneBlockedState) - recorded so a test can assert on it.
    setTopicBlocked: vi.fn((topic: string, blocked: boolean) => {
      if (blocked) blockedTopics.add(topic);
      else blockedTopics.delete(topic);
    }),
  } as unknown as WsTransport;
  return {
    transport,
    listeners,
    patchListeners,
    versionRejectionListeners,
    blockedTopics,
    resubscribes,
    intents,
    requests,
    requestImpl,
    requestResults,
    fireIntentSettlers,
  };
}

function validScenePayload(overrides: Record<string, unknown> = {}) {
  return {
    // ADR-003 stage 3.5: matches the real backend registration
    // (backend/canvas.py's register_topic("scene", ..., schema_version=2,
    // min_compatible=2)) - this file's fake transport bypasses
    // WsTransport.handleMessage entirely (see makeFakeTransport above), so
    // nothing here actually enforces version compatibility, but keeping the
    // fixture honest matters for anyone reading it as "what scene actually
    // looks like on the wire". One exception, on purpose: the node below is
    // written out WHOLE, as the store holds it. On the wire rows are sparse
    // (fields at their default left out) - see the SPARSE snapshot test.
    schemaVersion: 2,
    minCompatibleSchemaVersion: 2,
    revision: 3,
    nodes: [
      {
        id: "n0",
        x: 1,
        y: 2,
        title: "A",
        kind: "placeholder",
        content: "",
        isUser: false,
        versionCount: 0,
        versionIndex: 0,
        isCollapsed: false,
        code: "",
        language: "",
        attachmentKind: "",
        filePath: "",
        mimeType: "",
        previewLabel: "",
        isDocked: false,
        imageAssetId: "",
        history: [],
        researchStage: "",
        researchCompleted: 0,
        researchTotal: 0,
        researchError: "",
        researchRetainToKnowledge: false,
        artifactContent: "", artifactError: "",
        gitlinkRepo: "",
        gitlinkBranch: "",
        gitlinkScopeMode: "selected",
        gitlinkLocalRoot: "",
        gitlinkRepoFilePaths: [],
        gitlinkSelectedPaths: [],
        gitlinkTaskPrompt: "",
        gitlinkContextStats: {},
        gitlinkContextSummary: "",
        gitlinkContextVersion: 0,
        gitlinkProposalMarkdown: "",
        gitlinkPendingChanges: [],
        gitlinkPreviewText: "",
        gitlinkChangeState: "",
        gitlinkError: "",
        codeReviewPrUrl: "",
        codeReviewRepo: "",
        codeReviewPrNumber: 0,
        codeReviewPrTitle: "",
        codeReviewPrState: "",
        codeReviewPrHtmlUrl: "",
        codeReviewBaseRef: "",
        codeReviewHeadRef: "",
        codeReviewAdditions: 0,
        codeReviewDeletions: 0,
        codeReviewChangedFiles: 0,
        codeReviewFiles: [],
        codeReviewFilesTruncated: false,
        codeReviewDiffTruncated: false,
        codeReviewDiffChars: 0,
        codeReviewDiffVersion: 0,
        codeReviewWalkthrough: [],
        codeReviewFindings: [],
        codeReviewErrors: [],
        codeReviewDismissedIds: [],
        codeReviewTitle: "",
        codeReviewOverview: "",
        codeReviewConfidence: "",
        codeReviewScores: {},
        codeReviewQualityScore: 0,
        codeReviewVerdict: "none",
        codeReviewRisk: "",
        codeReviewQualitySummary: "",
        codeReviewQa: [],
        codeReviewState: "draft",
        codeReviewError: "",
        codeSandboxRequirements: "",
        codeSandboxApprovalRequirements: "",
        codeSandboxApprovalAllowSourceBuilds: false,
        codeSandboxApprovalIsRepair: false,
        codeSandboxPrompt: "",
        codeSandboxCode: "",
        codeSandboxOutput: "",
        codeSandboxAnalysis: "",
        codeSandboxAwaitingApproval: false,
        codeSandboxError: "",
        // ADR-003 stage 3.3 (C9)
        isBranchSynthesis: false,
        synthesisInstructions: "",
        branchStatus: "active",
        staleness: "current",
        // ADR-006 stage 6.4
        responseIncomplete: false,
        isFinalDeliverable: false,
        isSystemPrompt: false,
        isSummaryNote: false,
        isBranchComparison: false,
        itemIds: [],
        isLocked: true,
        chartType: "",
        chartData: {},
        chartError: "",
        chartWidth: 680.0,
        chartHeight: 500.0,
        chartAspectLocked: true,
        chartSourceNodeId: "",
        chatScrollValue: 0.0,
        // ADR-007 stage 7.4
        toolCalls: [],
        // ADR-018 stage 18.3
        overrideProvider: "",
        overrideModelId: "",
        // ADR-017 stage 17.5
        indexIntoKnowledge: false,
        planGoal: "",
        planSteps: [],
        builderActivity: [],
        builderStatus: "",
        builderMode: "",
        builderRunId: "",
        builderMaxSteps: 0,
        builderMaxTokens: 0,
        builderMaxWallSeconds: 0,
        builderSpentSteps: 0,
        builderSpentTokens: 0,
        builderSpentWallSeconds: 0,
        builderAwaitingToolApproval: false,
        builderApprovalToolName: "",
        builderApprovalSummary: "",
        builderApprovalId: "",
        builderStatusDetail: "",
        harnessGoal: "",
        harnessReply: "",
        harnessStatus: "",
        harnessStatusDetail: "",
        harnessRunId: "",
        harnessActivity: [],
        harnessContextTokens: 0,
        harnessMaxContextTokens: 48000,
        harnessCompactions: 0,
        harnessWorkspacePath: "",
        harnessWorkspaceActive: "",
        harnessShellAllowRules: [],
        harnessAwaitingApproval: false,
        harnessApprovalToolName: "",
        harnessApprovalSummary: "",
        harnessApprovalId: "",
        harnessApprovalSessionOffered: false,
        harnessPlan: [],
        harnessAwaitingQuestion: false,
        harnessQuestion: "",
        harnessMaxTurns: 0,
        harnessSpentTurns: 0,
        harnessSpentTokens: 0,
        // ADR-014 stage 14.2
        pluginState: {},
      },
    ],
    edges: [],
    pins: [],
    snapToGrid: true,
    fadeConnectionsEnabled: false,
    orthogonalRouting: false,
    smartGuides: false,
    hasSavedChat: false,
    dragFactor: 0.5,
    fontFamily: "Segoe UI",
    fontSizePt: 9,
    fontColor: "#F0F0F0",
    // ADR-010 stage 10.2: the backend stamps these on every scene frame, so
    // a fixture without them is not a shape the wire ever actually produces.
    canUndo: false,
    canRedo: false,
    undoLabel: "",
    redoLabel: "",
    ...overrides,
  };
}

describe("SceneStore", () => {
  it("accepts a VALID scene snapshot and notifies subscribers", () => {
    const { transport, listeners } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.connect();
    const seen = vi.fn();
    store.subscribe(seen);

    listeners.get("scene")!(validScenePayload());
    expect(seen).toHaveBeenCalledTimes(1);
    expect(store.getScene().nodes[0].title).toBe("A");
    expect(store.getScene().dragFactor).toBe(0.5);
  });

  it("accepts a SPARSE snapshot - rows carrying only what differs from the defaults", () => {
    // What the backend actually sends (backend/domain/node_wire.py): every
    // field at its contract default is left off the row, and the generated
    // validator restores it before the store ever sees the row.
    const { transport, listeners } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.connect();

    listeners.get("scene")!(
      validScenePayload({ nodes: [{ id: "n0", x: 1, y: 2, title: "A", kind: "chat", isUser: true }] }),
    );
    const node = store.getScene().nodes[0];
    expect(node.isUser).toBe(true);
    expect(node.content).toBe("");
    expect(node.branchStatus).toBe("active");
    expect(node.pendingRequestId).toBeNull();
    expect(node.history).toEqual([]);
  });

  // ADR-003 stage 3.3 (C9) review-fix: every other test that touches
  // chartData only ever exercises the ALL-FIELDS-absent default ({}) the
  // base validScenePayload() node uses - the runtime validator's
  // checkChartDataRow/checkChartFlowRow (bridge-core/generated/scene-
  // state.ts) had never been proven against a real POPULATED chart payload,
  // including the one field shape (sankey's nested `flows` list of
  // ChartFlowRow objects) no other test anywhere touches at all.
  it("accepts a real populated sankey chart node's chartData (flows) within a scene snapshot", () => {
    const { transport, listeners } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.connect();
    const seen = vi.fn();
    store.subscribe(seen);

    const base = validScenePayload().nodes[0] as Record<string, unknown>;
    const chartNode = {
      ...base,
      id: "chart-1",
      kind: "chart",
      chartType: "sankey",
      chartData: {
        type: "sankey",
        title: "Flow",
        flows: [
          { source: "A", target: "B", value: 10 },
          { source: "B", target: "C", value: 4.5 },
        ],
      },
    };

    listeners.get("scene")!(validScenePayload({ nodes: [chartNode] }));
    expect(seen).toHaveBeenCalledTimes(1);
    expect(store.getScene().nodes[0].chartData).toEqual(chartNode.chartData);
  });

  it("accepts a real populated bar chart node's chartData (labels/values) within a scene snapshot", () => {
    const { transport, listeners } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.connect();
    const seen = vi.fn();
    store.subscribe(seen);

    const base = validScenePayload().nodes[0] as Record<string, unknown>;
    const chartNode = {
      ...base,
      id: "chart-1",
      kind: "chart",
      chartType: "bar",
      chartData: {
        type: "bar",
        title: "Revenue",
        labels: ["Q1", "Q2"],
        values: [10, 20],
        xAxis: "Quarter",
        yAxis: "Revenue",
      },
    };

    listeners.get("scene")!(validScenePayload({ nodes: [chartNode] }));
    expect(seen).toHaveBeenCalledTimes(1);
    expect(store.getScene().nodes[0].chartData).toEqual(chartNode.chartData);
  });

  it("REJECTS a scene snapshot whose sankey flow has a wrong-typed nested field", () => {
    const { transport, listeners } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.connect();
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});

    const base = validScenePayload().nodes[0] as Record<string, unknown>;
    const chartNode = {
      ...base,
      id: "chart-1",
      kind: "chart",
      chartType: "sankey",
      chartData: {
        type: "sankey",
        title: "Flow",
        flows: [{ source: "A", target: "B", value: "not-a-number" }],
      },
    };

    listeners.get("scene")!(validScenePayload({ nodes: [chartNode] }));
    expect(store.getScene()).toEqual(initialSceneState);
    expect(consoleError).toHaveBeenCalled();
    consoleError.mockRestore();
  });

  it("REJECTS a malformed snapshot and keeps the previous state", () => {
    const { transport, listeners } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.connect();
    const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});

    listeners.get("scene")!({ revision: "not-a-scene" });
    expect(store.getScene()).toEqual(initialSceneState);
    expect(consoleError).toHaveBeenCalled();
    consoleError.mockRestore();
  });

  // ADR-003 stage 3.4: the scene patch protocol. The store now receives
  // `kind:"patch"` deltas (upsertNode/removeNodes/upsertEdge/removeEdges/
  // setView/setMeta) applied ON TOP of the current scene, instead of a full
  // snapshot on every backend mutation - see SceneStore.applyScenePatch.
  describe("scene patch application (ADR-003 stage 3.4)", () => {
    function connectedStoreAtRevision3() {
      const fake = makeFakeTransport();
      const store = new SceneStore(fake.transport);
      store.connect();
      // validScenePayload() is revision 3 - every patch below must therefore
      // arrive with baseRevision 3 to be accepted.
      fake.listeners.get("scene")!(validScenePayload());
      return { ...fake, store };
    }

    it("applies an upsertNode op onto the existing scene without replacing it wholesale", () => {
      const { store, patchListeners } = connectedStoreAtRevision3();
      const existing = store.getScene().nodes[0];

      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [{ op: "upsertNode", node: { ...existing, title: "renamed" } }],
      });

      expect(store.getScene().nodes).toHaveLength(1);
      expect(store.getScene().nodes[0].title).toBe("renamed");
      expect(store.getScene().revision).toBe(4);
    });

    it("restores a sparse upsertNode row's omitted fields before storing it", () => {
      const { store, patchListeners } = connectedStoreAtRevision3();

      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [{ op: "upsertNode", node: { id: "n1", x: 5, y: 6, title: "sparse", kind: "chat", content: "hi" } }],
      });

      const node = store.getScene().nodes.find((n) => n.id === "n1")!;
      expect(node.content).toBe("hi");
      expect(node.isUser).toBe(false);
      expect(node.isLocked).toBe(true);
      expect(node.toolCalls).toEqual([]);
      expect(store.getScene().revision).toBe(4);
    });

    it("an upsert that leaves a field out resets it to its default, never keeps the old value", () => {
      // An upsert REPLACES the row. A node that finishes running arrives
      // without pendingRequestId (null is its default) - if the old value
      // survived, the node would look busy forever.
      const { store, patchListeners } = connectedStoreAtRevision3();
      const existing = store.getScene().nodes[0];
      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [{ op: "upsertNode", node: { ...existing, pendingRequestId: "req-1" } }],
      });
      expect(store.getScene().nodes[0].pendingRequestId).toBe("req-1");

      const { id, x, y, title, kind } = existing;
      patchListeners.get("scene")!({
        revision: 5,
        baseRevision: 4,
        ops: [{ op: "upsertNode", node: { id, x, y, title, kind } }],
      });
      expect(store.getScene().nodes[0].pendingRequestId).toBeNull();
    });

    it("adds a node it has never seen, and removes one via removeNodes", () => {
      const { store, patchListeners } = connectedStoreAtRevision3();
      const existing = store.getScene().nodes[0];

      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [{ op: "upsertNode", node: { ...existing, id: "n1", title: "second" } }],
      });
      expect(store.getScene().nodes.map((n) => n.id)).toEqual(["n0", "n1"]);

      patchListeners.get("scene")!({
        revision: 5,
        baseRevision: 4,
        ops: [{ op: "removeNodes", ids: ["n0"] }],
      });
      expect(store.getScene().nodes.map((n) => n.id)).toEqual(["n1"]);
    });

    it("preserves the object identity of nodes the patch did not touch", () => {
      // The property ADR-011 stage 11.1's React.memo work depends on: a
      // patch that changes one node must not mint new objects for the rest.
      // Nothing in the app exploits this yet (toFlowNodes still rebuilds
      // everything, and there is no React.memo anywhere), so without this
      // test the property could silently regress before 11.1 arrives to
      // depend on it.
      const { store, patchListeners } = connectedStoreAtRevision3();
      const first = store.getScene().nodes[0];
      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [{ op: "upsertNode", node: { ...first, id: "n1", title: "second" } }],
      });
      const untouched = store.getScene().nodes[0];

      patchListeners.get("scene")!({
        revision: 5,
        baseRevision: 4,
        ops: [{ op: "upsertNode", node: { ...untouched, id: "n1", title: "changed again" } }],
      });

      expect(store.getScene().nodes[0]).toBe(untouched);
    });

    it("applies setView and setMeta ops onto the scene's own fields", () => {
      const { store, patchListeners } = connectedStoreAtRevision3();

      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [
          { op: "setView", view: { zoomFactor: 2, scrollX: 10, scrollY: 20 } },
          { op: "setMeta", meta: { dragFactor: 0.25, fontFamily: "Consolas" } },
        ],
      });

      const scene = store.getScene() as unknown as Record<string, unknown>;
      expect(scene.zoomFactor).toBe(2);
      expect(scene.scrollX).toBe(10);
      expect(store.getScene().dragFactor).toBe(0.25);
      expect(store.getScene().fontFamily).toBe("Consolas");
    });

    it("upserts and removes edges", () => {
      const { store, patchListeners } = connectedStoreAtRevision3();

      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [{ op: "upsertEdge", edge: { id: "e1", source: "n0", target: "n0" } }],
      });
      expect(store.getScene().edges.map((e) => e.id)).toEqual(["e1"]);

      patchListeners.get("scene")!({
        revision: 5,
        baseRevision: 4,
        ops: [{ op: "removeEdges", ids: ["e1"] }],
      });
      expect(store.getScene().edges).toEqual([]);
    });

    it("REFUSES a patch whose baseRevision does not match, and asks for a fresh snapshot", () => {
      // The self-healing half of the protocol: a gap means a frame was
      // missed, and the missing ops are the only thing that could close it,
      // so applying this one would produce a scene that never existed
      // server-side. Re-snapshot instead of guessing.
      const { store, patchListeners, resubscribes } = connectedStoreAtRevision3();
      const before = store.getScene();

      patchListeners.get("scene")!({
        revision: 9,
        baseRevision: 8, // client is at 3 - a real gap
        ops: [{ op: "removeNodes", ids: ["n0"] }],
      });

      expect(store.getScene()).toBe(before);
      expect(resubscribes).toEqual(["scene"]);
    });

    it("REFUSES a patch carrying an unknown op kind rather than applying the ops around it", () => {
      const { store, patchListeners, resubscribes } = connectedStoreAtRevision3();
      const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
      const before = store.getScene();

      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [{ op: "reticulateSplines", whatever: true }],
      });

      expect(store.getScene()).toBe(before);
      expect(resubscribes).toEqual(["scene"]);
      expect(consoleError).toHaveBeenCalled();
      consoleError.mockRestore();
    });

    it("notifies subscribers exactly once per applied patch", () => {
      const { store, patchListeners } = connectedStoreAtRevision3();
      const seen = vi.fn();
      store.subscribe(seen);

      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [{ op: "setMeta", meta: { dragFactor: 0.75 } }],
      });

      expect(seen).toHaveBeenCalledTimes(1);
    });

    it("does not notify subscribers when a patch is refused", () => {
      const { store, patchListeners } = connectedStoreAtRevision3();
      const seen = vi.fn();
      store.subscribe(seen);

      patchListeners.get("scene")!({ revision: 9, baseRevision: 8, ops: [] });

      expect(seen).not.toHaveBeenCalled();
    });

    // Review-fix: ops used to be applied from bare TS casts with no runtime
    // check. That was strictly WORSE than the snapshot path it replaced: a
    // malformed op that does not throw still advanced `revision`, so every
    // later patch's baseRevision matched and the gap detector could never
    // notice - permanent divergence with nothing able to detect it. The
    // result is now validated and the whole patch discarded if it fails.
    it("REFUSES a patch whose removeNodes ids are not an array (silently removed nothing before)", () => {
      const { store, patchListeners, resubscribes } = connectedStoreAtRevision3();
      const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
      const before = store.getScene();

      // `new Set(null)` is an EMPTY set - this removed nothing, returned
      // true, and advanced the revision, so the client kept showing a node
      // the server had deleted, undetectably, until a reconnect.
      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [{ op: "removeNodes", ids: null }],
      });

      expect(store.getScene()).toBe(before);
      expect(store.getScene().revision).toBe(3);
      expect(resubscribes).toEqual(["scene"]);
      consoleError.mockRestore();
    });

    it("REFUSES a patch whose upsertNode carries a wrong-typed field", () => {
      // A string `x` reached React Flow's `position: {x, y}` and turned the
      // canvas transform into NaN. The generated validator has always
      // rejected this on the snapshot path.
      const { store, patchListeners, resubscribes } = connectedStoreAtRevision3();
      const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});
      const existing = store.getScene().nodes[0];

      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [{ op: "upsertNode", node: { ...existing, x: "not-a-number" } }],
      });

      expect(store.getScene().revision).toBe(3);
      expect(resubscribes).toEqual(["scene"]);
      consoleError.mockRestore();
    });

    it("REFUSES a patch whose op body THROWS rather than merely being wrong", () => {
      // `new Set(7)` is a TypeError. The exception used to escape through the
      // listener fan-out to socket.onmessage, so the `if (!applyScenePatch)`
      // resync never ran - the "refuse whole and self-heal" contract silently
      // did not hold for this input class.
      const { store, patchListeners, resubscribes } = connectedStoreAtRevision3();
      const consoleError = vi.spyOn(console, "error").mockImplementation(() => {});

      expect(() =>
        patchListeners.get("scene")!({
          revision: 4,
          baseRevision: 3,
          ops: [{ op: "removeNodes", ids: 7 }],
        }),
      ).not.toThrow();

      expect(store.getScene().revision).toBe(3);
      expect(resubscribes).toEqual(["scene"]);
      consoleError.mockRestore();
    });

    it("does not let a setMeta op blank structural fields like pins", () => {
      // The op bodies are spread in blindly, so `nodes`/`edges`/`revision`
      // were protected only by key order and `pins` not at all - a
      // `{"pins": null}` would crash PinOverlay's scene.pins.filter() on
      // every render. No backend key does this today; the guard is
      // structural rather than one field name away from being needed.
      const { store, patchListeners } = connectedStoreAtRevision3();
      const pinsBefore = store.getScene().pins;

      patchListeners.get("scene")!({
        revision: 4,
        baseRevision: 3,
        ops: [{ op: "setMeta", meta: { pins: null, nodes: null, revision: 999, dragFactor: 0.3 } }],
      });

      expect(store.getScene().pins).toBe(pinsBefore);
      expect(store.getScene().nodes).toHaveLength(1);
      expect(store.getScene().revision).toBe(4);
      expect(store.getScene().dragFactor).toBe(0.3);
    });

    it("asks for ONE resync per gap, not one per refused patch", () => {
      // Review-fix, measured against a real backend: without this guard a
      // single dropped frame during a burst of mutations made things far
      // WORSE than the full snapshots this stage replaced. The client
      // refuses every subsequent patch until its snapshot lands, and each
      // refusal fired another resync answered with another FULL snapshot -
      // 14 requests and 14 snapshots from one dropped frame in a
      // 15-mutation burst (~22 MB at the 500-node workload).
      const { store, patchListeners, resubscribes } = connectedStoreAtRevision3();
      const patch = patchListeners.get("scene")!;

      // A burst arriving while the client sits at revision 3 with a gap.
      for (let revision = 10; revision < 20; revision++) {
        patch({ revision, baseRevision: revision - 1, ops: [] });
      }

      expect(resubscribes).toEqual(["scene"]);
      expect(store.getScene().revision).toBe(3);
    });

    it("re-arms the resync request once the recovering snapshot lands", () => {
      // The flag must not wedge recovery permanently shut: after the
      // snapshot closes one gap, a LATER gap must be able to ask again.
      const { store, patchListeners, listeners, resubscribes } = connectedStoreAtRevision3();
      const patch = patchListeners.get("scene")!;

      patch({ revision: 9, baseRevision: 8, ops: [] });
      expect(resubscribes).toEqual(["scene"]);

      listeners.get("scene")!(validScenePayload({ revision: 9 }));
      expect(store.getScene().revision).toBe(9);

      patch({ revision: 30, baseRevision: 29, ops: [] });
      expect(resubscribes).toEqual(["scene", "scene"]);
    });

    // ADR-003 stage 3.5 review-fix (HIGH): a 4-lens adversarial review found
    // that a resync whose OWN answer fails schema-version negotiation wedges
    // gap-recovery shut permanently, since sceneResyncPending was only ever
    // cleared by the scene bind() callback above - which a version-rejected
    // frame never reaches (WsTransport withholds it before dispatch). Fixed
    // by also clearing the flag the moment a rejection fires: any resync
    // answer in flight is never coming through the normal channel anyway.
    it("review-fix: a resync whose answer gets version-rejected does not wedge LATER gap recovery shut", () => {
      const { patchListeners, versionRejectionListeners, resubscribes } = connectedStoreAtRevision3();
      const patch = patchListeners.get("scene")!;

      patch({ revision: 9, baseRevision: 8, ops: [] });
      expect(resubscribes).toEqual(["scene"]);

      // The resync's own answering snapshot is withheld for failing
      // version negotiation - never delivered to the scene bind callback,
      // simulating exactly what WsTransport.handleMessage does.
      versionRejectionListeners.get("scene")!({ kind: "version", reason: "too old", details: [] });

      // A second, unrelated gap arrives later. Without the fix,
      // sceneResyncPending is still true from the first gap and this
      // silently no-ops - resubscribes would stay ["scene"].
      patch({ revision: 30, baseRevision: 29, ops: [] });
      expect(resubscribes).toEqual(["scene", "scene"]);
    });

    it("accepts a later snapshot after a refused patch, resyncing the client", () => {
      const { store, patchListeners, listeners } = connectedStoreAtRevision3();
      patchListeners.get("scene")!({ revision: 9, baseRevision: 8, ops: [] });

      listeners.get("scene")!(validScenePayload({ revision: 9 }));

      expect(store.getScene().revision).toBe(9);
      // ...and a patch built on THAT revision now applies cleanly.
      patchListeners.get("scene")!({
        revision: 10,
        baseRevision: 9,
        ops: [{ op: "setMeta", meta: { dragFactor: 0.5 } }],
      });
      expect(store.getScene().dragFactor).toBe(0.5);
    });
  });

  it("routes grid snapshots through the grid validator", () => {
    const { transport, listeners } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.connect();
    listeners.get("grid-control")!({
      schemaVersion: 1,
      minCompatibleSchemaVersion: 1,
      revision: 1,
      gridSize: 50,
      gridOpacityPercent: 80,
      gridStyle: "Lines",
      gridColor: "#404040",
      sizePresets: [10, 20, 50, 100],
      stylePresets: ["Dots", "Lines", "Cross"],
      colorPresets: [],
    });
    expect(store.getGrid().gridSize).toBe(50);
    expect(store.getGrid().gridStyle).toBe("Lines");
  });

  it("sends intents with the backend's registered names and shapes", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.addNode(10, 20, "hello");
    store.moveNode("n1", 3, 4);
    store.connectNodes("n1", "n2");
    store.addPin("P", 5, 6, "note");
    store.setSnapToGrid(true);
    store.setDragFactor(0.25);
    expect(intents).toEqual([
      { topic: "scene", intent: "addNode", args: [10, 20, "hello"] },
      { topic: "scene", intent: "moveNode", args: ["n1", 3, 4] },
      { topic: "scene", intent: "connectNodes", args: ["n1", "n2"] },
      { topic: "scene", intent: "addPin", args: ["P", 5, 6, "note"] },
      { topic: "scene", intent: "setSnapToGrid", args: [true] },
      { topic: "scene", intent: "setDragFactor", args: [0.25] },
    ]);
  });

  it("moveNodes sends the scene-topic moveNodes intent with one [id, x, y] triple per position", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.moveNodes([
      { id: "frame-1", x: 120, y: 220 },
      { id: "m1", x: 20, y: 20 },
      { id: "m2", x: 320, y: 320 },
    ]);
    expect(intents).toEqual([
      {
        topic: "scene",
        intent: "moveNodes",
        args: [
          [
            ["frame-1", 120, 220],
            ["m1", 20, 20],
            ["m2", 320, 320],
          ],
        ],
      },
    ]);
  });

  it("sends chat-node intents with the backend's registered names and shapes", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.addChatNode(10, 20, "hello", true);
    store.addChatNode(30, 40, "hi back", false, "n1");
    store.setChatCollapsed("n1", true);
    store.deleteChatNode("n1");
    expect(intents).toEqual([
      { topic: "scene", intent: "addChatNode", args: [10, 20, "hello", true] },
      { topic: "scene", intent: "addChatNode", args: [30, 40, "hi back", false, "n1"] },
      { topic: "scene", intent: "setChatCollapsed", args: ["n1", true] },
      { topic: "scene", intent: "deleteChatNode", args: ["n1"] },
    ]);
  });

  it("opens a scientific discussion using only the source and receipt identity", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.discussScientificResult("science-node", "hash-1", "receipt-1");
    store.discussScientificResult("legacy-node", "legacy-hash");
    expect(intents).toEqual([
      { topic: "scene", intent: "discussScientificResult", args: ["science-node", "hash-1", "receipt-1"] },
      { topic: "scene", intent: "discussScientificResult", args: ["legacy-node", "legacy-hash", "legacy-hash"] },
    ]);
  });

  it("makes the new scientific chat the next composer target on success, but not on failure", () => {
    const { transport, fireIntentSettlers } = makeFakeTransport({ autoSettleFireIntent: false });
    const store = new SceneStore(transport);
    store.setReplyTargetNodeId("earlier-branch");
    store.discussScientificResult("science", "hash", "receipt");
    expect(store.getReplyTargetNodeId()).toBe("earlier-branch");
    fireIntentSettlers[0](false);
    expect(store.getReplyTargetNodeId()).toBe("earlier-branch");

    store.discussScientificResult("science", "hash", "receipt");
    fireIntentSettlers[1](true);
    expect(store.getReplyTargetNodeId()).toBeNull();

    store.setSynthesizeTargetNodeIds(["branch-1", "branch-2"]);
    store.discussScientificResult("science", "hash", "receipt");
    fireIntentSettlers[2](true);
    expect(store.getSynthesizeTargetNodeIds()).toBeNull();

    // An unrelated pick made while the create was pending takes precedence.
    store.setReplyTargetNodeId("old");
    store.discussScientificResult("science", "hash", "receipt");
    store.setReplyTargetNodeId("new");
    fireIntentSettlers[3](true);
    expect(store.getReplyTargetNodeId()).toBe("new");
  });

  it("collapseAllNodes sends the scene-topic collapseAllNodes intent with no args", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.collapseAllNodes();
    expect(intents).toEqual([{ topic: "scene", intent: "collapseAllNodes", args: [] }]);
  });

  it("expandAllNodes sends the scene-topic expandAllNodes intent with no args", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.expandAllNodes();
    expect(intents).toEqual([{ topic: "scene", intent: "expandAllNodes", args: [] }]);
  });

  it("sends code-node intents with the backend's registered names and shapes", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.addCodeNode(10, 20, "print('hi')", "python");
    store.addCodeNode(30, 40, "console.log('hi')", "javascript", "n1");
    expect(intents).toEqual([
      { topic: "scene", intent: "addCodeNode", args: [10, 20, "print('hi')", "python"] },
      { topic: "scene", intent: "addCodeNode", args: [30, 40, "console.log('hi')", "javascript", "n1"] },
    ]);
  });

  it("sends document-node intents with the backend's registered names and shapes", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.addDocumentNode(10, 20, "notes.pdf", "some content", "document", "n1");
    store.addDocumentNode(30, 40, "clip.mp3", "", "audio", "n1", {
      filePath: "C:/audio/clip.mp3",
      mimeType: "audio/mpeg",
      durationSeconds: 125,
      byteSize: 48000,
      previewLabel: "Audio | 2:05",
    });
    expect(intents).toEqual([
      {
        topic: "scene",
        intent: "addDocumentNode",
        args: [10, 20, "notes.pdf", "some content", "document", "n1", "", "", null, null, ""],
      },
      {
        topic: "scene",
        intent: "addDocumentNode",
        args: [
          30,
          40,
          "clip.mp3",
          "",
          "audio",
          "n1",
          "C:/audio/clip.mp3",
          "audio/mpeg",
          125,
          48000,
          "Audio | 2:05",
        ],
      },
    ]);
  });

  it("sends thinking-node and docking intents with the backend's registered names and shapes", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.addThinkingNode(10, 20, "Weighing the options...", "n1");
    store.setNodeDocked("n2", true);
    store.setNodeDocked("n2", false);
    expect(intents).toEqual([
      { topic: "scene", intent: "addThinkingNode", args: [10, 20, "Weighing the options...", "n1"] },
      { topic: "scene", intent: "setNodeDocked", args: ["n2", true] },
      { topic: "scene", intent: "setNodeDocked", args: ["n2", false] },
    ]);
  });

  it("sends html-node intents with the backend's registered names and shapes", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.addHtmlNode(10, 20, "<p>hello</p>", "n1");
    expect(intents).toEqual([
      { topic: "scene", intent: "addHtmlNode", args: [10, 20, "<p>hello</p>", "n1"] },
    ]);
  });

  it("sends image-node intents with the backend's registered names and shapes", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.addImageNode(10, 20, "base64bytes==", "a red fox in the snow", "n1");
    store.addImageNode(30, 40, "base64bytes2==", "a mountain lake", "n1", "image/jpeg");
    expect(intents).toEqual([
      {
        topic: "scene",
        intent: "addImageNode",
        args: [10, 20, "base64bytes==", "a red fox in the snow", "n1", "image/png"],
      },
      {
        topic: "scene",
        intent: "addImageNode",
        args: [30, 40, "base64bytes2==", "a mountain lake", "n1", "image/jpeg"],
      },
    ]);
  });

  it("acknowledges a real conversation admission and sends the other registered intents", async () => {
    const { transport, intents, requests, requestResults } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.addConversationNode(10, 20, "n1");
    requestResults.push("n2", null);
    expect(await store.sendConversationMessage("n2", "hello there")).toBe(true);
    expect(await store.sendConversationMessage("n2", "a blocked send")).toBe(false);
    store.appendConversationAssistantMessage("n2", "hi back");
    store.deleteConversationMessage("n2", 0);
    expect(requests).toEqual([
      { topic: "scene", intent: "sendConversationMessage", args: ["n2", "hello there"] },
      { topic: "scene", intent: "sendConversationMessage", args: ["n2", "a blocked send"] },
    ]);
    expect(intents).toEqual([
      { topic: "scene", intent: "addConversationNode", args: [10, 20, "n1"] },
      { topic: "scene", intent: "appendConversationAssistantMessage", args: ["n2", "hi back"] },
      { topic: "scene", intent: "deleteConversationMessage", args: ["n2", 0] },
    ]);
  });

  it("cancelConversationRequest fires the scene-topic cancelChatRequest intent", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.cancelConversationRequest("req-42");
    expect(intents).toEqual([{ topic: "scene", intent: "cancelChatRequest", args: ["req-42"] }]);
  });

  it("regenerateResponse sends the scene-topic regenerateResponse intent with the chat node id", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.regenerateResponse("n1");
    expect(intents).toEqual([{ topic: "scene", intent: "regenerateResponse", args: ["n1"] }]);
  });

  it("generateImage sends the scene-topic generateImage intent with the chat node id", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.generateImage("n1");
    expect(intents).toEqual([{ topic: "scene", intent: "generateImage", args: ["n1"] }]);
  });

  it("regenerateImage sends the scene-topic regenerateImage intent with the image node id", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.regenerateImage("img1");
    expect(intents).toEqual([{ topic: "scene", intent: "regenerateImage", args: ["img1"] }]);
  });

  it("runWebResearch sends the scene-topic runWebResearch intent with [nodeId, queryText]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.runWebResearch("n1", "who won the 2019 world series");
    expect(intents).toEqual([
      { topic: "scene", intent: "runWebResearch", args: ["n1", "who won the 2019 world series"] },
    ]);
  });

  it("cancelWebResearchRequest sends the scene-topic cancelWebResearchRequest intent with the requestId", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.cancelWebResearchRequest("req-99");
    expect(intents).toEqual([
      { topic: "scene", intent: "cancelWebResearchRequest", args: ["req-99"] },
    ]);
  });

  it("sendArtifactMessage sends the scene-topic sendArtifactMessage intent with [nodeId, text]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.sendArtifactMessage("n1", "Draft a project proposal");
    expect(intents).toEqual([
      { topic: "scene", intent: "sendArtifactMessage", args: ["n1", "Draft a project proposal"] },
    ]);
  });

  it("cancelArtifactRequest sends the scene-topic cancelArtifactRequest intent with the requestId", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.cancelArtifactRequest("req-13");
    expect(intents).toEqual([
      { topic: "scene", intent: "cancelArtifactRequest", args: ["req-13"] },
    ]);
  });

  it("fetchGitlinkRepositories sends a REQUEST (not a fire-and-forget intent) with [nodeId], and resolves to the reply", async () => {
    const { transport, requests, intents, requestResults } = makeFakeTransport();
    requestResults.push(["owner/repo-a", "owner/repo-b"]);
    const store = new SceneStore(transport);

    const result = await store.fetchGitlinkRepositories("n1");
    expect(requests).toEqual([
      { topic: "scene", intent: "fetchGitlinkRepositories", args: ["n1"] },
    ]);
    expect(intents).toEqual([]);
    expect(result).toEqual(["owner/repo-a", "owner/repo-b"]);
  });

  it("loadGitlinkRepoTree sends the scene-topic loadGitlinkRepoTree intent with [nodeId, repo, branch]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.loadGitlinkRepoTree("n1", "owner/repo", "main");
    expect(intents).toEqual([
      { topic: "scene", intent: "loadGitlinkRepoTree", args: ["n1", "owner/repo", "main"] },
    ]);
  });

  it("setGitlinkLocalRoot sends the scene-topic setGitlinkLocalRoot intent with [nodeId, localRoot]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setGitlinkLocalRoot("n1", "C:/repos/graphlink");
    expect(intents).toEqual([
      { topic: "scene", intent: "setGitlinkLocalRoot", args: ["n1", "C:/repos/graphlink"] },
    ]);
  });

  it("pickGitlinkLocalRoot sends the scene-topic pickGitlinkLocalRoot intent with [nodeId]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.pickGitlinkLocalRoot("n1");
    expect(intents).toEqual([{ topic: "scene", intent: "pickGitlinkLocalRoot", args: ["n1"] }]);
  });

  it("importGitlinkSnapshot sends the scene-topic importGitlinkSnapshot intent with [nodeId, repo, branch]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.importGitlinkSnapshot("n1", "owner/repo", "main");
    expect(intents).toEqual([
      { topic: "scene", intent: "importGitlinkSnapshot", args: ["n1", "owner/repo", "main"] },
    ]);
  });

  it("buildGitlinkContext sends the scene-topic buildGitlinkContext intent with [nodeId, scopeMode, selectedPaths]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.buildGitlinkContext("n1", "selected", ["src/a.py", "src/b.py"]);
    expect(intents).toEqual([
      {
        topic: "scene",
        intent: "buildGitlinkContext",
        args: ["n1", "selected", ["src/a.py", "src/b.py"]],
      },
    ]);
  });

  it("fetchGitlinkContext sends a REQUEST (not a fire-and-forget intent) with [nodeId], and resolves to the reply", async () => {
    const { transport, requests, intents, requestResults } = makeFakeTransport();
    requestResults.push("<context>...</context>");
    const store = new SceneStore(transport);

    const result = await store.fetchGitlinkContext("n1");
    expect(requests).toEqual([{ topic: "scene", intent: "fetchGitlinkContext", args: ["n1"] }]);
    expect(intents).toEqual([]);
    expect(result).toBe("<context>...</context>");
  });

  it("runGitlinkChangeSet sends the scene-topic runGitlinkChangeSet intent with [nodeId, taskPrompt]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.runGitlinkChangeSet("n1", "Add a health-check endpoint");
    expect(intents).toEqual([
      { topic: "scene", intent: "runGitlinkChangeSet", args: ["n1", "Add a health-check endpoint"] },
    ]);
  });

  it("cancelGitlinkRequest sends the scene-topic cancelGitlinkRequest intent with the requestId", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.cancelGitlinkRequest("req-55");
    expect(intents).toEqual([{ topic: "scene", intent: "cancelGitlinkRequest", args: ["req-55"] }]);
  });

  it("applyGitlinkChanges forwards only fingerprint plus selected file paths, not file contents", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.applyGitlinkChanges("n1", "fingerprint-abc123", ["b.py", "a.py"]);
    expect(intents).toEqual([
      { topic: "scene", intent: "applyGitlinkChanges", args: ["n1", "fingerprint-abc123", ["b.py", "a.py"]] },
    ]);
  });

  it("setCodeSandboxRequirements sends the scene-topic setCodeSandboxRequirements intent with [nodeId, requirementsText]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setCodeSandboxRequirements("n1", "numpy\npandas==2.2.0");
    expect(intents).toEqual([
      {
        topic: "scene",
        intent: "setCodeSandboxRequirements",
        args: ["n1", "numpy\npandas==2.2.0"],
      },
    ]);
  });

  it("setCodeSandboxAllowSourceBuilds sends the scene-topic setCodeSandboxAllowSourceBuilds intent with [nodeId, allow]", () => {
    // ADR-005 stage 5.5 test-coverage-gap fix: the sibling requirements
    // field above already had this parity test; the source-build checkbox
    // did not, so a wrong intent name/argument order would ship silently.
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setCodeSandboxAllowSourceBuilds("n1", true);
    expect(intents).toEqual([
      {
        topic: "scene",
        intent: "setCodeSandboxAllowSourceBuilds",
        args: ["n1", true],
      },
    ]);
  });

  it("runCodeSandbox sends the scene-topic runCodeSandbox intent with [nodeId, inputText]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.runCodeSandbox("n1", "plot a sine wave");
    expect(intents).toEqual([
      { topic: "scene", intent: "runCodeSandbox", args: ["n1", "plot a sine wave"] },
    ]);
  });

  it("cancelCodeSandboxRequest sends the scene-topic cancelCodeSandboxRequest intent with the requestId", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.cancelCodeSandboxRequest("req-2");
    expect(intents).toEqual([
      { topic: "scene", intent: "cancelCodeSandboxRequest", args: ["req-2"] },
    ]);
  });

  it("approveCodeExecution sends the scene-topic approveCodeExecution intent with ONLY the requestId", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.approveCodeExecution("req-3");
    expect(intents).toEqual([{ topic: "scene", intent: "approveCodeExecution", args: ["req-3"] }]);
  });

  it("denyCodeExecution sends the scene-topic denyCodeExecution intent with ONLY the requestId", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.denyCodeExecution("req-4");
    expect(intents).toEqual([{ topic: "scene", intent: "denyCodeExecution", args: ["req-4"] }]);
  });

  it("addNote sends the scene-topic addNote intent with [x, y, isSystemPrompt, isSummaryNote], defaulting both flags false", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.addNote(10, 20);
    expect(intents).toEqual([{ topic: "scene", intent: "addNote", args: [10, 20, false, false] }]);
  });

  it("addNote forwards isSystemPrompt/isSummaryNote when supplied", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.addNote(10, 20, { isSystemPrompt: true });
    store.addNote(30, 40, { isSummaryNote: true });
    expect(intents).toEqual([
      { topic: "scene", intent: "addNote", args: [10, 20, true, false] },
      { topic: "scene", intent: "addNote", args: [30, 40, false, true] },
    ]);
  });

  it("loadSampleWorkspace sends the scene-topic loadSampleWorkspace intent with no args", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.loadSampleWorkspace();
    expect(intents).toEqual([{ topic: "scene", intent: "loadSampleWorkspace", args: [] }]);
  });

  it("setNoteContent sends the scene-topic setNoteContent intent with [nodeId, content]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setNoteContent("n1", "updated text");
    expect(intents).toEqual([{ topic: "scene", intent: "setNoteContent", args: ["n1", "updated text"] }]);
  });

  it("createFrame sends the scene-topic createFrame intent with [itemIds]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.createFrame(["n1", "n2"]);
    expect(intents).toEqual([{ topic: "scene", intent: "createFrame", args: [["n1", "n2"]] }]);
  });

  it("createContainer sends the scene-topic createContainer intent with [itemIds]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.createContainer(["n1", "n2"]);
    expect(intents).toEqual([{ topic: "scene", intent: "createContainer", args: [["n1", "n2"]] }]);
  });

  it("compareBranches sends the scene-topic compareBranches intent with [nodeIds] (ADR-002 Workstream 1)", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.compareBranches(["n1", "n2", "n3"]);
    expect(intents).toEqual([{ topic: "scene", intent: "compareBranches", args: [["n1", "n2", "n3"]] }]);
  });

  it("setBranchStatus sends the scene-topic setBranchStatus intent with [nodeId, status] (ADR-002 Workstream 1)", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setBranchStatus("n1", "accepted");
    expect(intents).toEqual([{ topic: "scene", intent: "setBranchStatus", args: ["n1", "accepted"] }]);
  });

  it("setFinalDeliverable sends the scene-topic setFinalDeliverable intent with [nodeId, isFinal] (ADR-002 Workstream 1)", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setFinalDeliverable("n1", true);
    expect(intents).toEqual([{ topic: "scene", intent: "setFinalDeliverable", args: ["n1", true] }]);
  });

  it("collapseBranch sends the scene-topic collapseBranch intent with [nodeId, collapsed] (ADR-002 Workstream 1)", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.collapseBranch("n1", true);
    expect(intents).toEqual([{ topic: "scene", intent: "collapseBranch", args: ["n1", true] }]);
  });

  // ADR-002 Workstream 1 ("Branch status and lifecycle"): "Focus Accepted
  // Paths" - local UI state only (see sceneStore.ts's own comment on why
  // it lives here rather than as component state), NOT a WS intent -
  // no transport call is ever expected from these.
  it("getFocusAcceptedPaths/setFocusAcceptedPaths update state and notify listeners", () => {
    const { transport } = makeFakeTransport();
    const store = new SceneStore(transport);
    const seen = vi.fn();
    store.subscribe(seen);

    expect(store.getFocusAcceptedPaths()).toBe(false);
    store.setFocusAcceptedPaths(true);
    expect(store.getFocusAcceptedPaths()).toBe(true);
    expect(seen).toHaveBeenCalledTimes(1);

    store.setFocusAcceptedPaths(false);
    expect(store.getFocusAcceptedPaths()).toBe(false);
    expect(seen).toHaveBeenCalledTimes(2);
  });

  it("setFocusAcceptedPaths is a no-op (no re-emit) when the value is unchanged", () => {
    const { transport } = makeFakeTransport();
    const store = new SceneStore(transport);
    const seen = vi.fn();
    store.subscribe(seen);

    store.setFocusAcceptedPaths(true);
    expect(seen).toHaveBeenCalledTimes(1);
    store.setFocusAcceptedPaths(true);
    expect(seen).toHaveBeenCalledTimes(1);
  });

  // ADR-012 stage 12.5 ("node filter-by-kind/status"): same "local UI state
  // only, no WS intent" posture as Focus Accepted Paths above.
  it("toggleFilterKind adds an absent kind and removes a present one, notifying listeners each time", () => {
    const { transport } = makeFakeTransport();
    const store = new SceneStore(transport);
    const seen = vi.fn();
    store.subscribe(seen);

    expect(store.getFilterKinds()).toEqual(new Set());
    store.toggleFilterKind("code");
    expect(store.getFilterKinds()).toEqual(new Set(["code"]));
    expect(seen).toHaveBeenCalledTimes(1);

    store.toggleFilterKind("note");
    expect(store.getFilterKinds()).toEqual(new Set(["code", "note"]));
    expect(seen).toHaveBeenCalledTimes(2);

    store.toggleFilterKind("code");
    expect(store.getFilterKinds()).toEqual(new Set(["note"]));
    expect(seen).toHaveBeenCalledTimes(3);
  });

  it("toggleFilterStatus adds an absent status and removes a present one, independent of filterKinds", () => {
    const { transport } = makeFakeTransport();
    const store = new SceneStore(transport);
    const seen = vi.fn();
    store.subscribe(seen);

    store.toggleFilterStatus("rejected");
    expect(store.getFilterStatuses()).toEqual(new Set(["rejected"]));
    expect(store.getFilterKinds()).toEqual(new Set());
    expect(seen).toHaveBeenCalledTimes(1);

    store.toggleFilterStatus("rejected");
    expect(store.getFilterStatuses()).toEqual(new Set());
    expect(seen).toHaveBeenCalledTimes(2);
  });

  it("setGroupLabel sends the scene-topic setGroupLabel intent with [nodeId, text]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setGroupLabel("n1", "New Label");
    expect(intents).toEqual([{ topic: "scene", intent: "setGroupLabel", args: ["n1", "New Label"] }]);
  });

  it("setGroupColor sends the scene-topic setGroupColor intent with [nodeId, color, headerColor], both nullable", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setGroupColor("n1", "#3f8f5c", null);
    store.setGroupColor("n1", null, null);
    expect(intents).toEqual([
      { topic: "scene", intent: "setGroupColor", args: ["n1", "#3f8f5c", null] },
      { topic: "scene", intent: "setGroupColor", args: ["n1", null, null] },
    ]);
  });

  it("setModelOverride sends the scene-topic setModelOverride intent with [nodeId, provider, modelId]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setModelOverride("n1", "Anthropic Claude", "claude-opus-5");
    expect(intents).toEqual([
      { topic: "scene", intent: "setModelOverride", args: ["n1", "Anthropic Claude", "claude-opus-5"] },
    ]);
  });

  it("clearModelOverride sends the scene-topic clearModelOverride intent with [nodeId]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.clearModelOverride("n1");
    expect(intents).toEqual([{ topic: "scene", intent: "clearModelOverride", args: ["n1"] }]);
  });

  it("toggleFrameLock sends the scene-topic toggleFrameLock intent with [nodeId]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.toggleFrameLock("n1");
    expect(intents).toEqual([{ topic: "scene", intent: "toggleFrameLock", args: ["n1"] }]);
  });

  it("toggleGroupCollapsed sends the scene-topic toggleGroupCollapsed intent with [nodeId]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.toggleGroupCollapsed("n1");
    expect(intents).toEqual([{ topic: "scene", intent: "toggleGroupCollapsed", args: ["n1"] }]);
  });

  it("resizeFrame sends the scene-topic resizeFrame intent with [nodeId, width, height]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.resizeFrame("n1", 500, 300);
    expect(intents).toEqual([{ topic: "scene", intent: "resizeFrame", args: ["n1", 500, 300] }]);
  });

  it("fitFrameToContent sends the scene-topic fitFrameToContent intent with [nodeId]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.fitFrameToContent("n1");
    expect(intents).toEqual([{ topic: "scene", intent: "fitFrameToContent", args: ["n1"] }]);
  });

  it("ungroup sends the scene-topic ungroup intent with [nodeId]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.ungroup("n1");
    expect(intents).toEqual([{ topic: "scene", intent: "ungroup", args: ["n1"] }]);
  });

  it("generateChart sends the scene-topic generateChart intent with [parentNodeId, chartType]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.generateChart("chat-1", "bar");
    expect(intents).toEqual([{ topic: "scene", intent: "generateChart", args: ["chat-1", "bar"] }]);
  });

  it("resizeChart sends the scene-topic resizeChart intent with [nodeId, width, height]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.resizeChart("n1", 900, 650);
    expect(intents).toEqual([{ topic: "scene", intent: "resizeChart", args: ["n1", 900, 650] }]);
  });

  it("toggleChartAspectLock sends the scene-topic toggleChartAspectLock intent with [nodeId]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.toggleChartAspectLock("n1");
    expect(intents).toEqual([{ topic: "scene", intent: "toggleChartAspectLock", args: ["n1"] }]);
  });

  it("setViewState sends the scene-topic setViewState intent with [zoomFactor, scrollX, scrollY]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setViewState(1.5, 120, -80);
    expect(intents).toEqual([{ topic: "scene", intent: "setViewState", args: [1.5, 120, -80] }]);
  });

  it("setHtmlSplitterState sends the scene-topic setHtmlSplitterState intent with [nodeId, value]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setHtmlSplitterState("html-1", 0.4);
    expect(intents).toEqual([{ topic: "scene", intent: "setHtmlSplitterState", args: ["html-1", 0.4] }]);
  });

  it("setHtmlContent sends the scene-topic setHtmlContent intent with [nodeId, content], queueable like setNoteContent", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setHtmlContent("html-1", "<p>edited</p>");
    expect(intents).toEqual([{ topic: "scene", intent: "setHtmlContent", args: ["html-1", "<p>edited</p>"] }]);
    // A last-write-wins text field, so it may wait out a reconnect in the
    // offline queue rather than being refused.
    expect(transport.fireIntent).toHaveBeenCalledWith(
      "scene", "setHtmlContent", ["html-1", "<p>edited</p>"], undefined, true,
    );
  });

  it("setChatScrollValue sends the scene-topic setChatScrollValue intent with [nodeId, value]", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setChatScrollValue("chat-1", 320);
    expect(intents).toEqual([{ topic: "scene", intent: "setChatScrollValue", args: ["chat-1", 320] }]);
  });

  it("subscribeStream forwards directly to transport.subscribeStream and returns its unsubscribe function", () => {
    const { transport } = makeFakeTransport();
    const unsubscribe = vi.fn();
    const subscribeStreamMock = vi.fn().mockReturnValue(unsubscribe);
    (transport as unknown as { subscribeStream: typeof subscribeStreamMock }).subscribeStream =
      subscribeStreamMock;
    const store = new SceneStore(transport);
    const listener = vi.fn();

    const result = store.subscribeStream("req-5", listener);
    expect(subscribeStreamMock).toHaveBeenCalledWith("req-5", listener);
    expect(result).toBe(unsubscribe);
  });

  it("suppresses empty removal intents", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.removeNodes([]);
    store.removeEdges([]);
    expect(intents).toEqual([]);
  });

  it("setSelectedNodeId/getSelectedNodeId update state and notify listeners", () => {
    const { transport } = makeFakeTransport();
    const store = new SceneStore(transport);
    const seen = vi.fn();
    store.subscribe(seen);

    expect(store.getSelectedNodeId()).toBeNull();
    store.setSelectedNodeId("n1");
    expect(store.getSelectedNodeId()).toBe("n1");
    expect(seen).toHaveBeenCalledTimes(1);

    store.setSelectedNodeId(null);
    expect(store.getSelectedNodeId()).toBeNull();
    expect(seen).toHaveBeenCalledTimes(2);
  });

  it("setSelectedNodeId is a no-op (no re-emit) when the id is unchanged", () => {
    const { transport } = makeFakeTransport();
    const store = new SceneStore(transport);
    const seen = vi.fn();

    // Baseline no-op: already null -> null, before subscribing even matters.
    store.setSelectedNodeId(null);
    expect(store.getSelectedNodeId()).toBeNull();

    store.subscribe(seen);
    store.setSelectedNodeId("n1");
    expect(seen).toHaveBeenCalledTimes(1);

    // Re-selecting the SAME id must not re-emit.
    store.setSelectedNodeId("n1");
    expect(seen).toHaveBeenCalledTimes(1);
    expect(store.getSelectedNodeId()).toBe("n1");
  });

  // -- ADR-002 Workstream 1: "Branch from here" ------------------------------

  it("setReplyTargetNodeId/getReplyTargetNodeId update state and notify listeners", () => {
    const { transport } = makeFakeTransport();
    const store = new SceneStore(transport);
    const seen = vi.fn();
    store.subscribe(seen);

    expect(store.getReplyTargetNodeId()).toBeNull();
    store.setReplyTargetNodeId("n1");
    expect(store.getReplyTargetNodeId()).toBe("n1");
    expect(seen).toHaveBeenCalledTimes(1);

    store.setReplyTargetNodeId(null);
    expect(store.getReplyTargetNodeId()).toBeNull();
    expect(seen).toHaveBeenCalledTimes(2);
  });

  it("setReplyTargetNodeId is a no-op (no re-emit) when the id is unchanged", () => {
    const { transport } = makeFakeTransport();
    const store = new SceneStore(transport);
    const seen = vi.fn();
    store.subscribe(seen);

    store.setReplyTargetNodeId("n1");
    expect(seen).toHaveBeenCalledTimes(1);
    store.setReplyTargetNodeId("n1");
    expect(seen).toHaveBeenCalledTimes(1);
  });

  it("sendMessage with no pending reply target sends just [text] - unmodified default behavior", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.sendMessage("hello");
    expect(intents).toEqual([{ topic: "scene", intent: "sendMessage", args: ["hello"] }]);
  });

  it("sendMessage reports admission for both normal and synthesis sends (#1135)", () => {
    const { transport, fireIntentSettlers } = makeFakeTransport({ autoSettleFireIntent: false });
    const store = new SceneStore(transport);
    const settled: boolean[] = [];
    store.sendMessage("plain", null, (admitted) => settled.push(admitted));
    store.setSynthesizeTargetNodeIds(["n1", "n2"]);
    store.sendMessage("merge", null, (admitted) => settled.push(admitted));
    fireIntentSettlers[0](false);
    fireIntentSettlers[1](true);
    expect(settled).toEqual([false, true]);
    expect(store.getSynthesizeTargetNodeIds()).toBeNull();
  });

  it("sendMessage consumes a pending reply target as the branch_from_node_id arg, then clears it", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setReplyTargetNodeId("n-root");

    store.sendMessage("branching off root");
    expect(intents).toEqual([
      { topic: "scene", intent: "sendMessage", args: ["branching off root", "n-root"] },
    ]);
    expect(store.getReplyTargetNodeId()).toBeNull();

    // A SECOND send, with no reply target pending anymore, must NOT replay
    // the stale target - proving it was genuinely consumed, not just read.
    store.sendMessage("a normal follow-up");
    expect(intents).toEqual([
      { topic: "scene", intent: "sendMessage", args: ["branching off root", "n-root"] },
      { topic: "scene", intent: "sendMessage", args: ["a normal follow-up"] },
    ]);
  });

  // REVIEW-FIX regression coverage: this used to clear replyTargetNodeId
  // synchronously in the same stack frame as firing the intent, before the
  // request had any chance to settle. Proves the clear now waits for
  // onSettled instead of racing ahead of it.
  it("sendMessage does NOT clear the reply target until the send actually settles", () => {
    const { transport, intents, fireIntentSettlers } = makeFakeTransport({
      autoSettleFireIntent: false,
    });
    const store = new SceneStore(transport);
    store.setReplyTargetNodeId("n-root");

    store.sendMessage("branching off root");
    expect(intents).toEqual([
      { topic: "scene", intent: "sendMessage", args: ["branching off root", "n-root"] },
    ]);
    // Still pending - the send has not settled yet, so the staged target
    // must still be in effect (a retry right now should still branch).
    expect(store.getReplyTargetNodeId()).toBe("n-root");

    fireIntentSettlers[0](true);
    expect(store.getReplyTargetNodeId()).toBeNull();
  });

  // REVIEW-FIX regression coverage: a failed/dropped send must NOT silently
  // discard the user's staged branch target - they should be able to retry
  // with it still in effect instead of the retry silently landing as an
  // ordinary continuation of the current tip.
  it("sendMessage leaves the reply target in place when the send settles as a failure", () => {
    const { transport, intents, fireIntentSettlers } = makeFakeTransport({
      autoSettleFireIntent: false,
    });
    const store = new SceneStore(transport);
    store.setReplyTargetNodeId("n-root");

    store.sendMessage("branching off root");
    fireIntentSettlers[0](false);
    expect(store.getReplyTargetNodeId()).toBe("n-root");

    // A retry now must still carry the (still-staged) branch target, not
    // silently fall through to an ordinary continuation.
    store.sendMessage("branching off root, retried");
    expect(intents[1]).toEqual({
      topic: "scene",
      intent: "sendMessage",
      args: ["branching off root, retried", "n-root"],
    });
  });

  // -- ADR-002 Workstream 1: "Synthesize Branches" ---------------------------

  it("setSynthesizeTargetNodeIds/getSynthesizeTargetNodeIds update state, notify listeners, and clear any pending reply target", () => {
    const { transport } = makeFakeTransport();
    const store = new SceneStore(transport);
    const seen = vi.fn();
    store.subscribe(seen);

    expect(store.getSynthesizeTargetNodeIds()).toBeNull();
    store.setSynthesizeTargetNodeIds(["n1", "n2"]);
    expect(store.getSynthesizeTargetNodeIds()).toEqual(["n1", "n2"]);
    expect(seen).toHaveBeenCalledTimes(1);

    store.setSynthesizeTargetNodeIds(null);
    expect(store.getSynthesizeTargetNodeIds()).toBeNull();
    expect(seen).toHaveBeenCalledTimes(2);
  });

  it("setSynthesizeTargetNodeIds and setReplyTargetNodeId are mutually exclusive - setting one clears the other", () => {
    const { transport } = makeFakeTransport();
    const store = new SceneStore(transport);

    store.setReplyTargetNodeId("n-root");
    expect(store.getReplyTargetNodeId()).toBe("n-root");

    store.setSynthesizeTargetNodeIds(["n1", "n2"]);
    expect(store.getSynthesizeTargetNodeIds()).toEqual(["n1", "n2"]);
    expect(store.getReplyTargetNodeId()).toBeNull();

    store.setReplyTargetNodeId("n-other");
    expect(store.getReplyTargetNodeId()).toBe("n-other");
    expect(store.getSynthesizeTargetNodeIds()).toBeNull();
  });

  it("setReplyTargetNodeId still emits when it clears a pending synthesize target, even if its own id is unchanged (null -> null)", () => {
    const { transport } = makeFakeTransport();
    const store = new SceneStore(transport);
    const seen = vi.fn();
    store.setSynthesizeTargetNodeIds(["n1", "n2"]);
    store.subscribe(seen);

    // replyTargetNodeId is already null, but a synthesize target IS pending -
    // this must still count as a real state change and emit.
    store.setReplyTargetNodeId(null);
    expect(seen).toHaveBeenCalledTimes(1);
    expect(store.getSynthesizeTargetNodeIds()).toBeNull();
  });

  it("sendMessage with a pending synthesize target fires synthesizeBranches with [nodeIds, text] instead of sendMessage, then clears it", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setSynthesizeTargetNodeIds(["n1", "n2"]);

    store.sendMessage("merge the best of both");
    expect(intents).toEqual([
      { topic: "scene", intent: "synthesizeBranches", args: [["n1", "n2"], "merge the best of both"] },
    ]);
    expect(store.getSynthesizeTargetNodeIds()).toBeNull();

    // A SECOND send, with no synthesize target pending anymore, must fall
    // through to an ordinary sendMessage - proving it was genuinely
    // consumed, not just read.
    store.sendMessage("a normal follow-up");
    expect(intents).toEqual([
      { topic: "scene", intent: "synthesizeBranches", args: [["n1", "n2"], "merge the best of both"] },
      { topic: "scene", intent: "sendMessage", args: ["a normal follow-up"] },
    ]);
  });

  // REVIEW-FIX regression coverage: same optimistic-clear-before-confirm bug
  // as the reply-target case above, for the synthesize-target branch.
  it("sendMessage leaves the synthesize target in place until settled, and keeps it on failure", () => {
    const { transport, fireIntentSettlers } = makeFakeTransport({ autoSettleFireIntent: false });
    const store = new SceneStore(transport);
    store.setSynthesizeTargetNodeIds(["n1", "n2"]);

    store.sendMessage("merge the best of both");
    // Not yet settled - still staged.
    expect(store.getSynthesizeTargetNodeIds()).toEqual(["n1", "n2"]);

    fireIntentSettlers[0](false);
    // Settled as a failure - must NOT be silently discarded.
    expect(store.getSynthesizeTargetNodeIds()).toEqual(["n1", "n2"]);

    fireIntentSettlers[0](true);
    expect(store.getSynthesizeTargetNodeIds()).toBeNull();
  });

  it("sendMessage prefers a pending synthesize target over a pending reply target (the two are already mutually exclusive, but this proves the check order)", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.setReplyTargetNodeId("n-root");
    store.setSynthesizeTargetNodeIds(["n1", "n2"]);

    store.sendMessage("combine them");
    expect(intents).toEqual([
      { topic: "scene", intent: "synthesizeBranches", args: [["n1", "n2"], "combine them"] },
    ]);
  });

  it("showInfoNotification sends the notification-topic showInfo intent, not scene", () => {
    const { transport, intents } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.showInfoNotification("No document view content is available for this node yet.");
    expect(intents).toEqual([
      {
        topic: "notification",
        intent: "showInfo",
        args: ["No document view content is available for this node yet."],
      },
    ]);
  });

  it("dispose() unsubscribes every topic", () => {
    const { transport, listeners } = makeFakeTransport();
    const store = new SceneStore(transport);
    store.connect();
    expect(listeners.size).toBe(5);
    expect(listeners.has("app-settings")).toBe(true);
    store.dispose();
    expect(listeners.size).toBe(0);
  });

  // ADR-003 stage 3.5: the store's own responsibility is narrower than the
  // transport's - it does not run checkSchemaCompatibility itself (that's
  // transport.test.ts's job, and this file's fake transport bypasses it
  // entirely - see makeFakeTransport's own comment). What belongs here is
  // proving the store correctly WIRES to transport.onVersionRejection and
  // exposes what it receives to React via getSceneVersionRejection.
  describe("scene version rejection (ADR-003 stage 3.5)", () => {
    it("starts with no rejection", () => {
      const { transport } = makeFakeTransport();
      const store = new SceneStore(transport);
      store.connect();
      expect(store.getSceneVersionRejection()).toBeNull();
    });

    it("subscribes to the transport's onVersionRejection for the scene topic specifically", () => {
      const { transport, versionRejectionListeners } = makeFakeTransport();
      const store = new SceneStore(transport);
      store.connect();
      expect(versionRejectionListeners.has("scene")).toBe(true);
    });

    it("reflects a rejection fired by the transport and notifies subscribers", () => {
      const { transport, versionRejectionListeners } = makeFakeTransport();
      const store = new SceneStore(transport);
      const emits: number[] = [];
      store.connect();
      store.subscribe(() => emits.push(1));

      const rejection = { kind: "version" as const, reason: "too old", details: [] };
      versionRejectionListeners.get("scene")!(rejection);

      expect(store.getSceneVersionRejection()).toEqual(rejection);
      expect(emits).toHaveLength(1);
    });

    it("clears the rejection when the transport later reports null", () => {
      const { transport, versionRejectionListeners } = makeFakeTransport();
      const store = new SceneStore(transport);
      store.connect();
      versionRejectionListeners.get("scene")!({ kind: "version", reason: "too old", details: [] });
      expect(store.getSceneVersionRejection()).not.toBeNull();

      versionRejectionListeners.get("scene")!(null);
      expect(store.getSceneVersionRejection()).toBeNull();
    });

    it("dispose() unsubscribes the version-rejection listener too", () => {
      const { transport, versionRejectionListeners } = makeFakeTransport();
      const store = new SceneStore(transport);
      store.connect();
      expect(versionRejectionListeners.has("scene")).toBe(true);
      store.dispose();
      expect(versionRejectionListeners.has("scene")).toBe(false);
    });
  });
});



describe("Artifact manual editing transport", () => {
  it("sends the base document as a compare-and-swap guard, without offline queuing", () => {
    const fake = makeFakeTransport({ autoSettleFireIntent: false });
    const store = new SceneStore(fake.transport);
    const settled = vi.fn();
    store.setArtifactContent("n0", "# New", "# Old", settled);
    expect(fake.intents).toEqual([{
      topic: "scene",
      intent: "setArtifactContent",
      args: ["n0", "# New", "# Old"],
    }]);
    expect(fake.transport.fireIntent).toHaveBeenCalledWith(
      "scene", "setArtifactContent", ["n0", "# New", "# Old"],
      undefined, false, undefined, settled,
    );
    expect(fake.fireIntentSettlers).toHaveLength(1);
    fake.fireIntentSettlers[0](false);
    expect(settled).toHaveBeenCalledWith(false);
  });
});


describe("Artifact proposal transport", () => {
  it("lazily fetches a bounded candidate from the server", async () => {
    const fake = makeFakeTransport();
    fake.requestResults.push({
      proposalId: "id-1", content: "# Revision",
      baseSha256: "b".repeat(64), baseMatchesCurrent: true, summary: "heading changed",
    });
    const store = new SceneStore(fake.transport);
    expect(await store.fetchArtifactProposal("n1")).toEqual({
      proposalId: "id-1", content: "# Revision",
      baseSha256: "b".repeat(64), baseMatchesCurrent: true, summary: "heading changed",
    });
    expect(fake.requests).toEqual([{
      topic: "scene", intent: "fetchArtifactProposal", args: ["n1"],
    }]);
  });

  it("rejects malformed or too-large fetched candidates", async () => {
    const fake = makeFakeTransport();
    fake.requestResults.push({ proposalId: "x", content: 23, summary: "" });
    const store = new SceneStore(fake.transport);
    await expect(store.fetchArtifactProposal("n1")).rejects.toThrow("malformed");
  });

  it("sends nonqueueable, acknowledged accept and discard actions", () => {
    const fake = makeFakeTransport({ autoSettleFireIntent: false });
    const store = new SceneStore(fake.transport);
    const accepted = vi.fn();
    const discarded = vi.fn();
    store.acceptArtifactProposal("n1", "p1", accepted);
    store.discardArtifactProposal("n1", "p1", discarded);
    expect(fake.intents).toEqual([
      { topic: "scene", intent: "acceptArtifactProposal", args: ["n1", "p1"] },
      { topic: "scene", intent: "discardArtifactProposal", args: ["n1", "p1"] },
    ]);
    expect(fake.transport.fireIntent).toHaveBeenCalledWith(
      "scene", "acceptArtifactProposal", ["n1", "p1"], undefined,
      false, undefined, accepted,
    );
    fake.fireIntentSettlers[0](true);
    fake.fireIntentSettlers[1](false);
    expect(accepted).toHaveBeenCalledWith(true);
    expect(discarded).toHaveBeenCalledWith(false);
  });
});


describe("Virtual Environment Runner manual Python edit transport", () => {
  it("sends the expected original code and an acknowledged nonqueueable edit", () => {
    const fake = makeFakeTransport({ autoSettleFireIntent: false });
    const store = new SceneStore(fake.transport);
    const onSettled = vi.fn();
    store.setCodeSandboxCode("cs-1", "print(2)", "print(1)", onSettled);
    expect(fake.intents).toEqual([{
      topic: "scene", intent: "setCodeSandboxCode",
      args: ["cs-1", "print(2)", "print(1)"],
    }]);
    expect(fake.transport.fireIntent).toHaveBeenCalledWith(
      "scene", "setCodeSandboxCode", ["cs-1", "print(2)", "print(1)"],
      undefined, false, undefined, onSettled,
    );
    fake.fireIntentSettlers[0](false);
    expect(onSettled).toHaveBeenCalledWith(false);
  });
});

describe("Sent chat message edits", () => {
  it("forwards both edits with their expected text and never queues a version append or branch create", () => {
    const fake = makeFakeTransport({ autoSettleFireIntent: false });
    const store = new SceneStore(fake.transport);
    const editSettled = vi.fn();
    const branchSettled = vi.fn();
    store.editChatMessage("n4", "revision", "original", editSettled);
    store.editChatMessageAsNewBranch("n4", "other route", "original", branchSettled);
    expect(fake.transport.fireIntent).toHaveBeenNthCalledWith(
      1, "scene", "editChatMessage", ["n4", "revision", "original"],
      undefined, false, undefined, editSettled,
    );
    expect(fake.transport.fireIntent).toHaveBeenNthCalledWith(
      2, "scene", "editChatMessageAsNewBranch", ["n4", "other route", "original"],
      undefined, false, undefined, branchSettled,
    );
    fake.fireIntentSettlers[0](true);
    fake.fireIntentSettlers[1](false);
    expect(editSettled).toHaveBeenCalledWith(true);
    expect(branchSettled).toHaveBeenCalledWith(false);
  });
});

describe("Chat re-run intent forwarding", () => {
  it("uses non-queueable request/reply intents for preview, start, progress and cancel", async () => {
    const { transport, requests, intents, requestResults } = makeFakeTransport();
    const store = new SceneStore(transport);
    requestResults.push(
      { previewToken: "proof", count: 1, requiresConfirmation: false, replies: [] },
      { jobId: "batch-1" },
      { jobId: "batch-1", status: "completed", completed: 1, total: 1 },
      { ok: true },
    );
    await store.previewChatRerun("n1", "this_path");
    await store.startChatRerun("n1", "all_branches_below", "proof", true);
    await store.getChatRerunStatus("batch-1");
    await store.cancelChatRerun("batch-1");
    expect(requests).toEqual([
      { topic: "scene", intent: "previewChatRerun", args: ["n1", "this_path"] },
      { topic: "scene", intent: "startChatRerun", args: ["n1", "all_branches_below", "proof", true] },
      { topic: "scene", intent: "getChatRerunStatus", args: ["batch-1"] },
      { topic: "scene", intent: "cancelChatRerun", args: ["batch-1"] },
    ]);
    expect(intents).toEqual([]);
  });
});

describe("Chat version switching offline safety", () => {
  it("does not queue a version index that could be evicted or reordered before reconnect", () => {
    const fake = makeFakeTransport({ autoSettleFireIntent: false });
    const store = new SceneStore(fake.transport);
    store.setChatVersion("reply-2", 1);
    expect(fake.transport.fireIntent).toHaveBeenCalledWith(
      "scene", "setChatVersion", ["reply-2", 1], undefined, false,
    );
  });
});

describe("DAG-aware organization intent compatibility", () => {
  it("preserves the original tree-organization protocol and appends the opt-in DAG style", async () => {
    const { transport, requests, requestResults } = makeFakeTransport();
    const store = new SceneStore(transport);
    const common = {
      scope: "all" as const, rootId: null, nodeIds: null, fixedNodeIds: null,
      preserveFrameSizes: true,
    };
    requestResults.push({ planId: "tree-id", effectiveLayoutStyle: "tree" });
    requestResults.push(undefined);
    requestResults.push({ planId: "dag-id", effectiveLayoutStyle: "dag" });
    requestResults.push(undefined);
    await store.previewOrganize(common);
    await store.applyOrganize(common, "tree-id");
    await store.previewOrganize({ ...common, layoutStyle: "dag" });
    await store.applyOrganize({ ...common, layoutStyle: "dag" }, "dag-id");
    expect(requests).toEqual([
      { topic: "scene", intent: "previewOrganize",
        args: ["all", null, null, null, true] },
      { topic: "scene", intent: "applyOrganize",
        args: ["all", null, null, null, true, "tree-id"] },
      { topic: "scene", intent: "previewOrganize",
        args: ["all", null, null, null, true, "dag"] },
      { topic: "scene", intent: "applyOrganize",
        args: ["all", null, null, null, true, "dag-id", "dag"] },
    ]);
  });
});
