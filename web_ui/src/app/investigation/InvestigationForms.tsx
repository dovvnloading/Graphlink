import { useState } from "react";
import type { InvestigationItemRow, InvestigationStateRow, SceneNodeRow } from "../../lib/bridge-core/generated/scene-state";
import type { SceneStore } from "../canvas/sceneStore";
import { Button } from "../ui/Button";
import { useConfirm } from "../ui/ConfirmDialog";
import { Icon } from "../ui/icons/Icon";
import { SegmentedControl } from "../ui/SegmentedControl";
import { Select } from "../ui/Select";
import { TextArea } from "../ui/TextArea";
import { TextField } from "../ui/TextField";
import { investigationRoles } from "./investigationPresentation";

export type InvestigationAction = (work: () => Promise<void>) => void;

export function InvestigationStart({ store, run, busy }: { store: SceneStore; run: InvestigationAction; busy: boolean }) {
  const [question, setQuestion] = useState("");
  const [criteria, setCriteria] = useState("");
  const askConfirm = useConfirm();
  const [template, setTemplate] = useState<"starter" | "blank">("starter");
  return <div className="investigation-start" data-unsaved={!!(question.trim() || criteria.trim())}>
    <div className="investigation-intro">
      <Icon name="branch" size="3xl" />
      <div><h2>What do you want to figure out?</h2>
        <p>Connect assumptions and evidence to a conclusion. When the inputs change, see what needs another look.</p></div>
    </div>
    <TextArea label="Investigation question" value={question} disabled={busy} onValueChange={setQuestion} data-autofocus
      placeholder="Should we migrate our database?" maxLength={4000} minRows={2} />
    <TextArea label="What would a useful answer establish?" value={criteria} disabled={busy} onValueChange={setCriteria}
      placeholder="Define the evidence, constraints, or tests that will settle the question." maxLength={8000} minRows={2} />
    <Select label="Starting structure" value={template} disabled={busy} onChange={value => setTemplate(value as "starter" | "blank")}
      options={[{ value: "starter", label: "Guided investigation", description: "Draft prompts for hypotheses, assumptions, evidence, and a conclusion." },
        { value: "blank", label: "Start empty", description: "Add your own items or connect existing canvas nodes." }]} />
    <p className="investigation-muted investigation-small">{template === "blank"
      ? "Save your question and criteria now. You can add notes and evidence later."
      : "This creates editable notes. You can start without a model and add AI analysis when you are ready."}</p>
    <div className="investigation-actions">
      <Button variant="primary" iconStart="plus" loading={busy} disabled={!question.trim()}
        onClick={() => run(() => store.startInvestigation(question.trim(), criteria.trim(), template))}>Create investigation</Button>
      <Button variant="ghost" iconStart="flask" disabled={busy} onClick={() => run(async () => {
        if ((question.trim() || criteria.trim()) && !await askConfirm({
          title: "Replace your draft with the worked example?", confirmLabel: "Use example", destructive: true,
          body: "The example will discard the question and success criteria you typed. Cancel to keep writing.",
        })) return;
        await store.startInvestigation("Which option fits our monthly budget?",
          "Compare monthly totals and revisit the recommendation when a cost assumption changes.", "example");
      })}>
        Try a worked example
      </Button>
    </div>
  </div>;
}

export function InvestigationQuestionEditor({ investigation, store, run, busy, onDone }: {
  investigation: InvestigationStateRow; store: SceneStore; run: InvestigationAction; busy: boolean; onDone: () => void;
}) {
  const [original] = useState({ question: investigation.question, criteria: investigation.successCriteria });
  const [question, setQuestion] = useState(original.question);
  const [criteria, setCriteria] = useState(original.criteria);
  return <div className="investigation-editor" data-unsaved={question !== original.question || criteria !== original.criteria}>
    <TextArea label="Investigation question" value={question} disabled={busy} onValueChange={setQuestion} maxLength={4000} minRows={2} data-autofocus />
    <TextArea label="What would a useful answer establish?" value={criteria} disabled={busy} onValueChange={setCriteria} maxLength={8000} minRows={2} />
    <div className="investigation-actions">
      <Button variant="primary" loading={busy} disabled={!question.trim()}
        onClick={() => run(async () => {
          await store.startInvestigation(question.trim(), criteria.trim(), "blank", original.question, original.criteria);
          onDone();
        })}>Save question</Button>
      <Button variant="ghost" disabled={busy} onClick={onDone}>Cancel</Button>
    </div>
  </div>;
}

export function InvestigationAddItem({ nodes, investigation, store, run, busy, onDone }: {
  nodes: SceneNodeRow[]; investigation: InvestigationStateRow; store: SceneStore; run: InvestigationAction;
  busy: boolean; onDone: (nodeId?: string) => void;
}) {
  const [mode, setMode] = useState("new");
  const [role, setRole] = useState<InvestigationItemRow["role"]>("assumption");
  const [title, setTitle] = useState("");
  const [content, setContent] = useState("");
  const tracked = new Set(investigation.items.map(item => item.nodeId));
  const available = nodes.filter(node => !tracked.has(node.id));
  const [nodeId, setNodeId] = useState(() => available[0]?.id ?? "");
  const selected = available.some(node => node.id === nodeId) ? nodeId : "";
  return <section className="investigation-editor" aria-label="Add investigation item" data-unsaved={!!(title.trim() || content.trim())}>
    <h3>Add an item</h3>
    <SegmentedControl label="Item source" value={mode} disabled={busy} onChange={setMode} options={[
      { value: "new", label: "New note", icon: "node-note" },
      { value: "existing", label: "Existing canvas node", icon: "link" },
    ]} />
    <Select label="Item role" value={role} disabled={busy} onChange={value => setRole(value as InvestigationItemRow["role"])} options={investigationRoles} />
    {mode === "new" ? <>
      <TextField label="Item title" value={title} disabled={busy} onValueChange={setTitle} maxLength={300} data-autofocus
        placeholder={role === "assumption" ? "Expected concurrent users" : "Give this item a short name"} />
      <TextArea label="Item content" value={content} disabled={busy} onValueChange={setContent} maxLength={256000} minRows={4}
        placeholder={role === "assumption" ? "We expect 5 concurrent users." : "Record what you know, what you suspect, or what you need to test."} />
    </> : <>
      <Select label="Canvas node" value={selected} onChange={setNodeId} disabled={busy || !available.length}
        options={available.map(node => ({ value: node.id, label: node.title || node.kind, description: node.kind }))} />
      {!available.length && <p className="investigation-muted">Every canvas node is already in this investigation. Create a note instead.</p>}
      {available.length > 0 && !selected && <p role="status">The available nodes changed. Choose a canvas node to attach.</p>}
      <p className="investigation-muted investigation-small">The item follows the original node. Its changes become visible to linked conclusions.</p>
    </>}
    <div className="investigation-actions">
      <Button variant="primary" loading={busy} disabled={mode === "new" ? !title.trim() : !selected}
        onClick={() => run(async () => {
          if (mode === "new") onDone(await store.addInvestigationNote(role, title.trim(), content));
          else { await store.setInvestigationItem(selected, role); onDone(selected); }
        })}>{mode === "new" ? "Add item" : "Add canvas node"}</Button>
      <Button variant="ghost" disabled={busy} onClick={() => onDone()}>Cancel</Button>
    </div>
  </section>;
}

export function InvestigationMetadataEditor({ item, store, run, busy, onDone }: {
  item: InvestigationItemRow; store: SceneStore; run: InvestigationAction; busy: boolean; onDone: () => void;
}) {
  const [role, setRole] = useState(item.role);
  const [sourceLabel, setSourceLabel] = useState(item.sourceLabel);
  const [sourceUrl, setSourceUrl] = useState(item.sourceUrl);
  const [excerpt, setExcerpt] = useState(item.sourceExcerpt);
  const [expectedFingerprint] = useState(item.currentFingerprint);
  return <div className="investigation-editor" data-unsaved={role !== item.role || sourceLabel !== item.sourceLabel
    || sourceUrl !== item.sourceUrl || excerpt !== item.sourceExcerpt}>
    <Select label="Item role" value={role} disabled={busy} onChange={value => setRole(value as InvestigationItemRow["role"])} options={investigationRoles} />
    <TextField label="Source label" value={sourceLabel} disabled={busy} onValueChange={setSourceLabel} maxLength={300}
      placeholder="Benchmark run, document page, or your own judgment" />
    <TextField label="Source URL" type="url" value={sourceUrl} disabled={busy} onValueChange={setSourceUrl} maxLength={2048}
      placeholder="https://…" description="Optional reference. Changes on this website are not monitored." />
    <TextArea label="Source excerpt" value={excerpt} disabled={busy} onValueChange={setExcerpt} maxLength={16000} minRows={3}
      description="Record the passage or measurement that matters. This is a source you provide, not an independently verified citation." />
    <div className="investigation-actions">
      <Button variant="primary" loading={busy} onClick={() => run(async () => {
        await store.setInvestigationItem(item.nodeId, role, sourceLabel.trim(), sourceUrl.trim(), excerpt, expectedFingerprint); onDone();
      })}>Save details</Button>
      <Button variant="ghost" disabled={busy} onClick={onDone}>Cancel</Button>
    </div>
  </div>;
}

export function InvestigationTextEditor({ node, store, run, busy, onDone }: {
  node: SceneNodeRow; store: SceneStore; run: InvestigationAction; busy: boolean; onDone: () => void;
}) {
  const [content, setContent] = useState(node.content);
  const [original] = useState(node.content);
  return <div className="investigation-editor" data-unsaved={content !== original}>
    <TextArea label="Item content" value={content} disabled={busy} onValueChange={setContent} maxLength={256000} minRows={5} data-autofocus />
    <p className="investigation-muted investigation-small">Saving updates the canvas note and flags affected reviewed conclusions.</p>
    <div className="investigation-actions">
      <Button variant="primary" loading={busy} disabled={content === original} onClick={() => run(async () => {
        await store.updateInvestigationNote(node.id, content, original); onDone();
      })}>Save text</Button>
      <Button variant="ghost" disabled={busy} onClick={onDone}>Cancel</Button>
    </div>
  </div>;
}
