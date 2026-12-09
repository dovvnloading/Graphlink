import { describe, expect, it } from "vitest";
import type { InvestigationItemRow, SceneState } from "../../lib/bridge-core/generated/scene-state";
import { initialSceneState } from "../canvas/sceneStore";
import { buildInvestigationGoal } from "./investigationPrompts";

function item(nodeId: string): InvestigationItemRow {
  return {
    nodeId, role: "conclusion", title: "A provisional result", contentPreview: "Evidence is still missing.",
    sourceLabel: "", sourceUrl: "", sourceExcerpt: "", reviewStatus: "unreviewed", changedNodeIds: [],
    missingNodeIds: [], reviewedAt: "", reviewNote: "", currentFingerprint: "fingerprint", blockedReasons: [], reviewHistory: [],
  };
}

function scene(items: InvestigationItemRow[] = [item("n1")]): SceneState {
  return { ...initialSceneState, investigation: {
    question: "Why is latency higher?", successCriteria: "Reproduce the cause", items,
    links: [], affectedNodeIds: [], runnableNodeIds: [],
  } };
}

describe("investigation Builder task", () => {
  it("gives the Builder actual investigation tools and requires a fresh read without treating model output as verified", () => {
    const goal = buildInvestigationGoal(scene());
    expect(goal).toContain("investigation.read first");
    expect(goal).toContain("investigation.create_item");
    expect(goal).toContain("investigation.link");
    expect(goal).toContain("unreviewed");
    expect(goal).toContain("Existing tool approvals and budgets apply");
    expect(goal).toContain('"question": "Why is latency higher?"');
    expect(goal).toContain('"nodeId": "n1"');
  });

  it("targets a selected conclusion and preserves the existing result", () => {
    const goal = buildInvestigationGoal(scene([item("n1"), item("n2")]), "n2");
    expect(goal).toContain("Challenge the selected conclusion");
    expect(goal).toContain("Preserve the existing conclusion");
    expect(goal).toContain('"targetNodeId": "n2"');
    expect(goal.indexOf('"nodeId": "n2"')).toBeLessThan(goal.indexOf('"nodeId": "n1"'));
  });

  it("bounds attached context and distinguishes omitted data", () => {
    const items = Array.from({ length: 50 }, (_, index) => ({ ...item(`n${index}`), contentPreview: "x".repeat(10000) }));
    const goal = buildInvestigationGoal(scene(items));
    expect(goal).toContain('"itemsOmitted": 26');
    expect(goal).toContain('"excerptTruncated": true');
    expect(goal).not.toContain("x".repeat(1601));
    expect(goal).not.toContain('"nodeId": "n24"');
  });

  it("refuses an absent investigation or deleted selected item", () => {
    expect(() => buildInvestigationGoal(initialSceneState)).toThrow("Start an investigation");
    expect(() => buildInvestigationGoal(scene(), "missing")).toThrow("no longer exists");
  });
});
