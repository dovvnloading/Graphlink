import { ReactFlowProvider } from "@xyflow/react";
import { act, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { validateSceneState, type InvestigationItemRow, type InvestigationStateRow, type SceneState } from "../../lib/bridge-core/generated/scene-state";
import { makeRequestOnlyTransport } from "../../lib/ws/transport.testUtils";
import * as download from "../canvas/downloadTextFile";
import { SceneStore, initialSceneState } from "../canvas/sceneStore";
import { OverlayProvider, useOverlays } from "../overlays/overlays";
import { ConfirmDialog } from "../ui/ConfirmDialog";
import { InvestigationDialog } from "./InvestigationDialog";

function item(nodeId: string, role: InvestigationItemRow["role"], title: string, contentPreview: string,
  extra: Partial<InvestigationItemRow> = {}): InvestigationItemRow {
  return { nodeId, role, title, contentPreview, sourceLabel: "", sourceUrl: "", sourceExcerpt: "",
    reviewStatus: "unreviewed", changedNodeIds: [], missingNodeIds: [], reviewedAt: "", reviewNote: "",
    currentFingerprint: "fingerprint-" + nodeId, blockedReasons: [], reviewHistory: [], ...extra };
}

function investigation(extra: Partial<InvestigationStateRow> = {}): InvestigationStateRow {
  return { question: "Should we migrate?", successCriteria: "Compare costs and concurrency.",
    items: [item("a", "assumption", "Concurrent users", "5 concurrent users"),
      item("c", "conclusion", "Keep SQLite", "SQLite is sufficient under the current assumption.")],
    links: [{ id: "link-a-c", sourceId: "a", targetId: "c", relation: "depends_on" }],
    affectedNodeIds: [], runnableNodeIds: [], ...extra };
}

function makeScene(state: InvestigationStateRow | null, extraNodes: Array<Record<string, unknown>> = []): SceneState {
  const result = validateSceneState({ ...initialSceneState, investigation: state,
    nodes: [...(state?.items ?? []).map(value => ({ id: value.nodeId, kind: "note", title: value.title,
      content: value.contentPreview, x: 0, y: 0 })), ...extraNodes] });
  if (!result.ok) throw new Error(result.errors.join("\n"));
  return result.value;
}

function OpenInvestigation() {
  const overlays = useOverlays();
  return <><button type="button" onClick={() => overlays.open("investigation", "dialog")}>Open investigation</button>
    <output data-testid="active-overlay">{overlays.openSurface}</output></>;
}

function setup(state: InvestigationStateRow | null = investigation(), selected?: string, extraNodes: Array<Record<string, unknown>> = []) {
  const user = userEvent.setup();
  const { transport, request } = makeRequestOnlyTransport();
  request.mockResolvedValue(undefined);
  const store = new SceneStore(transport);
  let scene = makeScene(state, extraNodes);
  vi.spyOn(store, "getScene").mockImplementation(() => scene);
  if (selected) store.setSelectedNodeId(selected);
  const view = render(<OverlayProvider><ReactFlowProvider><OpenInvestigation />
    <InvestigationDialog store={store} /><ConfirmDialog />
  </ReactFlowProvider></OverlayProvider>);
  let change = 0;
  function update(next: SceneState) {
    act(() => { scene = next; store.setSelectedNodeId("notification-" + (++change)); });
  }
  return { user, request, store, update, view };
}

async function open(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole("button", { name: "Open investigation" }));
  return screen.findByRole("dialog", { name: "Investigation" });
}

describe("Investigation workbench", () => {
  it("creates a question-first guided investigation without starting AI or execution", async () => {
    const { user, request } = setup(null);
    await open(user);
    const create = screen.getByRole("button", { name: "Create investigation" });
    expect(create).toBeDisabled();
    await user.type(screen.getByRole("textbox", { name: "Investigation question" }), "Which database fits?");
    await user.type(screen.getByRole("textbox", { name: "What would a useful answer establish?" }), "Measured concurrency.");
    await user.click(create);
    expect(request).toHaveBeenCalledExactlyOnceWith("scene", "startInvestigation", ["Which database fits?", "Measured concurrency.", "starter", "", ""]);
  });

  it("opens the deterministic worked example without requiring a model", async () => {
    const { user, request } = setup(null);
    await open(user);
    await user.click(screen.getByRole("button", { name: "Try a worked example" }));
    expect(request).toHaveBeenCalledExactlyOnceWith("scene", "startInvestigation", [
      "Which option fits our monthly budget?", "Compare monthly totals and revisit the recommendation when a cost assumption changes.", "example", "", "",
    ]);
  });

  it("asks before replacing a typed question with the worked example", async () => {
    const { user, request } = setup(null);
    await open(user);
    const question = screen.getByRole("textbox", { name: "Investigation question" });
    await user.type(question, "My own question?");
    const example = screen.getByRole("button", { name: "Try a worked example" });
    await user.click(example);
    expect(request).not.toHaveBeenCalled();
    await user.keyboard("{Escape}");
    expect(question).toHaveValue("My own question?");
    await user.click(example);
    await user.click(screen.getByRole("button", { name: "Use example" }));
    expect(request).toHaveBeenCalledOnce();
  });

  it("fences question edits against both original fields and retains a rejected draft", async () => {
    const original = investigation();
    const { user, request, update } = setup(original);
    await open(user);
    await user.click(screen.getByRole("button", { name: "Edit question" }));
    const field = screen.getByRole("textbox", { name: "Investigation question" });
    await user.clear(field);
    await user.type(field, "Migrate this year?");
    update(makeScene(investigation({ successCriteria: "Compare risk" })));
    request.mockRejectedValueOnce(new Error("Question changed."));
    await user.click(screen.getByRole("button", { name: "Save question" }));
    expect(request).toHaveBeenCalledExactlyOnceWith("scene", "startInvestigation", [
      "Migrate this year?", original.successCriteria, "blank", original.question, original.successCriteria,
    ]);
    expect(await screen.findByRole("alert")).toHaveTextContent("Question changed.");
    expect(field).toHaveValue("Migrate this year?");
  });

  it("guards only dirty edits on Escape, scrim and close, then releases the guard after save", async () => {
    const { user, request } = setup(investigation({ sessionKey: "test" }));
    const panel = await open(user);
    await user.click(screen.getByRole("button", { name: "Edit text" }));
    const field = screen.getByRole("textbox", { name: "Item content" });
    await user.type(field, " measured");
    const close = screen.getByRole("button", { name: "Close Investigation" });
    for (const dismiss of [() => user.keyboard("{Escape}"), () => user.click(close), () => user.click(panel.parentElement!)]) {
      await dismiss();
      const warning = await screen.findByRole("dialog", { name: "Discard unsaved edits?" });
      await user.click(within(warning).getByRole("button", { name: "Keep editing" }));
      expect(field).toHaveValue("5 concurrent users measured");
      expect(request).not.toHaveBeenCalled();
    }
    await user.click(screen.getByRole("button", { name: "Save text" }));
    expect(request).toHaveBeenCalledOnce();
    await user.click(close);
    expect(screen.queryByRole("dialog")).toBeNull();
  });

  it("allows explicitly discarding a question and keeps nested select Escape local", async () => {
    const { user, request } = setup(null);
    await open(user);
    await user.type(screen.getByRole("textbox", { name: "Investigation question" }), "Unfinished question");
    await user.click(screen.getByRole("button", { name: "Starting structure" }));
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("dialog", { name: "Discard unsaved edits?" })).toBeNull();
    await user.keyboard("{Escape}");
    await user.click(await screen.findByRole("button", { name: "Discard edits" }));
    expect(screen.queryByRole("dialog")).toBeNull();
    expect(request).not.toHaveBeenCalled();
  });

  it("opens the canvas-selected item and records an explicit fingerprint-fenced review", async () => {
    const { user, request } = setup(investigation(), "c");
    await open(user);
    const detail = screen.getByRole("region", { name: "Investigation item detail" });
    expect(within(detail).getByRole("heading", { name: "Keep SQLite" })).toBeVisible();
    await user.type(screen.getByRole("textbox", { name: "Review note" }), "Checked the current input; load test remains open.");
    await user.click(screen.getByRole("button", { name: "Record review" }));
    expect(request).toHaveBeenCalledExactlyOnceWith("scene", "reviewInvestigationItem", ["c", "fingerprint-c", "Checked the current input; load test remains open."]);
    expect(within(detail).getByText("Unreviewed")).toBeVisible();
    expect(screen.getByText(/freshness; it is not a claim of factual correctness/)).toBeVisible();
  });

  it("keeps a failed review and its note visible without claiming success", async () => {
    const { user, request } = setup(investigation(), "c");
    request.mockRejectedValueOnce(new Error("Inputs changed. Inspect the latest evidence and try again."));
    await open(user);
    await user.type(screen.getByRole("textbox", { name: "Review note" }), "My review draft");
    await user.click(screen.getByRole("button", { name: "Record review" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("Inputs changed");
    expect(screen.getByRole("textbox", { name: "Review note" })).toHaveValue("My review draft");
    expect(screen.queryByText("Reviewed · inputs unchanged")).toBeNull();
  });

  it("keeps draft reviews per item and requires checking any inputs that changed while drafting", async () => {
    const { user, request, update } = setup(investigation(), "c");
    await open(user);
    const note = () => screen.getByRole("textbox", { name: "Review note" });
    await user.type(note(), "Checked the workload.");
    await user.click(screen.getByRole("button", { name: "Assumption: Concurrent users" }));
    expect(note()).toHaveValue("");
    const changed = investigation();
    changed.items[1].currentFingerprint = "new-costs";
    update(makeScene(changed));
    await user.click(screen.getByRole("button", { name: "Conclusion: Keep SQLite" }));
    expect(note()).toHaveValue("Checked the workload.");
    await user.type(note(), " Again.");
    const record = screen.getByRole("button", { name: "Record review" });
    expect(record).toBeDisabled();
    expect(request).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "I checked the updated inputs" }));
    await user.click(record);
    expect(request).toHaveBeenCalledExactlyOnceWith("scene", "reviewInvestigationItem", ["c", "new-costs", "Checked the workload. Again."]);
    expect(note()).toHaveValue("");
  });

  it("protects review history when an item changes during removal confirmation", async () => {
    const { user, request, update } = setup();
    await open(user);
    await user.click(screen.getByRole("button", { name: "Remove from investigation" }));
    const confirm = await screen.findByRole("dialog", { name: "Remove item from investigation?" });
    const changed = investigation();
    changed.items[0].reviewedAt = "2026-12-10T14:00:00Z";
    update(makeScene(changed));
    request.mockRejectedValueOnce(new Error("This item has a newer review."));
    await user.click(within(confirm).getByRole("button", { name: "Remove item" }));
    expect(await screen.findByRole("alert")).toHaveTextContent("newer review");
    expect(request).toHaveBeenCalledExactlyOnceWith("scene", "removeInvestigationItem", ["a", "fingerprint-a", ""]);
  });

  it("keeps a draft through Graph Runner and requires checking the recalculated inputs", async () => {
    const state = investigation({ sessionKey: "graph-a", runnableNodeIds: ["a"] });
    state.items[1].itemKey = "conclusion";
    const { user, update, request } = setup(state, "c");
    await open(user);
    const note = () => screen.getByRole("textbox", { name: "Review note" });
    await user.type(note(), "First comparison");
    await user.click(screen.getByRole("button", { name: "Preview affected steps" }));
    expect(screen.getByTestId("active-overlay")).toHaveTextContent("graph-runner");
    const updated = structuredClone(state);
    updated.items[1].currentFingerprint = "recomputed";
    updated.runnableNodeIds = [];
    update(makeScene(updated));
    await open(user);
    await user.click(screen.getByRole("button", { name: "Conclusion: Keep SQLite" }));
    expect(note()).toHaveValue("First comparison");
    expect(screen.getByRole("button", { name: "Record review" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "I checked the updated inputs" }));
    await user.click(screen.getByRole("button", { name: "Record review" }));
    expect(request).toHaveBeenCalledExactlyOnceWith("scene", "reviewInvestigationItem", ["c", "recomputed", "First comparison"]);
    await user.keyboard("{Escape}");
    await open(user);
    await user.click(screen.getByRole("button", { name: "Conclusion: Keep SQLite" }));
    expect(note()).toHaveValue("");
  });

  it("keeps drafts in this session only, with an explicit discard action", async () => {
    const state = investigation({ sessionKey: "graph-a" });
    state.items[0].itemKey = "key-a";
    const { user, update, request } = setup(state);
    await open(user);
    const note = () => screen.getByRole("textbox", { name: "Review note" });
    await user.type(note(), "Draft A");
    await user.keyboard("{Escape}");
    await open(user);
    expect(note()).toHaveValue("Draft A");
    await user.click(screen.getByRole("button", { name: "Discard drafts" }));
    await user.keyboard("{Escape}");
    expect(note()).toHaveValue("Draft A");
    await user.click(screen.getByRole("button", { name: "Discard drafts" }));
    const dialog = await screen.findByRole("dialog", { name: "Discard unrecorded review notes?" });
    await user.click(within(dialog).getByRole("button", { name: "Discard" }));
    expect(note()).toHaveValue("");
    await user.type(note(), "Draft B");
    const reattached = structuredClone(state);
    reattached.items[0].itemKey = "key-b";
    update(makeScene(reattached));
    expect(note()).toHaveValue("");
    expect(screen.queryByText("Unsaved review note")).toBeNull();
    await user.type(note(), "Draft C");
    await user.click(screen.getByRole("button", { name: "Edit text" }));
    update(makeScene({ ...reattached, sessionKey: "graph-b" }));
    expect(screen.queryByRole("textbox", { name: "Item content" })).toBeNull();
    expect(note()).toHaveValue("");
    expect(request).not.toHaveBeenCalled();
  });

  it("keeps a pending review locked through close and reopen and restores the draft on failure", async () => {
    const { user, request } = setup(investigation({ sessionKey: "graph-a" }));
    let reject!: (reason: Error) => void;
    request.mockReturnValueOnce(new Promise((_, fail) => { reject = fail; }));
    await open(user);
    await user.type(screen.getByRole("textbox", { name: "Review note" }), "Waiting");
    await user.click(screen.getByRole("button", { name: "Record review" }));
    await user.keyboard("{Escape}");
    await open(user);
    const note = screen.getByRole("textbox", { name: "Review note" });
    expect(note).toBeDisabled();
    reject(new Error("Review was rejected."));
    expect(await screen.findByRole("alert")).toHaveTextContent("Review was rejected.");
    expect(note).toHaveValue("Waiting");
    expect(note).toBeEnabled();
    expect(request).toHaveBeenCalledOnce();
  });

  it("shows old and new inputs while preserving the prior conclusion and hands off only a preview", async () => {
    const state = investigation();
    state.items[0].contentPreview = "500 concurrent users";
    state.items[1] = { ...state.items[1], reviewStatus: "needs_review", changedNodeIds: ["a"],
      reviewedAt: "2026-11-15T12:00:00Z", reviewHistory: [{ reviewedAt: "2026-11-15T12:00:00Z", note: "Checked the baseline",
        fingerprint: "old", contentSnapshot: state.items[1].contentPreview, contentTruncated: false,
        inputSnapshots: [{ nodeId: "a", title: "Concurrent users", fingerprint: "old-a", contentSnapshot: "5 concurrent users",
          contentTruncated: false, sourceLabel: "", sourceUrl: "", sourceExcerpt: "" }] }] };
    state.affectedNodeIds = ["c"];
    state.runnableNodeIds = ["calculation"];
    const { user, store, request } = setup(state, "c");
    await open(user);
    const detail = screen.getByRole("region", { name: "Investigation item detail" });
    expect(within(detail).getAllByText(state.items[1].contentPreview)[0]).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Concurrent users" }));
    expect(within(detail).getByText("5 concurrent users")).toBeVisible();
    expect(within(detail).getByText("500 concurrent users")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Preview affected steps" }));
    expect(store.getGraphRunnerRequestedIds()).toEqual(["calculation"]);
    expect(store.getGraphRunnerRequestScope()).toBe("through");
    expect(screen.getByTestId("active-overlay")).toHaveTextContent("graph-runner");
    expect(request).not.toHaveBeenCalled();
  });

  it("offers a narrow preview for stale calculations before the first review", async () => {
    const state = investigation({ runnableNodeIds: ["a", "c"] });
    state.items[1].blockedReasons = ["Refresh calculations first."];
    const { user, store, request } = setup(state, "c");
    await open(user);
    expect(screen.getByRole("button", { name: "Record review" })).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Preview affected steps" }));
    expect(store.getGraphRunnerRequestedIds()).toEqual(["a", "c"]);
    expect(store.getGraphRunnerRequestScope()).toBe("through");
    expect(request).not.toHaveBeenCalled();
  });

  it("identifies an indirect reversal before and after review without inventing changes to unrelated links", async () => {
    const state = investigation();
    state.items.push(item("t", "evidence", "Load test", "Slow response"), item("d", "claim", "Unrelated", "Other claim"));
    state.links.push({ id: "t-a", sourceId: "t", targetId: "a", relation: "contradicts" },
      { id: "a-d", sourceId: "a", targetId: "d", relation: "supports" });
    const finding = state.items[1];
    finding.reviewStatus = "needs_review";
    finding.reviewHistory = [{ reviewedAt: "2026-12-09T12:00:00Z", fingerprint: "old", note: "Baseline",
      contentSnapshot: finding.contentPreview, contentTruncated: false, inputSnapshots: [state.items[0], state.items[2]].map(row => ({
        nodeId: row.nodeId, title: row.title, fingerprint: row.currentFingerprint, role: row.role, contentTruncated: false,
        sourceLabel: "", sourceUrl: "", sourceExcerpt: "", contentSnapshot: row.contentPreview,
      })), relationshipSnapshots: [state.links[0], { sourceId: "t", targetId: "a", relation: "supports" }] }];
    const { user } = setup(state, "c");
    await open(user);
    const changes = screen.getByRole("list", { name: "Relationship changes" });
    expect(changes).toHaveTextContent("Removed Load test supports Concurrent users");
    expect(changes).toHaveTextContent("Added Load test contradicts Concurrent users");
    expect(changes).not.toHaveTextContent("Unrelated");
    await user.click(screen.getByRole("button", { name: "Inspect inputs (2)" }));
    const inputs = screen.getByRole("region", { name: "Inspect inputs (2)" });
    expect(inputs).toHaveTextContent("Slow response");
    expect(inputs).not.toHaveTextContent("Other claim");
    await user.click(screen.getByRole("button", { name: "Review history (1)" }));
    await user.click(screen.getByRole("button", { name: "Recorded relationships (2)" }));
    const old = screen.getByRole("region", { name: "Recorded relationships (2)" });
    expect(old).toHaveTextContent("Load test supports Concurrent users");
    expect(old).not.toHaveTextContent("contradicts");
  });

  it("shows the latest recorded context and source even when the clock went backwards", async () => {
    const state = investigation();
    const latest = { reviewedAt: "2026-12-09T08:00:00Z", note: "", fingerprint: "old",
      contentSnapshot: "Last saved wording", contentTruncated: false, inputSnapshots: [],
      role: "hypothesis", sourceLabel: "Original report", sourceExcerpt: "Old limit",
      question: "Prior question?", successCriteria: "Prior criteria" };
    Object.assign(state.items[1], { reviewStatus: "needs_review", changedNodeIds: ["c"],
      reviewedAt: latest.reviewedAt, sourceLabel: "Updated report",
      reviewHistory: [latest, { ...latest, reviewedAt: "2026-12-10T08:00:00Z", contentSnapshot: "Older wording" }] });
    const { user } = setup(state, "c");
    await open(user);
    const changes = within(screen.getByRole("region", { name: "Changed inputs" }));
    expect(changes.getByText(/Prior question/)).toBeVisible();
    expect(changes.getByText(/Prior criteria/)).toBeVisible();
    expect(changes.getByText(/Hypothesis/)).toBeVisible();
    await user.click(changes.getByRole("button", { name: "Keep SQLite" }));
    expect(changes.getByText("Last saved wording")).toBeVisible();
    expect(changes.getByText("Original report")).toBeVisible();
    expect(changes.getByText("Updated report")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Review history (2)" }));
    expect(screen.getAllByText("Old limit")).toHaveLength(3);
  });

  it("distinguishes an unlinked input from a missing canvas node without leaking its live text", async () => {
    const state = investigation({ links: [] });
    Object.assign(state.items[1], { reviewStatus: "needs_review", changedNodeIds: ["a"] });
    const { user } = setup(state, "c");
    await open(user);
    const changes = within(screen.getByRole("region", { name: "Changed inputs" }));
    await user.click(changes.getByRole("button", { name: "Concurrent users" }));
    expect(changes.getByText("Removed input")).toBeVisible();
    expect(changes.queryByText("5 concurrent users")).toBeNull();
  });

  it("blocks review until missing or stale computed inputs are resolved", async () => {
    const state = investigation();
    state.items[1].blockedReasons = ["Run the stale cost calculation before reviewing."];
    const { user, request } = setup(state, "c");
    await open(user);
    expect(screen.getByRole("button", { name: "Record review" })).toBeDisabled();
    expect(screen.getByText("Resolve these items before reviewing")).toBeVisible();
    expect(request).not.toHaveBeenCalled();
  });

  it("guards a note edit against its original content and preserves a rejected draft", async () => {
    const { user, request, update, store } = setup();
    await open(user);
    await user.click(screen.getByRole("button", { name: "Edit text" }));
    await user.clear(screen.getByRole("textbox", { name: "Item content" }));
    await user.type(screen.getByRole("textbox", { name: "Item content" }), "500 concurrent users");
    const updated = makeScene(investigation());
    updated.nodes[0].content = "50 concurrent users";
    update(updated);
    request.mockRejectedValueOnce(new Error("This note changed while you were editing. Your draft is kept."));
    await user.click(screen.getByRole("button", { name: "Save text" }));
    expect(request).toHaveBeenCalledWith("scene", "setNoteContent", ["a", "500 concurrent users", "5 concurrent users"]);
    expect(await screen.findByRole("alert")).toHaveTextContent("note changed");
    expect(screen.getByRole("textbox", { name: "Item content" })).toHaveValue("500 concurrent users");
    expect(store.getScene().nodes[0].content).toBe("50 concurrent users");
  });

  it("keeps a text editor on the original node when a live update changes the review filter", async () => {
    const state = investigation();
    state.items[1].reviewStatus = "needs_review";
    const { user, request, update } = setup(state, "c");
    await open(user);
    await user.click(screen.getByRole("radio", { name: "Needs review (1)" }));
    await user.click(screen.getByRole("button", { name: "Edit text" }));
    const field = screen.getByRole("textbox", { name: "Item content" });
    await user.clear(field);
    await user.type(field, "My draft");
    expect(screen.getByRole("button", { name: "Edit question" })).toBeDisabled();
    const changed = investigation();
    changed.items[0].reviewStatus = "needs_review";
    update(makeScene(changed));
    expect(field).toHaveValue("My draft");
    await user.click(screen.getByRole("button", { name: "Save text" }));
    expect(request).toHaveBeenCalledExactlyOnceWith("scene", "setNoteContent", ["c", "My draft", state.items[1].contentPreview]);
  });

  it("routes table content to its existing canvas editor", async () => {
    const { user, store } = setup();
    store.getScene().nodes[0].isTableSource = true;
    await open(user);
    expect(screen.queryByRole("button", { name: "Edit text" })).toBeNull();
    expect(screen.getByRole("button", { name: "Show on canvas" })).toBeEnabled();
  });

  it("preserves source metadata drafts and fences them against a newer investigation", async () => {
    const { user, request, update } = setup();
    await open(user);
    await user.click(screen.getByRole("button", { name: "Edit details" }));
    await user.type(screen.getByRole("textbox", { name: "Source label" }), "Load-test log");
    await user.type(screen.getByRole("textbox", { name: "Source excerpt" }), "Measured concurrency: 500");
    const changed = investigation();
    changed.items[0].currentFingerprint = "a-new-input-version";
    changed.items[0].sourceLabel = "Newer provenance";
    update(makeScene(changed));
    request.mockRejectedValueOnce(new Error("Inputs changed while you were editing. Review the latest item before saving."));
    await user.click(screen.getByRole("button", { name: "Save details" }));
    expect(request).toHaveBeenCalledWith("scene", "setInvestigationItem", [
      "a", "assumption", "Load-test log", "", "Measured concurrency: 500", "fingerprint-a",
    ]);
    expect(await screen.findByRole("alert")).toHaveTextContent("Inputs changed");
    expect(screen.getByRole("textbox", { name: "Source label" })).toHaveValue("Load-test log");
    expect(screen.getByRole("textbox", { name: "Source excerpt" })).toHaveValue("Measured concurrency: 500");
  });

  it("creates directional semantic relationships without executing the graph", async () => {
    const state = investigation({ links: [] });
    const { user, request } = setup(state, "c");
    await open(user);
    await user.click(screen.getByRole("button", { name: "Add a relationship" }));
    await user.click(screen.getByRole("button", { name: "Relationship" }));
    await user.click(screen.getByRole("option", { name: "Is required by" }));
    expect(screen.getByText(/Changes to the source will flag this item/)).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Add relationship" }));
    expect(request).toHaveBeenCalledExactlyOnceWith("scene", "addInvestigationLink", ["a", "c", "depends_on"]);
  });

  it.each(["javascript:alert(1)", "https://example.org@other.example/"])("does not turn unsafe source %s into a clickable link", async sourceUrl => {
    const state = investigation();
    state.items[0].sourceUrl = sourceUrl;
    state.items[0].sourceLabel = "Untrusted source";
    const { user } = setup(state);
    await open(user);
    const source = screen.getByRole("region", { name: "Source reference" });
    expect(within(source).queryByRole("link")).toBeNull();
    expect(within(source).getByText("Untrusted source")).toBeVisible();
  });

  it("hands a challenge to the existing bounded copilot Builder", async () => {
    const { user, request } = setup(investigation(), "c");
    request.mockResolvedValueOnce("plan-new");
    await open(user);
    await user.click(screen.getByRole("button", { name: "Challenge conclusion" }));
    expect(request).toHaveBeenCalledOnce();
    const [topic, intent, args] = request.mock.calls[0];
    expect([topic, intent]).toEqual(["builder", "start"]);
    expect(args?.slice(1)).toEqual(["copilot", 12, 150000, 900, null, true]);
    expect(args?.[0]).toContain("Challenge the selected conclusion");
    expect(args?.[0]).toContain('"targetNodeId": "c"');
    expect(args?.[0]).toContain("Never invent a measurement");
  });

  it("exports the authoritative report rather than a client-reconstructed summary", async () => {
    const { user, request } = setup();
    request.mockResolvedValueOnce("# Saved investigation\n\nReview history\n");
    const save = vi.spyOn(download, "downloadTextFile").mockImplementation(() => {});
    try {
      await open(user);
      await user.click(screen.getByRole("button", { name: "Export report" }));
      await waitFor(() => expect(save).toHaveBeenCalledWith("# Saved investigation\n\nReview history\n", "graphlink-investigation.md"));
      expect(request).toHaveBeenCalledExactlyOnceWith("scene", "exportInvestigation", []);
    } finally { save.mockRestore(); }
  });

  it("attaches an existing canvas node without making a duplicate", async () => {
    const { user, request } = setup(investigation(), undefined, [{ id: "doc", title: "Test output", kind: "document", content: "Measured result", x: 0, y: 0 }]);
    await open(user);
    await user.click(screen.getByRole("button", { name: "Add an item" }));
    await user.click(screen.getByRole("radio", { name: "Existing canvas node" }));
    await user.click(screen.getByRole("button", { name: "Item role" }));
    await user.click(screen.getByRole("option", { name: "Evidence" }));
    await user.click(screen.getByRole("button", { name: "Add canvas node" }));
    expect(request).toHaveBeenCalledExactlyOnceWith("scene", "setInvestigationItem", ["doc", "evidence", "", "", ""]);
  });

  it("never silently attaches a different node when the selected node disappears", async () => {
    const a = { id: "old", title: "Original", kind: "document", x: 0, y: 0 };
    const b = { id: "new", title: "Different", kind: "document", x: 0, y: 0 };
    const { user, request, update } = setup(investigation(), undefined, [a, b]);
    await open(user);
    await user.click(screen.getByRole("button", { name: "Add an item" }));
    await user.click(screen.getByRole("radio", { name: "Existing canvas node" }));
    update(makeScene(investigation(), [b]));
    expect(screen.getByRole("button", { name: "Add canvas node" })).toBeDisabled();
    expect(request).not.toHaveBeenCalled();
  });
});
