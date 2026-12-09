import { useState } from "react";
import type { InvestigationItemRow, InvestigationLinkRow, InvestigationStateRow, SceneNodeRow } from "../../lib/bridge-core/generated/scene-state";
import type { SceneStore } from "../canvas/sceneStore";
import { Badge } from "../ui/Badge";
import { Button } from "../ui/Button";
import { useConfirm } from "../ui/ConfirmDialog";
import { Disclosure } from "../ui/Disclosure";
import { IconButton } from "../ui/IconButton";
import { InlineAlert } from "../ui/InlineAlert";
import { Select } from "../ui/Select";
import { TextArea } from "../ui/TextArea";
import { Icon } from "../ui/icons/Icon";
import { formatCount } from "../ui/format";
import { InvestigationMetadataEditor, InvestigationTextEditor, type InvestigationAction } from "./InvestigationForms";
import { investigationRelations, reviewDate, reviewLabels, roleLabel, safeSourceUrl } from "./investigationPresentation";

export function InvestigationStatus({ status }: { status: InvestigationItemRow["reviewStatus"] }) {
  return <span className="investigation-status" data-review-status={status}>
    <Icon name={status === "current" ? "status-success" : status === "needs_review" ? "status-stale" : "status-pending"} size="sm" />
    <span>{reviewLabels[status]}</span>
  </span>;
}

function CapturedSource({ label, url, excerpt }: { label?: string; url?: string; excerpt?: string }) {
  if (!label && !url && !excerpt) return null;
  return <div className="investigation-source">
    {label && <p><strong>{label}</strong></p>}
    {url && <p className="investigation-muted investigation-small">{url}</p>}
    {excerpt && <blockquote>{excerpt}</blockquote>}
  </div>;
}

function InputChanges({ item, investigation, nodes }: {
  item: InvestigationItemRow; investigation: InvestigationStateRow; nodes: SceneNodeRow[];
}) {
  const ids = [...new Set([...item.changedNodeIds, ...item.missingNodeIds])];
  const latest = [...item.reviewHistory].sort((a, b) => b.reviewedAt.localeCompare(a.reviewedAt))[0];
  return <section className="investigation-review" aria-label="Changed inputs">
    <h4>What changed since the last review</h4>
    {ids.length ? <ul className="investigation-changes">{ids.map(id => {
      const current = investigation.items.find(value => value.nodeId === id);
      const node = nodes.find(value => value.id === id);
      const previous = latest?.inputSnapshots.find(value => value.nodeId === id);
      const previousText = id === item.nodeId ? latest?.contentSnapshot : previous?.contentSnapshot;
      const currentText = current?.contentPreview || node?.content || "";
      const missing = item.missingNodeIds.includes(id) || !node;
      return <li key={id}>
        <Disclosure title={current?.title || previous?.title || node?.title || "Removed input"}>
          <div className="investigation-comparison">
            <div><h4>At last review</h4><div className="investigation-content">{previousText || "No saved text snapshot."}</div>
              <CapturedSource label={previous?.sourceLabel} url={previous?.sourceUrl} excerpt={previous?.sourceExcerpt} /></div>
            <div><h4>{missing ? "Missing input" : "Current preview"}</h4>
              <div className="investigation-content">{missing ? "This input is no longer available." : currentText || "Its configuration changed."}</div>
              {!missing && <CapturedSource label={current?.sourceLabel} url={current?.sourceUrl} excerpt={current?.sourceExcerpt} />}</div>
          </div>
          {!missing && previousText === currentText && <p className="investigation-muted investigation-small">The text is unchanged. Source details, the item role, or its saved structured result changed.</p>}
          {previous?.contentTruncated && <p className="investigation-muted investigation-small">The saved input snapshot is an excerpt.</p>}
        </Disclosure>
      </li>;
    })}</ul> : <p className="investigation-muted">The question, relationships, or source details changed. Reassess the current context before recording another review.</p>}
    <p className="investigation-muted investigation-small">The previous conclusion remains available. A change calls for review; it does not decide whether the conclusion is wrong.</p>
  </section>;
}

function Relationships({ item, investigation, store, run, busy }: {
  item: InvestigationItemRow; investigation: InvestigationStateRow; store: SceneStore; run: InvestigationAction; busy: boolean;
}) {
  const [sourceId, setSourceId] = useState("");
  const [relation, setRelation] = useState<InvestigationLinkRow["relation"]>("supports");
  const sources = investigation.items.filter(value => value.nodeId !== item.nodeId);
  const selected = sources.some(value => value.nodeId === sourceId) ? sourceId : sources[0]?.nodeId ?? "";
  const links = investigation.links.filter(link => link.sourceId === item.nodeId || link.targetId === item.nodeId);
  const names = new Map(investigation.items.map(value => [value.nodeId, value.title]));
  return <section className="investigation-subsection" aria-label="Evidence relationships">
    <h4>Relationships</h4>
    {links.length ? <ul className="investigation-links">{links.map(link => <li className="investigation-link" key={link.id}>
      <span>{names.get(link.sourceId) || "Missing item"}{" "}
        <span className="investigation-link-relation">{investigationRelations.find(option => option.value === link.relation)?.label.toLocaleLowerCase()}</span>{" "}
        {names.get(link.targetId) || "Missing item"}</span>
      <IconButton icon="unlink" label={"Remove relationship from " + (names.get(link.sourceId) || "missing item") + " to " + (names.get(link.targetId) || "missing item")}
        disabled={busy} onClick={() => run(() => store.removeInvestigationLink(link.id))} />
    </li>)}</ul> : <p className="investigation-muted investigation-small">Connect the evidence or assumptions this item relies on.</p>}
    {sources.length > 0 && <Disclosure title="Add a relationship">
      <div className="investigation-editor">
        <div className="investigation-link-controls">
          <Select label="Source item" value={selected} onChange={setSourceId}
            options={sources.map(value => ({ value: value.nodeId, label: value.title, description: roleLabel(value.role) }))} />
          <Select label="Relationship" value={relation} onChange={value => setRelation(value as InvestigationLinkRow["relation"])} options={investigationRelations} />
        </div>
        <p className="investigation-choice-help">{names.get(selected)} <strong>{investigationRelations.find(option => option.value === relation)?.label.toLocaleLowerCase()}</strong> {item.title}</p>
        <p className="investigation-muted investigation-small">Changes to the source will flag this item for review. This relationship does not run a model or experiment.</p>
        <div><Button disabled={busy || !selected} iconStart="link" onClick={() => run(() => store.addInvestigationLink(selected, item.nodeId, relation))}>Add relationship</Button></div>
      </div>
    </Disclosure>}
  </section>;
}

export function InvestigationDetail({ item, investigation, nodes, store, run, busy, onShowNode, onChallenge }: {
  item: InvestigationItemRow; investigation: InvestigationStateRow; nodes: SceneNodeRow[]; store: SceneStore;
  run: InvestigationAction; busy: boolean; onShowNode: (nodeId: string) => void; onChallenge: () => void;
}) {
  const [editor, setEditor] = useState<"text" | "details" | null>(null);
  const [note, setNote] = useState("");
  const [historyOpen, setHistoryOpen] = useState(false);
  const askConfirm = useConfirm();
  const node = nodes.find(value => value.id === item.nodeId);
  const sourceUrl = safeSourceUrl(item.sourceUrl);
  const canEditText = node?.kind === "note" && !node.textInputSourceId && !node.isSystemPrompt && !node.isTableSource && !node.tableInputSourceId;
  const blocked = item.blockedReasons.length > 0 || !node;
  return <section className="investigation-detail" aria-label="Investigation item detail">
    <div className="investigation-detail-heading">
      <div><Badge>{roleLabel(item.role)}</Badge><h3>{item.title}</h3></div>
      <InvestigationStatus status={item.reviewStatus} />
    </div>
    {editor === "details" ? <InvestigationMetadataEditor item={item} store={store} run={run} busy={busy} onDone={() => setEditor(null)} />
      : editor === "text" && node ? <InvestigationTextEditor node={node} store={store} run={run} busy={busy} onDone={() => setEditor(null)} />
        : <>
          <div className="investigation-content">{item.contentPreview || "This item has no text preview. Open its canvas node to inspect the content."}</div>
          <p className="investigation-muted investigation-small">Text preview. Open the canvas node to inspect the complete saved item.</p>
          <div className="investigation-actions">
            {canEditText && <Button size="sm" iconStart="edit" disabled={busy} onClick={() => setEditor("text")}>Edit text</Button>}
            <Button size="sm" iconStart="tag" disabled={busy} onClick={() => setEditor("details")}>Edit details</Button>
            <Button size="sm" variant="ghost" iconStart="crosshair" disabled={!node} onClick={() => onShowNode(item.nodeId)}>Show on canvas</Button>
          </div>
          {(item.sourceLabel || item.sourceUrl || item.sourceExcerpt) && <section className="investigation-source" aria-label="Source reference">
            <h4>Source reference</h4>
            {sourceUrl ? <a href={sourceUrl} target="_blank" rel="noopener noreferrer">{item.sourceLabel || item.sourceUrl}</a>
              : <p>{item.sourceLabel || item.sourceUrl}</p>}
            {item.sourceExcerpt && <blockquote>{item.sourceExcerpt}</blockquote>}
            <p className="investigation-muted investigation-small">Recorded reference. Check the original source and whether it supports this claim.</p>
          </section>}
          {item.reviewStatus === "needs_review" && <InputChanges item={item} investigation={investigation} nodes={nodes} />}
          {item.blockedReasons.length > 0 && <InlineAlert variant="warning" title="Resolve these items before reviewing"
            body={item.blockedReasons.join(" ")} />}
          <Relationships item={item} investigation={investigation} store={store} run={run} busy={busy} />
          <section className="investigation-review investigation-subsection" aria-label="Review this item">
            <h4>Record your review</h4>
            <p className="investigation-muted investigation-small">Save the current inputs and your judgment. Reviewed status tracks freshness; it is not a claim of factual correctness.</p>
            <TextArea label="Review note" value={note} onValueChange={setNote} maxLength={8000} minRows={2}
              placeholder="What did you check? What uncertainty remains?" />
            <div className="investigation-actions">
              <Button iconStart="status-success" loading={busy} disabled={blocked}
                disabledReason={blocked ? item.blockedReasons.join(" ") || "Restore the missing canvas node before reviewing." : undefined}
                onClick={() => run(async () => {
                  await store.reviewInvestigationItem(item.nodeId, item.currentFingerprint, note.trim()); setNote("");
                })}>Record review</Button>
              {(item.role === "claim" || item.role === "conclusion") && <Button variant="ghost" iconStart="branch" disabled={busy} onClick={onChallenge}>Challenge conclusion</Button>}
            </div>
            {item.reviewedAt && <p className="investigation-muted investigation-small">Last reviewed {reviewDate(item.reviewedAt)}{item.reviewNote ? " · " + item.reviewNote : ""}</p>}
          </section>
          {item.reviewHistory.length > 0 && <Disclosure title={"Review history (" + formatCount(item.reviewHistory.length) + ")"}
            open={historyOpen} onOpenChange={setHistoryOpen}>
            {historyOpen && <ol className="investigation-history">{[...item.reviewHistory].sort((a, b) => b.reviewedAt.localeCompare(a.reviewedAt)).map((review, index) => <li key={review.reviewedAt + ":" + index}>
              <strong>{reviewDate(review.reviewedAt)}</strong>
              {review.note && <p>{review.note}</p>}
              <div className="investigation-content">{review.contentSnapshot || "No text snapshot."}</div>
              {review.contentTruncated && <p className="investigation-muted investigation-small">This saved snapshot is an excerpt.</p>}
              <Disclosure title={"Recorded inputs (" + formatCount(review.inputSnapshots.length) + ")"}>
                <ul className="investigation-history">{review.inputSnapshots.map(input => <li key={input.nodeId}>
                  <h4>{input.title}</h4><div className="investigation-content">{input.contentSnapshot || "No text captured."}</div>
                  <CapturedSource label={input.sourceLabel} url={input.sourceUrl} excerpt={input.sourceExcerpt} />
                  {input.contentTruncated && <p className="investigation-muted investigation-small">Saved excerpt.</p>}
                </li>)}</ul>
              </Disclosure>
            </li>)}</ol>}
          </Disclosure>}
          <div className="investigation-subsection"><Button variant="ghost" size="sm" destructive disabled={busy}
            onClick={() => run(async () => {
              if (await askConfirm({ title: "Remove item from investigation?", body: "Its investigation role, relationships, and review history will be removed. The canvas node stays available.", confirmLabel: "Remove item", destructive: true })) {
                await store.removeInvestigationItem(item.nodeId);
              }
            })}>Remove from investigation</Button></div>
        </>}
  </section>;
}
