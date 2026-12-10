import { describe, expect, it, vi } from "vitest";

// Mocked so the export-canvas-png test can assert on the WIRING (that run()
// actually invokes it, with the right instance and token) rather than on
// "run() didn't throw" - which, since run() `void`s a call to an async
// function, held for every possible implementation including a no-op.
const exportCanvasAsPngMock = vi.fn();
vi.mock("../canvas/exportCanvasPng", () => ({
  exportCanvasAsPng: (...args: unknown[]) => exportCanvasAsPngMock(...args),
}));

import { buildCommands, requestNewChat } from "./commands";
import { initialSceneState } from "../canvas/sceneStore";
import type { OverlayContextValue } from "../overlays/overlays";

function makeStore(
  nodes: Array<{ id: string; x: number; y: number; title: string; kind: string }> = [],
  hasSavedChat = false,
  pins: typeof initialSceneState.pins = [],
) {
  const scene = { ...initialSceneState, nodes, pins, hasSavedChat };
  return {
    getScene: () => scene,
    getSpawnPoint: () => ({ x: 135, y: -24 }),
    organizeNodes: vi.fn(),
    removeNodes: vi.fn(),
    removeEdges: vi.fn(),
    addPin: vi.fn(),
    addNote: vi.fn(),
    createFrame: vi.fn(),
    createContainer: vi.fn(),
    newChat: vi.fn(),
    saveChat: vi.fn(),
    collapseAllNodes: vi.fn(),
    expandAllNodes: vi.fn(),
    // ADR-021 stage 21.5: the two branch agents' store entry points.
    compareBranches: vi.fn(),
    setSynthesizeTargetNodeIds: vi.fn(),
    showInfoNotification: vi.fn(),
  };
}

function makeRf(nodes: Array<{ id: string; selected?: boolean; type?: string }> = []) {
  return {
    zoomIn: vi.fn(),
    zoomOut: vi.fn(),
    zoomTo: vi.fn(),
    fitView: vi.fn(),
    setViewport: vi.fn(),
    getViewport: () => ({ x: 0, y: 0, zoom: 1 }),
    getNodes: () => nodes,
    getEdges: () => [],
    setNodes: vi.fn(),
  };
}

function makeOverlays(): OverlayContextValue {
  return {
    openSurface: null,
    open: vi.fn(),
    openNested: vi.fn(),
    close: vi.fn(),
    closeLayer: vi.fn(),
    toggle: vi.fn(),
    isOpen: () => false,
    isClosing: () => false,
    isNested: () => false,
    isTopmost: () => false,
    registerSurfaceElement: vi.fn(),
  };
}

describe("buildCommands", () => {
  it("uses sentence-case labels for every palette command", () => {
    const store = makeStore();
    // @ts-expect-error - test double
    const names = buildCommands(store, makeRf(), makeOverlays()).map((command) => command.name);
    expect(names).toEqual([
          "Fit all to view",
          "Reset view",
          "Export canvas as PNG",
          "Zoom in",
          "Zoom out",
          "Organize nodes",
          "Graph runner",
          "Run history",
          "Select all nodes",
          "Delete selected items",
          "Compare branches",
          "Synthesize branches",
          "Add navigation pin",
          "Open library",
          "Open settings",
          "Open view controls",
          "Open navigation pins",
          "Open help",
          "Open about",
          "Open agent",
          "Open plugins",
          "Quick switcher",
          "Open global search",
          "Add note",
          "Add table",
          "New chat",
          "Save chat",
          "Focus on selection",
          "Create frame",
          "Create container",
          "Collapse all nodes",
          "Expand all nodes"
    ]);
  });

  it("fit-all and organize-nodes are disabled with an empty scene", () => {
    const store = makeStore([]);
    // @ts-expect-error - test double
    const commands = buildCommands(store, makeRf(), makeOverlays());
    expect(commands.find((c) => c.id === "fit-all")!.enabled()).toBe(false);
    expect(commands.find((c) => c.id === "organize-nodes")!.enabled()).toBe(false);
  });

  it("fit-all and organize-nodes enable once nodes exist", () => {
    const store = makeStore([{ id: "n0", x: 0, y: 0, title: "A", kind: "placeholder" }]);
    // @ts-expect-error - test double
    const commands = buildCommands(store, makeRf(), makeOverlays());
    expect(commands.find((c) => c.id === "fit-all")!.enabled()).toBe(true);
    expect(commands.find((c) => c.id === "organize-nodes")!.enabled()).toBe(true);
  });

  it("organize-nodes opens the preview dialog instead of mutating nodes", () => {
    const store = makeStore([{ id: "n0", x: 0, y: 0, title: "A", kind: "chat" }]);
    const overlays = makeOverlays();
    // @ts-expect-error - test double
    const commands = buildCommands(store, makeRf(), overlays);
    commands.find((c) => c.id === "organize-nodes")!.run();
    expect(overlays.open).toHaveBeenCalledWith("organize", "dialog");
    expect(store.organizeNodes).not.toHaveBeenCalled();
  });

  it("delete-selected is disabled with no selection and calls remove intents when run", () => {
    const store = makeStore([{ id: "n0", x: 0, y: 0, title: "A", kind: "placeholder" }]);
    const rf = makeRf([{ id: "n0", selected: true }]);
    // @ts-expect-error - test double
    const commands = buildCommands(store, rf, makeOverlays());
    const del = commands.find((c) => c.id === "delete-selected")!;
    expect(del.enabled()).toBe(true);
    del.run();
    expect(store.removeNodes).toHaveBeenCalledWith(["n0"]);
  });

  it("open-* commands call overlays.open with the right name/tier", () => {
    const store = makeStore();
    const overlays = makeOverlays();
    // @ts-expect-error - test double
    const commands = buildCommands(store, makeRf(), overlays);
    commands.find((c) => c.id === "open-settings")!.run();
    expect(overlays.open).toHaveBeenCalledWith("settings", "dialog");
    commands.find((c) => c.id === "open-view")!.run();
    expect(overlays.open).toHaveBeenCalledWith("view", "popover");
    // ADR-020 stage 20.4: the Global Search palette entry.
    commands.find((c) => c.id === "open-global-search")!.run();
    expect(overlays.open).toHaveBeenCalledWith("global-search", "dialog");
  });

  it("add-pin computes the viewport center and calls addPin", () => {
    const store = makeStore();
    // @ts-expect-error - test double
    const commands = buildCommands(store, makeRf(), makeOverlays());
    commands.find((c) => c.id === "add-pin")!.run();
    expect(store.addPin).toHaveBeenCalledTimes(1);
    expect(store.addPin).toHaveBeenCalledWith("Pin 1", 135, -24);
  });

  it("add-note is always enabled and calls addNote with the viewport center", () => {
    const store = makeStore();
    // @ts-expect-error - test double
    const commands = buildCommands(store, makeRf(), makeOverlays());
    const addNote = commands.find((c) => c.id === "add-note")!;
    expect(addNote.enabled()).toBe(true);
    addNote.run();
    expect(store.addNote).toHaveBeenCalledWith(135, -24);
  });

  it("create-frame/create-container are disabled with 0 or 1 selected nodes", () => {
    const store = makeStore([{ id: "n0", x: 0, y: 0, title: "A", kind: "placeholder" }]);
    // @ts-expect-error - test double
    const noneSelected = buildCommands(store, makeRf([{ id: "n0", selected: false }]), makeOverlays());
    expect(noneSelected.find((c) => c.id === "create-frame")!.enabled()).toBe(false);
    expect(noneSelected.find((c) => c.id === "create-container")!.enabled()).toBe(false);

    // @ts-expect-error - test double
    const oneSelected = buildCommands(store, makeRf([{ id: "n0", selected: true }]), makeOverlays());
    expect(oneSelected.find((c) => c.id === "create-frame")!.enabled()).toBe(false);
    expect(oneSelected.find((c) => c.id === "create-container")!.enabled()).toBe(false);
  });

  it("create-frame is enabled with 2+ selected nodes and calls createFrame with their ids", () => {
    const store = makeStore();
    const rf = makeRf([
      { id: "n0", selected: true },
      { id: "n1", selected: true },
      { id: "n2", selected: false },
    ]);
    // @ts-expect-error - test double
    const commands = buildCommands(store, rf, makeOverlays());
    const createFrame = commands.find((c) => c.id === "create-frame")!;
    expect(createFrame.enabled()).toBe(true);
    createFrame.run();
    expect(store.createFrame).toHaveBeenCalledWith(["n0", "n1"]);
  });

  it("create-container is enabled with 2+ selected nodes and calls createContainer with their ids", () => {
    const store = makeStore();
    const rf = makeRf([
      { id: "n0", selected: true },
      { id: "n1", selected: true },
    ]);
    // @ts-expect-error - test double
    const commands = buildCommands(store, rf, makeOverlays());
    const createContainer = commands.find((c) => c.id === "create-container")!;
    expect(createContainer.enabled()).toBe(true);
    createContainer.run();
    expect(store.createContainer).toHaveBeenCalledWith(["n0", "n1"]);
  });

  it("collapse-all-nodes/expand-all-nodes are disabled when the scene has zero chat/conversation/html nodes, even with other node kinds present", () => {
    const store = makeStore([
      { id: "n0", x: 0, y: 0, title: "A", kind: "code" },
      { id: "n1", x: 0, y: 0, title: "B", kind: "frame" },
    ]);
    // @ts-expect-error - test double
    const commands = buildCommands(store, makeRf(), makeOverlays());
    expect(commands.find((c) => c.id === "collapse-all-nodes")!.enabled()).toBe(false);
    expect(commands.find((c) => c.id === "expand-all-nodes")!.enabled()).toBe(false);
  });

  it("collapse-all-nodes/expand-all-nodes enable once a chat node exists and each run() calls the matching store method once", () => {
    const store = makeStore([{ id: "n0", x: 0, y: 0, title: "A", kind: "chat" }]);
    // @ts-expect-error - test double
    const commands = buildCommands(store, makeRf(), makeOverlays());

    const collapseAll = commands.find((c) => c.id === "collapse-all-nodes")!;
    expect(collapseAll.enabled()).toBe(true);
    collapseAll.run();
    expect(store.collapseAllNodes).toHaveBeenCalledTimes(1);

    const expandAll = commands.find((c) => c.id === "expand-all-nodes")!;
    expect(expandAll.enabled()).toBe(true);
    expandAll.run();
    expect(store.expandAllNodes).toHaveBeenCalledTimes(1);
  });

  it("new-chat is always enabled and calls store.newChat (R7.5a)", () => {
    // Empty scene -> R7.5c's confirm is skipped entirely, so this still
    // reaches newChat without any modal.
    const store = makeStore();
    // @ts-expect-error - test double
    const commands = buildCommands(store, makeRf(), makeOverlays());
    const newChat = commands.find((c) => c.id === "new-chat")!;
    expect(newChat.enabled()).toBe(true);
    newChat.run();
    expect(store.newChat).toHaveBeenCalledTimes(1);
  });

  it("save-chat is always enabled and calls store.saveChat (R7.5c)", () => {
    const store = makeStore();
    // @ts-expect-error - test double
    const commands = buildCommands(store, makeRf(), makeOverlays());
    const save = commands.find((c) => c.id === "save-chat")!;
    expect(save.name).toBe("Save chat");
    expect(save.enabled()).toBe(true);
    save.run();
    expect(store.saveChat).toHaveBeenCalledTimes(1);
  });

  it("focus-selection is disabled with no selection and calls fitView scoped to the selected ids when run (R7.5a)", () => {
    const store = makeStore([
      { id: "n0", x: 0, y: 0, title: "A", kind: "placeholder" },
      { id: "n1", x: 0, y: 0, title: "B", kind: "placeholder" },
    ]);
    const noneSelected = makeRf([{ id: "n0" }, { id: "n1" }]);
    // @ts-expect-error - test double
    const disabled = buildCommands(store, noneSelected, makeOverlays());
    expect(disabled.find((c) => c.id === "focus-selection")!.enabled()).toBe(false);

    const rf = makeRf([
      { id: "n0", selected: true },
      { id: "n1", selected: false },
    ]);
    // @ts-expect-error - test double
    const commands = buildCommands(store, rf, makeOverlays());
    const focusSelection = commands.find((c) => c.id === "focus-selection")!;
    expect(focusSelection.enabled()).toBe(true);
    focusSelection.run();
    expect(rf.fitView).toHaveBeenCalledWith({ nodes: [{ id: "n0" }], duration: 200 });
  });

  it("export-canvas-png is disabled with an empty scene and enabled once nodes exist (R6.8)", () => {
    // exportCanvasAsPng itself is fully unit-tested in exportCanvasPng.test.ts
    // (including the html-to-image mock) - this confirms the command is wired
    // to the same hasNodes gate fit-all/organize-nodes already use.
    // @ts-expect-error - test double
    const empty = buildCommands(makeStore([]), makeRf(), makeOverlays());
    const exportEmpty = empty.find((c) => c.id === "export-canvas-png")!;
    expect(exportEmpty.name).toBe("Export canvas as PNG");
    expect(exportEmpty.enabled()).toBe(false);

    const nodeList = [{ id: "n0", x: 0, y: 0, title: "A", kind: "placeholder" }];
    // @ts-expect-error - test double
    const withNodes = buildCommands(makeStore(nodeList), makeRf([{ id: "n0" }]), makeOverlays());
    const exportWithNodes = withNodes.find((c) => c.id === "export-canvas-png")!;
    expect(exportWithNodes.enabled()).toBe(true);
  });

  it("export-canvas-png's run() actually invokes exportCanvasAsPng with the instance and background token", async () => {
    // Audit finding: this used to assert `expect(() => run()).not.toThrow()`,
    // which is vacuous - run() `void`s a call to an async function, and an
    // async function never throws synchronously, so it held for EVERY
    // implementation including `run: () => {}` (verified by mutation: the
    // command could be wired to nothing at all and the suite stayed green).
    exportCanvasAsPngMock.mockClear();
    const rf = makeRf([{ id: "n0" }]);
    const nodeList = [{ id: "n0", x: 0, y: 0, title: "A", kind: "placeholder" }];
    // @ts-expect-error - test double
    const commands = buildCommands(makeStore(nodeList), rf, makeOverlays());

    commands.find((c) => c.id === "export-canvas-png")!.run();

    // run() now reaches exportCanvasAsPng through a dynamic import, so the
    // call lands a microtask later. waitFor keeps the assertion real - it
    // still fails if the command is wired to nothing, which is the whole
    // point of the note above.
    await vi.waitFor(() => expect(exportCanvasAsPngMock).toHaveBeenCalledOnce());
    // ADR-011 stage 11.2: a 3rd arg now threads store.setExportInProgress
    // through so exportCanvasAsPng can suspend onlyRenderVisibleElements for
    // the capture's duration - see that module's own doc. Asserted as
    // "any function" rather than a specific reference since it's a fresh
    // arrow closure over `store` on every run(), not a stable callback.
    expect(exportCanvasAsPngMock).toHaveBeenCalledWith(rf, "--gl-graph-canvas", expect.any(Function));
  });

  // ADR-021 stage 21.5: the two branch agents were reachable ONLY by
  // keyboard shortcut - absent from this palette and every menu.
  it("registers compare-branches and synthesize-branches, gated on a 2+ selection", () => {
    const store = makeStore([
      { id: "n0", x: 0, y: 0, title: "A", kind: "chat" },
      { id: "n1", x: 0, y: 0, title: "B", kind: "chat" },
    ]);
    // @ts-expect-error - test double
    const oneSelected = buildCommands(store, makeRf([{ id: "n0", selected: true }]), makeOverlays());
    expect(oneSelected.find((c) => c.id === "compare-branches")!.enabled()).toBe(false);
    expect(oneSelected.find((c) => c.id === "synthesize-branches")!.enabled()).toBe(false);

    const rf = makeRf([
      { id: "n0", selected: true },
      { id: "n1", selected: true },
    ]);
    // @ts-expect-error - test double
    const twoSelected = buildCommands(store, rf, makeOverlays());
    expect(twoSelected.find((c) => c.id === "compare-branches")!.enabled()).toBe(true);
    expect(twoSelected.find((c) => c.id === "synthesize-branches")!.enabled()).toBe(true);
  });

  it("compare-branches forwards the selected ids to the store", () => {
    const store = makeStore([
      { id: "n0", x: 0, y: 0, title: "A", kind: "chat" },
      { id: "n1", x: 0, y: 0, title: "B", kind: "chat" },
    ]);
    const rf = makeRf([
      { id: "n0", selected: true, type: "chat" },
      { id: "n1", selected: true, type: "chat" },
    ]);
    // @ts-expect-error - test double
    const commands = buildCommands(store, rf, makeOverlays());

    commands.find((c) => c.id === "compare-branches")!.run();

    expect(store.compareBranches).toHaveBeenCalledWith(["n0", "n1"]);
  });

  it("synthesize-branches STAGES the selection rather than firing immediately", () => {
    // The palette and the keyboard shortcut share one implementation
    // (canvas/branchActions.ts) precisely so this non-obvious behavior -
    // and its guards - cannot drift between the two surfaces.
    const store = makeStore([
      { id: "n0", x: 0, y: 0, title: "A", kind: "chat" },
      { id: "n1", x: 0, y: 0, title: "B", kind: "chat" },
    ]);
    const rf = makeRf([
      { id: "n0", selected: true, type: "chat" },
      { id: "n1", selected: true, type: "chat" },
    ]);
    // @ts-expect-error - test double
    const commands = buildCommands(store, rf, makeOverlays());

    commands.find((c) => c.id === "synthesize-branches")!.run();

    expect(store.setSynthesizeTargetNodeIds).toHaveBeenCalledWith(["n0", "n1"]);
  });

  it("synthesize-branches refuses a non-chat selection with an explanation", () => {
    const store = makeStore([
      { id: "n0", x: 0, y: 0, title: "A", kind: "chat" },
      { id: "n1", x: 0, y: 0, title: "B", kind: "code" },
    ]);
    const rf = makeRf([
      { id: "n0", selected: true, type: "chat" },
      { id: "n1", selected: true, type: "code" },
    ]);
    // @ts-expect-error - test double
    const commands = buildCommands(store, rf, makeOverlays());

    commands.find((c) => c.id === "synthesize-branches")!.run();

    expect(store.setSynthesizeTargetNodeIds).not.toHaveBeenCalled();
    expect(store.showInfoNotification).toHaveBeenCalled();
  });
});

// A command registry cannot use hooks, so its confirmation is injected from
// the eagerly mounted quick switcher and remains async/non-blocking.
describe("requestNewChat", () => {
  it("skips confirmation only when nothing is on the never-saved canvas", async () => {
    const store = makeStore([]);
    const confirmFn = vi.fn().mockResolvedValue(true);
    // @ts-expect-error - test double
    await requestNewChat(store, confirmFn);
    expect(confirmFn).not.toHaveBeenCalled();
    expect(store.newChat).toHaveBeenCalledTimes(1);
  });

  it("requires consent for an unsaved pin-only canvas", async () => {
    const store = makeStore([], false, [{ id: "p1", title: "Waypoint", note: "Review", x: 20, y: 40 }]);
    const confirmFn = vi.fn().mockResolvedValueOnce(false).mockResolvedValueOnce(true);
    // @ts-expect-error - test double
    await requestNewChat(store, null);
    // @ts-expect-error - test double
    await requestNewChat(store, confirmFn);
    expect(store.newChat).not.toHaveBeenCalled();
    // @ts-expect-error - test double
    await requestNewChat(store, confirmFn);
    expect(confirmFn).toHaveBeenCalledTimes(2);
    expect(store.newChat).toHaveBeenCalledOnce();
  });

  it("asks before leaving an investigation with only a question", async () => {
    const store = makeStore();
    store.getScene().investigation = { question: "Which database?", successCriteria: "",
      items: [], links: [], affectedNodeIds: [], runnableNodeIds: [] };
    const confirmFn = vi.fn().mockResolvedValue(false);
    // @ts-expect-error - test double
    await requestNewChat(store, confirmFn);
    expect(confirmFn).toHaveBeenCalledOnce();
    expect(store.newChat).not.toHaveBeenCalled();
  });

  it("asks even when a previously saved chat has an empty canvas", async () => {
    const store = makeStore([], true);
    const confirmFn = vi.fn().mockResolvedValue(false);
    // @ts-expect-error - test double
    await requestNewChat(store, confirmFn);
    expect(confirmFn).toHaveBeenCalledOnce();
    expect(store.newChat).not.toHaveBeenCalled();
  });

  it("uses the nested kit confirm options before changing a populated canvas", async () => {
    const store = makeStore([{ id: "n0", x: 0, y: 0, title: "A", kind: "chat" }]);
    const confirmFn = vi.fn().mockResolvedValue(true);
    // @ts-expect-error - test double
    await requestNewChat(store, confirmFn);
    expect(confirmFn).toHaveBeenCalledWith({
      title: "Start a new chat?",
      body: "Your current edits will be saved before switching.",
      confirmLabel: "Start new chat",
    });
    expect(store.newChat).toHaveBeenCalledOnce();
  });

  it("never clears a populated canvas when confirmation is declined or absent", async () => {
    const store = makeStore([{ id: "n0", x: 0, y: 0, title: "A", kind: "chat" }]);
    const confirmFn = vi.fn().mockResolvedValue(false);
    // @ts-expect-error - test double
    await requestNewChat(store, confirmFn);
    // @ts-expect-error - test double
    await requestNewChat(store, null);
    expect(confirmFn).toHaveBeenCalledOnce();
    expect(store.newChat).not.toHaveBeenCalled();
  });
});
