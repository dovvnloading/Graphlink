import { createContext, useCallback, useContext, useMemo, useSyncExternalStore, type ReactNode } from "react";
import type { SceneStore } from "../canvas/sceneStore";
import { useOverlays } from "../overlays/overlays";
import { Button } from "../ui/Button";
import { Icon } from "../ui/icons/Icon";
import { investigationRoles, reviewLabels } from "./investigationPresentation";
import "./InvestigationCanvas.css";

type CanvasContext = { store: SceneStore; openItem: (nodeId: string) => void };
const InvestigationContext = createContext<CanvasContext | null>(null);
const noSubscribe = () => () => {};

/** Stable context; only the small node badges subscribe to review changes. */
export function InvestigationCanvasProvider({ store, children }: { store: SceneStore; children: ReactNode }) {
  const { open } = useOverlays();
  const openItem = useCallback((nodeId: string) => {
    store.setSelectedNodeId(nodeId);
    open("investigation", "dialog");
  }, [store, open]);
  const value = useMemo(() => ({ store, openItem }), [store, openItem]);
  return <InvestigationContext.Provider value={value}>{children}</InvestigationContext.Provider>;
}

/** A primitive snapshot avoids rerendering unrelated content or badges. */
export function InvestigationNodeBadge({ nodeId }: { nodeId: string | null }) {
  const context = useContext(InvestigationContext);
  const snapshot = useCallback(() => {
    const item = nodeId && context?.store.getScene().investigation?.items.find(row => row.nodeId === nodeId);
    return item ? `${item.role}|${item.reviewStatus}` : "";
  }, [context, nodeId]);
  const value = useSyncExternalStore(context?.store.subscribe ?? noSubscribe, snapshot);
  if (!value || !context || !nodeId) return null;
  const [role, status] = value.split("|");
  const roleInfo = investigationRoles.find(option => option.value === role);
  const label = status === "needs_review" ? reviewLabels.needs_review
    : status === "current" ? "Inputs unchanged" : reviewLabels.unreviewed;
  return <Button size="sm" variant="ghost" className="investigation-node-badge nodrag nopan"
    aria-label={`Inspect ${roleInfo?.label.toLowerCase() ?? "investigation item"}: ${label.toLowerCase()}`}
    onClick={event => { event.stopPropagation(); context.openItem(nodeId); }}>
    <Icon name={roleInfo?.icon ?? "node-note"} size="xs" />
    <span>{roleInfo?.label ?? "Investigation item"}</span>
    <span className="investigation-node-review" data-review-status={status}>
      {status === "needs_review" && <Icon name="status-stale" size="xs" />}
      {label}
    </span>
  </Button>;
}
