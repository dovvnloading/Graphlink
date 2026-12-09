import { act, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { validateSceneState, type SceneState } from "../../lib/bridge-core/generated/scene-state";
import { makeRequestOnlyTransport } from "../../lib/ws/transport.testUtils";
import { toFlowEdges } from "../canvas/SceneCanvas";
import { SceneStore, initialSceneState } from "../canvas/sceneStore";
import { OverlayProvider, useOverlays } from "../overlays/overlays";
import { InvestigationCanvasProvider, InvestigationNodeBadge } from "./InvestigationCanvasContext";

function scene(status: "current" | "needs_review" = "current"): SceneState {
  const validated = validateSceneState({ ...initialSceneState,
    nodes: [
      { id: "a", kind: "note", title: "Traffic", x: 0, y: 0, content: "500 concurrent users" },
      { id: "c", kind: "note", title: "Capacity", x: 500, y: 0, content: "Load testing is required" },
    ],
    investigation: {
      question: "Will it scale?", successCriteria: "Measure concurrent load", affectedNodeIds: [], runnableNodeIds: [],
      links: [{ id: "ac", sourceId: "a", targetId: "c", relation: "depends_on" }],
      items: [{ nodeId: "c", role: "conclusion", title: "Capacity", contentPreview: "Load testing is required",
        sourceLabel: "", sourceUrl: "", sourceExcerpt: "", reviewStatus: status, changedNodeIds: [], missingNodeIds: [],
        reviewedAt: "", reviewNote: "", currentFingerprint: "fingerprint", blockedReasons: [], reviewHistory: [] }],
    },
  });
  if (!validated.ok) throw new Error(validated.errors.join("\n"));
  return validated.value;
}

function Surface() {
  const overlays = useOverlays();
  return <output data-testid="surface">{overlays.openSurface}</output>;
}

describe("investigation canvas projection", () => {
  it("shows status on the tracked card, updates from the store, and opens its inspector", async () => {
    const { transport } = makeRequestOnlyTransport();
    const store = new SceneStore(transport);
    let current = scene();
    vi.spyOn(store, "getScene").mockImplementation(() => current);
    const user = userEvent.setup();
    render(<OverlayProvider><InvestigationCanvasProvider store={store}>
      <InvestigationNodeBadge nodeId="a" /><InvestigationNodeBadge nodeId="c" /><Surface />
    </InvestigationCanvasProvider></OverlayProvider>);
    expect(screen.getAllByRole("button")).toHaveLength(1);
    expect(screen.getByRole("button", { name: "Inspect conclusion: inputs unchanged" })).toBeVisible();
    act(() => { current = scene("needs_review"); store.setSelectedNodeId("a"); });
    await user.click(screen.getByRole("button", { name: "Inspect conclusion: needs review" }));
    expect(store.getSelectedNodeId()).toBe("c");
    expect(screen.getByTestId("surface")).toHaveTextContent("investigation");
  });

  it("does not decorate legacy cards or require a provider in isolated node views", () => {
    const { container } = render(<InvestigationNodeBadge nodeId="c" />);
    expect(container).toBeEmptyDOMElement();
  });

  it("projects labelled semantic edges without mutating structural or executable bindings", () => {
    const current = scene();
    const before = JSON.stringify(current);
    const edges = toFlowEdges(current, null);
    expect(edges).toHaveLength(1);
    expect(edges[0]).toMatchObject({
      id: "investigation:ac", source: "a", target: "c", data: { role: "investigation" }, deletable: false,
      ariaLabel: "Traffic is required by Capacity",
    });
    expect(JSON.stringify(current)).toBe(before);
    expect(current.edges).toEqual([]);
    expect(current.nodes.every(node => !node.textInputSourceId && !node.tableInputSourceId)).toBe(true);
  });

  it("does not draw a misleading connection to a missing or docked input", () => {
    const current = scene();
    expect(toFlowEdges({ ...current, nodes: current.nodes.slice(1) }, null)).toEqual([]);
    const docked = { ...current, nodes: current.nodes.map(node => node.id === "a" ? { ...node, isDocked: true } : node) };
    expect(toFlowEdges(docked, null)).toEqual([]);
  });
});
