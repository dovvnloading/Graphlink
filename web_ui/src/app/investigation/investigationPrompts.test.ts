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

  it("persists only a bounded index, without duplicating evidence, sources or review notes", () => {
    const items = Array.from({ length: 50 }, (_, index) => ({
      ...item(`n${index}`), contentPreview: "private body " + "x".repeat(10000),
      title: "private title", sourceLabel: "private label", sourceUrl: "https://example.org/?token=secret",
      sourceExcerpt: "private excerpt", reviewNote: "private note", missingNodeIds: ["private-id"],
    }));
    const goal = buildInvestigationGoal(scene(items));
    expect(goal).toContain('"itemsOmitted": 26');
    expect(goal).toContain('"contextTruncated": true');
    expect(goal).not.toMatch(/private|token=secret|contentExcerpt|sourceUrl|missingNodeIds/);
    expect(goal.length).toBeLessThan(6000);
    expect(goal).not.toContain('"nodeId": "n24"');
  });

  it("omits long planning fields whole, including text that expands when JSON encoded", () => {
    const state = scene();
    const investigation = { ...state.investigation!, question: "large field " + "x".repeat(4000),
      successCriteria: "escaped field " + "\n".repeat(1500) };
    const goal = buildInvestigationGoal({ ...state, investigation });
    expect(goal).toContain('"contextTruncated": true');
    expect(goal).toContain('"question": null');
    expect(goal).toContain('"successCriteria": null');
    expect(goal).not.toMatch(/large field|escaped field/);
    expect(goal).toContain("investigation.read first");
  });

  it("refuses an absent investigation or deleted selected item", () => {
    expect(() => buildInvestigationGoal(initialSceneState)).toThrow("Start an investigation");
    expect(() => buildInvestigationGoal(scene(), "missing")).toThrow("no longer exists");
  });
});
