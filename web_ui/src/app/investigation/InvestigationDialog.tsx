import { useReactFlow } from "@xyflow/react";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { SceneStore } from "../canvas/sceneStore";
import { downloadTextFile } from "../canvas/downloadTextFile";
import { Dialog, useOverlays } from "../overlays/overlays";
import { motionDuration } from "../reducedMotion";
import { Button } from "../ui/Button";
import { EmptyState } from "../ui/EmptyState";
import { InlineAlert } from "../ui/InlineAlert";
import { SegmentedControl } from "../ui/SegmentedControl";
import { Icon } from "../ui/icons/Icon";
import { formatCount } from "../ui/format";
import { InvestigationDetail, InvestigationStatus } from "./InvestigationDetail";
import { InvestigationAddItem, InvestigationQuestionEditor, InvestigationStart } from "./InvestigationForms";
import { investigationRoles, roleLabel } from "./investigationPresentation";
import { buildInvestigationGoal } from "./investigationPrompts";
import "./InvestigationDialog.css";

function InvestigationWorkspace({ store }: { store: SceneStore }) {
  const scene = useSyncExternalStore(store.subscribe, store.getScene);
  const overlays = useOverlays();
  const flow = useReactFlow();
  const [selectedId, setSelectedId] = useState(() => store.getSelectedNodeId() ?? "");
  const [filter, setFilter] = useState("all");
  const [editor, setEditor] = useState<"add" | "question" | null>(null);
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const working = useRef(false);
  const active = useRef(true);
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);

  function run(work: () => Promise<void>) {
    if (working.current) return;
    working.current = true;
    setBusy(true);
    setError("");
    void work().catch((failure: unknown) => {
      if (active.current) setError(failure instanceof Error ? failure.message : "The investigation could not be updated. Check your connection and try again.");
    }).finally(() => {
      working.current = false;
      if (active.current) setBusy(false);
    });
  }

  function showNode(nodeId: string) {
    store.setSelectedNodeId(nodeId);
    overlays.closeLayer("investigation");
    void flow.fitView({ nodes: [{ id: nodeId }], padding: 0.5, maxZoom: 1, duration: motionDuration(250) });
  }

  function askAi(targetNodeId?: string) {
    run(async () => {
      const planId = await store.startInvestigationBuilder(buildInvestigationGoal(store.getScene(), targetNodeId));
      if (active.current) showNode(planId);
    });
  }

  const investigation = scene.investigation;
  const errorMessage = error ? <InlineAlert variant="error" title="Couldn't update the investigation" body={error} /> : null;
  if (!investigation) return <>{errorMessage}<InvestigationStart store={store} run={run} busy={busy} /></>;

  const needsReview = investigation.items.filter(item => item.reviewStatus === "needs_review");
  const visibleItems = filter === "review" ? needsReview : investigation.items;
  const selected = visibleItems.find(item => item.nodeId === selectedId) ?? visibleItems[0];
  const stats = [
    ["Assumptions", investigation.items.filter(item => item.role === "assumption").length],
    ["Evidence", investigation.items.filter(item => item.role === "evidence").length],
    ["Conclusions", investigation.items.filter(item => item.role === "conclusion").length],
    ["Need review", needsReview.length],
  ] as const;

  return <div className="investigation-workspace">
    {errorMessage}
    <header className="investigation-heading">
      <div><h2>{investigation.question}</h2>
        {investigation.successCriteria && <p className="investigation-muted">{investigation.successCriteria}</p>}</div>
      <div className="investigation-actions">
        <Button size="sm" variant="ghost" iconStart="edit" disabled={busy} onClick={() => setEditor("question")}>Edit question</Button>
        <Button size="sm" variant="ghost" iconStart="download" disabled={busy} onClick={() => run(async () => {
          downloadTextFile(await store.exportInvestigation(), "graphlink-investigation.md");
        })}>Export report</Button>
      </div>
    </header>
    <dl className="investigation-stats">{stats.map(([label, count]) => <div key={label}><dt>{label}</dt><dd>{formatCount(count)}</dd></div>)}</dl>
    {needsReview.length > 0 && <InlineAlert variant="warning" title={formatCount(needsReview.length) + " item" + (needsReview.length === 1 ? " needs" : "s need") + " review"}
      body="An input changed after review. Inspect the differences, update the work that depends on it, and reassess the conclusion."
      action={investigation.runnableNodeIds.length ? { label: "Preview affected steps", onClick: () => {
        store.requestGraphRunnerNodes(investigation.runnableNodeIds);
        overlays.open("graph-runner", "dialog");
      } } : undefined} />}
    <div className="investigation-actions">
      {editor === null && <Button variant="primary" iconStart="plus" disabled={busy} onClick={() => setEditor("add")}>Add an item</Button>}
      <Button iconStart="builder" loading={busy} disabled={editor !== null} onClick={() => askAi()}>Ask AI to investigate</Button>
      <span className="investigation-muted investigation-small">Uses your selected model to draft a plan. Review it before execution.</span>
    </div>
    {editor === "question" ? <InvestigationQuestionEditor investigation={investigation} store={store} run={run} busy={busy} onDone={() => setEditor(null)} />
      : editor === "add" ? <InvestigationAddItem nodes={scene.nodes} investigation={investigation} store={store} run={run} busy={busy}
        onDone={nodeId => { setEditor(null); if (nodeId) { setFilter("all"); setSelectedId(nodeId); } }} />
        : <div className="investigation-layout">
          <aside aria-label="Investigation items">
            <SegmentedControl label="Investigation view" value={filter} onChange={setFilter} options={[
              { value: "all", label: "All items" },
              { value: "review", label: "Needs review (" + formatCount(needsReview.length) + ")" },
            ]} />
            <ul className="investigation-list">{visibleItems.map(item => <li key={item.nodeId}>
              <Button variant="ghost" className="investigation-item" aria-label={roleLabel(item.role) + ": " + item.title}
                aria-pressed={selected?.nodeId === item.nodeId} onClick={() => setSelectedId(item.nodeId)}>
                <span className="investigation-item-meta"><Icon name={investigationRoles.find(option => option.value === item.role)?.icon ?? "node-note"} size="sm" />{roleLabel(item.role)}</span>
                <span className="investigation-item-title">{item.title}</span>
                <InvestigationStatus status={item.reviewStatus} />
              </Button>
            </li>)}</ul>
            {!visibleItems.length && <p className="investigation-muted investigation-small">
              {filter === "review" ? "No reviewed inputs have changed." : "Add an assumption, evidence, or a conclusion to begin."}
            </p>}
          </aside>
          {selected ? <InvestigationDetail key={selected.nodeId} item={selected} investigation={investigation} nodes={scene.nodes}
            store={store} run={run} busy={busy} onShowNode={showNode} onChallenge={() => askAi(selected.nodeId)} />
            : <EmptyState size="sm" icon={filter === "review" ? "status-success" : "branch"}
              title={filter === "review" ? "No changed inputs to review" : "Build an answer you can revisit"}
              body={filter === "review" ? "Unreviewed work still needs your judgment. Return to all items to inspect it." : "Start with an assumption or evidence, then connect it to a conclusion."}
              actions={filter === "review" ? <Button onClick={() => setFilter("all")}>Show all items</Button> : undefined} />}
        </div>}
  </div>;
}

export function InvestigationDialog({ store }: { store: SceneStore }) {
  return <Dialog name="investigation" title="Investigation" size="xl" className="investigation-dialog"
    description="Trace evidence, test assumptions, and keep conclusions current.">
    <InvestigationWorkspace store={store} />
  </Dialog>;
}
