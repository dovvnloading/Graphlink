import { useReactFlow } from "@xyflow/react";
import { useEffect, useRef, useState, useSyncExternalStore } from "react";
import type { InvestigationItemRow } from "../../lib/bridge-core/generated/scene-state";
import type { SceneStore } from "../canvas/sceneStore";
import { downloadTextFile } from "../canvas/downloadTextFile";
import { Dialog, useOverlays } from "../overlays/overlays";
import { motionDuration } from "../reducedMotion";
import { Button } from "../ui/Button";
import { useConfirm } from "../ui/ConfirmDialog";
import { EmptyState } from "../ui/EmptyState";
import { InlineAlert } from "../ui/InlineAlert";
import { SegmentedControl } from "../ui/SegmentedControl";
import { Icon } from "../ui/icons/Icon";
import { formatCount } from "../ui/format";
import { InvestigationDetail, InvestigationStatus, type ItemEditor, type ReviewDraft } from "./InvestigationDetail";
import { InvestigationAddItem, InvestigationQuestionEditor, InvestigationStart, type InvestigationAction } from "./InvestigationForms";
import { investigationRoles, roleLabel } from "./investigationPresentation";
import { buildInvestigationGoal } from "./investigationPrompts";
import "./InvestigationDialog.css";

function draftKey(item: InvestigationItemRow) {
  return item.itemKey || item.nodeId;
}

function InvestigationWorkspace({ store, drafts, updateDraft, run, busy, error, setError }: {
  store: SceneStore; drafts: Map<string, ReviewDraft>; updateDraft: (key: string, draft?: ReviewDraft) => void;
  run: InvestigationAction; busy: boolean; error: string; setError: (error: string) => void;
}) {
  const scene = useSyncExternalStore(store.subscribe, store.getScene);
  const overlays = useOverlays();
  const flow = useReactFlow();
  const [selectedId, setSelectedId] = useState(() => store.getSelectedNodeId() ?? "");
  const [filter, setFilter] = useState("all");
  const [editor, setEditor] = useState<"add" | "question" | ItemEditor | null>(null);
  const active = useRef(true);
  useEffect(() => { active.current = true; return () => { active.current = false; }; }, []);

  function changeEditor(next: typeof editor) {
    setError("");
    setEditor(next);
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
  // A scene update can remove an item from the active filter while editing.
  // Keep the original target until the save succeeds or the user cancels.
  const itemEditor = typeof editor === "object" ? editor : null;
  const selected = itemEditor?.item ?? visibleItems.find(item => item.nodeId === selectedId) ?? visibleItems[0];
  const canNavigate = editor === null && !busy;
  const hasSteps = investigation.runnableNodeIds.length > 0;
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
        <Button size="sm" variant="ghost" iconStart="edit" disabled={!canNavigate} onClick={() => changeEditor("question")}>Edit question</Button>
        <Button size="sm" variant="ghost" iconStart="download" disabled={busy} onClick={() => run(async () => {
          downloadTextFile(await store.exportInvestigation(), "graphlink-investigation.md");
        })}>Export report</Button>
      </div>
    </header>
    <dl className="investigation-stats">{stats.map(([label, count]) => <div key={label}><dt>{label}</dt><dd>{formatCount(count)}</dd></div>)}</dl>
    {(needsReview.length > 0 || hasSteps) && <InlineAlert variant="warning"
      title={needsReview.length ? formatCount(needsReview.length) + " item" + (needsReview.length === 1 ? " needs" : "s need") + " review" : "Check the calculation results"}
      body={needsReview.length ? "Inspect changed or unavailable inputs and reassess the work that depends on them."
        : "Some calculations need fresh results before you can record a review."}
      action={hasSteps && canNavigate ? { label: "Preview affected steps", onClick: () => {
        store.requestGraphRunnerNodes(investigation.runnableNodeIds, "through");
        overlays.open("graph-runner", "dialog");
      } } : undefined} />}
    <div className="investigation-actions">
      {editor === null && <Button variant="primary" iconStart="plus" disabled={busy} onClick={() => changeEditor("add")}>Add an item</Button>}
      <Button iconStart="builder" loading={busy} disabled={editor !== null} onClick={() => askAi()}>Ask AI to investigate</Button>
      <span className="investigation-muted investigation-small">Uses your selected model to draft a plan. Review it before execution.</span>
    </div>
    {editor === "question" ? <InvestigationQuestionEditor investigation={investigation} store={store} run={run} busy={busy} onDone={() => changeEditor(null)} />
      : editor === "add" ? <InvestigationAddItem nodes={scene.nodes} investigation={investigation} store={store} run={run} busy={busy}
        onDone={nodeId => { changeEditor(null); if (nodeId) { setFilter("all"); setSelectedId(nodeId); } }} />
        : <div className="investigation-layout">
          <aside aria-label="Investigation items">
            <SegmentedControl label="Investigation view" value={filter} disabled={!canNavigate} onChange={value => { setError(""); setFilter(value); }} options={[
              { value: "all", label: "All items" },
              { value: "review", label: "Needs review (" + formatCount(needsReview.length) + ")" },
            ]} />
            <ul className="investigation-list">{visibleItems.map(item => <li key={item.nodeId}>
              <Button variant="ghost" className="investigation-item" aria-label={roleLabel(item.role) + ": " + item.title}
                disabled={!canNavigate} aria-pressed={selected?.nodeId === item.nodeId} onClick={() => { setError(""); setSelectedId(item.nodeId); }}>
                <span className="investigation-item-meta"><Icon name={investigationRoles.find(option => option.value === item.role)?.icon ?? "node-note"} size="sm" />{roleLabel(item.role)}</span>
                <span className="investigation-item-title">{item.title}</span>
                <InvestigationStatus status={item.reviewStatus} />
                {drafts.has(draftKey(item)) && <span className="investigation-small">Unsaved review note</span>}
              </Button>
            </li>)}</ul>
            {!visibleItems.length && <p className="investigation-muted investigation-small">
              {filter === "review" ? "No reviewed inputs have changed." : "Add an assumption, evidence, or a conclusion to begin."}
            </p>}
          </aside>
          {selected ? <InvestigationDetail key={draftKey(selected)} item={selected} investigation={investigation} nodes={scene.nodes}
            editor={itemEditor} onEdit={changeEditor} draft={drafts.get(draftKey(selected))} onDraft={draft => updateDraft(draftKey(selected), draft)}
            store={store} run={run} busy={busy} onShowNode={showNode} onChallenge={() => askAi(selected.nodeId)} />
            : <EmptyState size="sm" icon={filter === "review" ? "status-success" : "branch"}
              title={filter === "review" ? "No changed inputs to review" : "Build an answer you can revisit"}
              body={filter === "review" ? "Unreviewed work still needs your judgment. Return to all items to inspect it." : "Start with an assumption or evidence, then connect it to a conclusion."}
              actions={filter === "review" ? <Button onClick={() => setFilter("all")}>Show all items</Button> : undefined} />}
        </div>}
  </div>;
}

// LazySurface keeps this component mounted after the first open. Keep drafts
// and the in-flight action here, outside the body that Dialog unmounts on close.
function InvestigationSession({ store }: { store: SceneStore }) {
  const investigation = useSyncExternalStore(store.subscribe, () => store.getScene().investigation);
  const overlays = useOverlays();
  const [drafts, setDrafts] = useState(() => new Map<string, ReviewDraft>());
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState("");
  const working = useRef(false);
  const askConfirm = useConfirm();

  // Removed annotations cannot transfer private notes to a reattached node.
  if (drafts.size) {
    const keys = new Set(investigation?.items.map(draftKey));
    if ([...drafts.keys()].some(key => !keys.has(key))) {
      setDrafts(new Map([...drafts].filter(([key]) => keys.has(key))));
    }
  }

  function updateDraft(key: string, draft?: ReviewDraft) {
    setDrafts(previous => {
      const next = new Map(previous);
      if (draft) next.set(key, draft);
      else next.delete(key);
      return next;
    });
  }

  function run(work: () => Promise<void>) {
    if (working.current) return;
    working.current = true;
    setBusy(true);
    setError("");
    void work().catch((failure: unknown) => {
      setError(failure instanceof Error ? failure.message : "The investigation could not be updated. Check your connection and try again.");
    }).finally(() => {
      working.current = false;
      setBusy(false);
    });
  }

  return <Dialog name="investigation" title="Investigation" size="xl" className="investigation-dialog"
    description="Trace evidence, test assumptions, and keep conclusions current."
    onRequestClose={panel => {
      if (!panel.querySelector('[data-unsaved="true"]')) {
        overlays.closeLayer("investigation");
        return;
      }
      run(async () => {
        const discard = await askConfirm({ title: "Discard unsaved edits?", destructive: true, confirmLabel: "Discard edits",
          cancelLabel: "Keep editing", body: "Closing the investigation will discard your changes to this form." });
        if (discard && panel.isConnected) overlays.closeLayer("investigation");
      });
    }}
    status={drafts.size ? "Unrecorded review notes stay here until you switch graphs or reload." : undefined}
    footer={drafts.size ? <Button size="sm" variant="ghost" disabled={busy} destructive onClick={() => run(async () => {
      if (await askConfirm({ title: "Discard unrecorded review notes?", confirmLabel: "Discard", destructive: true,
        body: "This clears every draft review note in this investigation. Recorded reviews will stay in history." })) {
        setDrafts(new Map());
      }
    })}>Discard drafts</Button> : undefined}>
    <InvestigationWorkspace store={store} drafts={drafts} updateDraft={updateDraft}
      run={run} busy={busy} error={error} setError={setError} />
  </Dialog>;
}

export function InvestigationDialog({ store }: { store: SceneStore }) {
  const session = useSyncExternalStore(store.subscribe, () => store.getScene().investigation?.sessionKey);
  const overlays = useOverlays();
  // Older servers have no graph identity. Don't carry drafts across sessions
  // on the strength of a reusable node ID alone.
  return <InvestigationSession key={session || (overlays.isOpen("investigation") ? "open" : "closed")} store={store} />;
}
