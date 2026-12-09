import type { InvestigationItemRow, InvestigationLinkRow } from "../../lib/bridge-core/generated/scene-state";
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

export function roleLabel(role: InvestigationItemRow["role"]) {
  return investigationRoles.find(option => option.value === role)?.label ?? role;
}

export function safeSourceUrl(value: string): string | null {
  try {
    const url = new URL(value);
    return url.protocol === "https:" || url.protocol === "http:" ? url.href : null;
  } catch {
    return null;
  }
}

export function reviewDate(value: string): string {
  return value && Number.isFinite(Date.parse(value)) ? new Date(value).toLocaleString() : "Date unavailable";
}
