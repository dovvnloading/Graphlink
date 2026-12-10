import type { InvestigationItemRow, InvestigationLinkRow, InvestigationRelationshipSnapshotRow, InvestigationStateRow } from "../../lib/bridge-core/generated/scene-state";
import type { IconName } from "../ui/icons/registry";

export const investigationRoles: ReadonlyArray<{ value: InvestigationItemRow["role"]; label: string; icon: IconName }> = [
  { value: "question", label: "Question", icon: "help" },
  { value: "hypothesis", label: "Hypothesis", icon: "branch" },
  { value: "assumption", label: "Assumption", icon: "settings" },
  { value: "evidence", label: "Evidence", icon: "document-text" },
  { value: "experiment", label: "Experiment", icon: "flask" },
  { value: "claim", label: "Claim", icon: "chat" },
  { value: "conclusion", label: "Conclusion", icon: "flag" },
];

export const investigationRelations: ReadonlyArray<{ value: InvestigationLinkRow["relation"]; label: string }> = [
  { value: "supports", label: "Supports" },
  { value: "contradicts", label: "Contradicts" },
  { value: "depends_on", label: "Is required by" },
  { value: "tests", label: "Tests" },
];

export const reviewLabels: Record<InvestigationItemRow["reviewStatus"], string> = {
  current: "Reviewed · inputs unchanged",
  unreviewed: "Unreviewed",
  needs_review: "Needs review",
};

export function roleLabel(role: string) {
  return investigationRoles.find(option => option.value === role)?.label ?? role;
}

export function safeSourceUrl(value: string): string | null {
  try {
    const url = new URL(value);
    if (url.username || url.password) return null;
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch {
    return null;
  }
}

/** Follow direct and indirect influences without recursing into imported cycles. */
export function relatedItems(links: InvestigationLinkRow[], nodeId: string, direction: "upstream" | "downstream") {
  const adjacent = new Map<string, string[]>();
  for (const { sourceId, targetId } of links) {
    const from = direction === "upstream" ? targetId : sourceId;
    const to = direction === "upstream" ? sourceId : targetId;
    const neighbors = adjacent.get(from);
    if (neighbors) neighbors.push(to);
    else adjacent.set(from, [to]);
  }
  const found = new Set([nodeId]);
  for (const id of found) {
    for (const next of adjacent.get(id) ?? []) found.add(next);
  }
  return found;
}

export function relationshipText(link: InvestigationRelationshipSnapshotRow, titles: Map<string, string>) {
  const relation = investigationRelations.find(option => option.value === link.relation)?.label.toLowerCase();
  return [titles.get(link.sourceId) || "Missing input", relation, titles.get(link.targetId) || "Missing item"].join(" ");
}

/** Limit the comparison to the paths that actually informed this item.
 * Recreating the same connection gets a new ID without changing its meaning. */
export function relationshipChanges(item: InvestigationItemRow, state: InvestigationStateRow, upstream: Set<string>) {
  const previous = item.reviewHistory[0]?.relationshipSnapshots;
  if (!previous) return [];
  const current = state.links.filter(link => upstream.has(link.targetId));
  const key = (link: InvestigationRelationshipSnapshotRow) => JSON.stringify([link.sourceId, link.targetId, link.relation]);
  const before = new Set(previous.map(key));
  const after = new Set(current.map(key));
  const oldTitles = new Map(item.reviewHistory[0].inputSnapshots.map(input => [input.nodeId, input.title]));
  oldTitles.set(item.nodeId, item.title);
  const titles = new Map(state.items.map(input => [input.nodeId, input.title]));
  return [
    ...previous.filter(link => !after.has(key(link))).map(link => ({ action: "Removed", text: relationshipText(link, oldTitles) })),
    ...current.filter(link => !before.has(key(link))).map(link => ({ action: "Added", text: relationshipText(link, titles) })),
  ];
}

export function reviewDate(value: string): string {
  return value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString() : "Date unavailable";
}
