import { useState } from "react";
import type { InvestigationItemRow, InvestigationLinkRow, InvestigationStateRow, SceneNodeRow } from "../../lib/bridge-core/generated/scene-state";
import type { SceneStore } from "../canvas/sceneStore";
import { isPlainNote } from "../canvas/textInputs";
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
import { investigationRelations, relatedItems, relationshipChanges, relationshipText, reviewDate, reviewLabels, roleLabel, safeSourceUrl } from "./investigationPresentation";

export function InvestigationStatus({ status }: { status: InvestigationItemRow["reviewStatus"] }) {
  return <span className="investigation-status" data-review-status={status}>
    <Icon name={status === "current" ? "status-success" : status === "needs_review" ? "status-stale" : "status-pending"} size="sm" />
    <span>{reviewLabels[status]}</span>
  </span>;
}

function CapturedSource({ label, url, excerpt }: { label?: string | null; url?: string | null; excerpt?: string | null }) {
  if (!label && !url && !excerpt) return null;
  return <div className="investigation-source">
    {label && <p><strong>{label}</strong></p>}
    {url && <p className="investigation-muted investigation-small">{url}</p>}
    {excerpt && <blockquote>{excerpt}</blockquote>}
  </div>;
}

function ReviewContext({ review, investigation, item }: {
  review: InvestigationItemRow["reviewHistory"][number]; investigation: InvestigationStateRow; item: InvestigationItemRow;
}) {
  return <>
    {review.question && review.question !== investigation.question && <p><strong>Previous question</strong> {review.question}</p>}
    {review.question && review.successCriteria !== investigation.successCriteria &&
      <p><strong>Previous success criteria</strong> {review.successCriteria || "None specified"}</p>}
    {review.role && review.role !== item.role && <p><strong>Previous role</strong> {roleLabel(review.role)}</p>}
  </>;
}

/** Use whole lines so a small change in a table is visible on both sides.
 * For inserted or removed rows, preserve the matching suffix as context. */
function comparisonText(text?: string, other?: string) {
  if (!text || !other || text === other) return text;
  const lines = text.split("\n");
  const baseline = other.split("\n");
  let start = 0;
  while (start < lines.length && lines[start] === baseline[start]) start++;
  let end = lines.length;
  let otherEnd = baseline.length;
  while (end > start && otherEnd > start && lines[end - 1] === baseline[otherEnd - 1]) {
    end--;
    otherEnd--;
  }
  if (start === end) return text;
  const before = start ? lines.slice(0, start).join("\n") + "\n" : "";
  const after = end < lines.length ? "\n" + lines.slice(end).join("\n") : "";
  return <>{before}<mark>{lines.slice(start, end).join("\n")}</mark>{after}</>;
}

function InputChanges({ item, investigation }: {
  item: InvestigationItemRow; investigation: InvestigationStateRow;
}) {
  const ids = [...new Set([...item.changedNodeIds, ...item.missingNodeIds])];
  // The backend returns the last recorded review first, even after a clock adjustment.
  const latest = item.reviewHistory[0];
  const inputs = relatedItems(investigation.links, item.nodeId, "upstream");
  const changes = relationshipChanges(item, investigation, inputs);
  return <section className="investigation-review" aria-label="Changed inputs">
    <h4>What changed since the last review</h4>
    {latest && <ReviewContext review={latest} investigation={investigation} item={item} />}
    {changes.length > 0 && <ul className="investigation-link-changes" aria-label="Relationship changes">
      {changes.map(({ action, text }, index) => <li key={index}><strong>{action}</strong> {text}</li>)}
    </ul>}
    {ids.length ? <ul className="investigation-changes">{ids.map(id => {
      const current = investigation.items.find(value => value.nodeId === id);
      const previous = id === item.nodeId ? latest : latest?.inputSnapshots.find(value => value.nodeId === id);
      const previousText = previous?.contentSnapshot;
      const currentText = current?.contentPreview;
      const missing = item.missingNodeIds.includes(id);
      const removed = !missing && (!current || !inputs.has(id));
      return <li key={id}>
        <Disclosure title={current?.title || (previous && "title" in previous && previous.title) || "Removed input"}>
          <div className="investigation-comparison">
            <div><h4>At last review</h4><div className="investigation-content">
              {comparisonText(previousText, missing || removed ? undefined : currentText) || "No saved text snapshot."}</div>
              <CapturedSource label={previous?.sourceLabel} url={previous?.sourceUrl} excerpt={previous?.sourceExcerpt} /></div>
            <div><h4>{missing ? "Missing input" : removed ? "Removed input" : "Current preview"}</h4>
              <div className="investigation-content">{missing ? "This input is no longer available."
                : removed ? "This item is no longer linked to the finding." : comparisonText(currentText, previousText) || "No current text preview."}</div>
              {!missing && !removed && <CapturedSource label={current?.sourceLabel} url={current?.sourceUrl} excerpt={current?.sourceExcerpt} />}</div>
          </div>
          {!missing && !removed && id !== item.nodeId && previous?.role && current && previous.role !== current.role &&
            <p>Role changed from <strong>{roleLabel(previous.role)}</strong> to <strong>{roleLabel(current.role)}</strong>.</p>}
          {!missing && !removed && previousText === currentText && <p className="investigation-muted investigation-small">The previews match. Check the full content, source details, item role and saved results.</p>}
          {previous?.contentTruncated && <p className="investigation-muted investigation-small">The saved input snapshot is an excerpt.</p>}
        </Disclosure>
      </li>;
    })}</ul> : !changes.length && <p className="investigation-muted">Check the question, relationships and any review blockers before recording another review.</p>}
    <p className="investigation-muted investigation-small">The previous review stays in history. Decide whether the new evidence changes your assessment.</p>
  </section>;
}

function ReviewInputs({ item, investigation }: { item: InvestigationItemRow; investigation: InvestigationStateRow }) {
  const [open, setOpen] = useState(false);
  const upstream = relatedItems(investigation.links, item.nodeId, "upstream");
  upstream.delete(item.nodeId);
  const inputs = investigation.items.filter(row => upstream.has(row.nodeId));
  if (!inputs.length) {
    return item.role === "claim" || item.role === "conclusion"
      ? <p className="investigation-choice-help">No linked inputs. A review will cover this item and the investigation question only. Link evidence above to track future changes.</p>
      : null;
  }
  const titles = new Map(investigation.items.map(row => [row.nodeId, row.title]));
  const paths = new Map<string, string[]>();
  for (const link of investigation.links) {
    if (link.targetId !== item.nodeId && !upstream.has(link.targetId)) continue;
    const descriptions = paths.get(link.sourceId) ?? [];
    descriptions.push(relationshipText(link, titles));
    paths.set(link.sourceId, descriptions);
  }
  return <Disclosure title={"Inspect inputs (" + formatCount(inputs.length) + ")"} open={open} onOpenChange={setOpen}>
    {open && <ol className="investigation-history">{inputs.map(input => <li key={input.nodeId}>
      <h4>{roleLabel(input.role)} · {input.title}</h4>
      <ul className="investigation-input-paths">{paths.get(input.nodeId)?.map((path, index) => <li key={index}>{path}</li>)}</ul>
      <div className="investigation-content">{input.contentPreview || "No saved text preview."}</div>
      <CapturedSource label={input.sourceLabel} url={input.sourceUrl} excerpt={input.sourceExcerpt} />
    </li>)}</ol>}
  </Disclosure>;
}

function ReviewedRelationships({ review, item }: {
  review: InvestigationItemRow["reviewHistory"][number]; item: InvestigationItemRow;
}) {
  const [open, setOpen] = useState(false);
  const links = review.relationshipSnapshots;
  if (!links?.length) return null;
  const titles = new Map(review.inputSnapshots.map(input => [input.nodeId, input.title]));
  titles.set(item.nodeId, item.title);
  return <Disclosure title={"Recorded relationships (" + formatCount(links.length) + ")"} open={open} onOpenChange={setOpen}>
    {open && <ul className="investigation-input-paths">{links.map((link, index) =>
      <li key={index}>{relationshipText(link, titles)}</li>)}</ul>}
  </Disclosure>;
}

function Relationships({ item, investigation, store, run, busy }: {
  item: InvestigationItemRow; investigation: InvestigationStateRow; store: SceneStore; run: InvestigationAction; busy: boolean;
}) {
  const excluded = relatedItems(investigation.links, item.nodeId, "downstream");
  const sources = investigation.items.filter(value => !excluded.has(value.nodeId) && !value.missingNodeIds.includes(value.nodeId));
  const [sourceId, setSourceId] = useState(() => sources[0]?.nodeId ?? "");
  const [relation, setRelation] = useState<InvestigationLinkRow["relation"]>("supports");
  const selected = sources.some(value => value.nodeId === sourceId) ? sourceId : "";
  const links = investigation.links.filter(link => link.sourceId === item.nodeId || link.targetId === item.nodeId);
  const duplicate = links.some(link => link.sourceId === selected && link.targetId === item.nodeId && link.relation === relation);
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
    {sources.length > 0 && !item.missingNodeIds.includes(item.nodeId) && <Disclosure title="Add a relationship">
      <div className="investigation-editor">
        <div className="investigation-link-controls">
          <Select label="Source item" value={selected} disabled={busy} onChange={setSourceId}
            options={sources.map(value => ({ value: value.nodeId, label: value.title, description: roleLabel(value.role) }))} />
          <Select label="Relationship" value={relation} disabled={busy} onChange={value => setRelation(value as InvestigationLinkRow["relation"])} options={investigationRelations} />
        </div>
        {selected ? <p className="investigation-choice-help">{names.get(selected)} <strong>{investigationRelations.find(option => option.value === relation)?.label.toLocaleLowerCase()}</strong> {item.title}</p>
          : <p role="status">Choose an available source item.</p>}
        {duplicate && <p role="status">This relationship already exists.</p>}
        <p className="investigation-muted investigation-small">Changes to the source will flag this item for review. This relationship does not run a model or experiment.</p>
        <div><Button disabled={busy || !selected || duplicate} iconStart="link" onClick={() => run(() => store.addInvestigationLink(selected, item.nodeId, relation))}>Add relationship</Button></div>
      </div>
    </Disclosure>}
  </section>;
}

export type ItemEditor = { kind: "text"; item: InvestigationItemRow; node: SceneNodeRow } | { kind: "details"; item: InvestigationItemRow };
export type ReviewDraft = { note: string; fingerprint: string };

export function InvestigationDetail({ item, investigation, nodes, store, run, busy, editor, onEdit, draft, onDraft, onShowNode, onChallenge }: {
  item: InvestigationItemRow; investigation: InvestigationStateRow; nodes: SceneNodeRow[]; store: SceneStore;
  editor: ItemEditor | null; onEdit: (editor: ItemEditor | null) => void; draft?: ReviewDraft; onDraft: (draft?: ReviewDraft) => void;
  run: InvestigationAction; busy: boolean; onShowNode: (nodeId: string) => void; onChallenge: () => void;
}) {
  const [historyOpen, setHistoryOpen] = useState(false);
  const askConfirm = useConfirm();
  const node = nodes.find(value => value.id === item.nodeId);
  const sourceUrl = safeSourceUrl(item.sourceUrl);
  const canEditText = node && isPlainNote(node) && !node.textInputSourceId && !node.tableInputSourceId && !node.tableOutputVersion;
  const blocked = item.blockedReasons.length > 0 || !node;
  const staleDraft = draft && draft.fingerprint !== item.currentFingerprint;
  return <section className="investigation-detail" aria-label="Investigation item detail">
    <div className="investigation-detail-heading">
      <div><Badge>{roleLabel(item.role)}</Badge><h3>{item.title}</h3></div>
      <InvestigationStatus status={item.reviewStatus} />
    </div>
    {editor?.kind === "details" ? <InvestigationMetadataEditor item={item} store={store} run={run} busy={busy} onDone={() => onEdit(null)} />
      : editor?.kind === "text" ? <InvestigationTextEditor node={editor.node} store={store} run={run} busy={busy} onDone={() => onEdit(null)} />
        : <>
          <div className="investigation-content">{node ? item.contentPreview || "This item has no text preview." : "The canvas node is missing. Restore it with Undo or remove this item."}</div>
          {node && <p className="investigation-muted investigation-small">Text preview. Open the canvas node to inspect the complete saved item.</p>}
          <div className="investigation-actions">
            {canEditText && <Button size="sm" iconStart="edit" disabled={busy} onClick={() => onEdit({ kind: "text", item, node })}>Edit text</Button>}
            <Button size="sm" iconStart="tag" disabled={busy || !node} onClick={() => onEdit({ kind: "details", item })}>Edit details</Button>
            <Button size="sm" variant="ghost" iconStart="crosshair" disabled={busy || !node} onClick={() => onShowNode(item.nodeId)}>Show on canvas</Button>
          </div>
          {(item.sourceLabel || item.sourceUrl || item.sourceExcerpt) && <section className="investigation-source" aria-label="Source reference">
            <h4>Source reference</h4>
            {sourceUrl ? <><a href={sourceUrl} target="_blank" rel="noopener noreferrer">{item.sourceLabel || item.sourceUrl}</a>
              {item.sourceLabel && <span className="investigation-muted investigation-small">{new URL(sourceUrl).host}</span>}</>
              : <p>{item.sourceLabel || item.sourceUrl}</p>}
            {item.sourceExcerpt && <blockquote>{item.sourceExcerpt}</blockquote>}
            <p className="investigation-muted investigation-small">Recorded reference. Check the original source and whether it supports this claim.</p>
          </section>}
          {item.reviewStatus === "needs_review" && <InputChanges item={item} investigation={investigation} />}
          {item.blockedReasons.length > 0 && <InlineAlert variant="warning" title="Resolve these items before reviewing"
            body={item.blockedReasons.join(" ")} />}
          <Relationships item={item} investigation={investigation} store={store} run={run} busy={busy} />
          <section className="investigation-review investigation-subsection" aria-label="Review this item">
            <h4>Record your review</h4>
            <ReviewInputs item={item} investigation={investigation} />
            <p className="investigation-muted investigation-small">Check the evidence and record your judgment. Reviewed status tracks freshness; it is not a claim of factual correctness.</p>
            <TextArea label="Review note" value={draft?.note ?? ""} disabled={busy} maxLength={8000} minRows={2}
              onValueChange={note => onDraft(note ? { note, fingerprint: draft?.fingerprint ?? item.currentFingerprint } : undefined)}
              placeholder="What did you check? What uncertainty remains?" />
            {staleDraft && <InlineAlert variant="warning" title="Inputs changed while you were writing"
              body="Your draft is still here. Inspect the latest inputs before recording your review."
              action={busy || blocked ? undefined : { label: "I checked the updated inputs", onClick: () => onDraft({ ...draft, fingerprint: item.currentFingerprint }) }} />}
            <div className="investigation-actions">
              <Button iconStart="status-success" loading={busy} disabled={blocked || staleDraft}
                disabledReason={blocked ? item.blockedReasons.join(" ") || "Restore the missing canvas node before reviewing." : undefined}
                onClick={() => run(async () => {
                  await store.reviewInvestigationItem(item.nodeId, draft?.fingerprint ?? item.currentFingerprint, draft?.note.trim() ?? "");
                  onDraft();
                })}>Record review</Button>
              {(item.role === "claim" || item.role === "conclusion") && <Button variant="ghost" iconStart="branch" disabled={busy || !node} onClick={onChallenge}>Challenge conclusion</Button>}
            </div>
            {item.reviewedAt && <p className="investigation-muted investigation-small">Last reviewed {reviewDate(item.reviewedAt)}{item.reviewNote ? " · " + item.reviewNote : ""}</p>}
          </section>
          {item.reviewHistory.length > 0 && <Disclosure title={"Review history (" + formatCount(item.reviewHistory.length) + ")"}
            open={historyOpen} onOpenChange={setHistoryOpen}>
            {historyOpen && <ol className="investigation-history">{item.reviewHistory.map((review, index) => <li key={review.reviewedAt + ":" + index}>
              <strong>{reviewDate(review.reviewedAt)}</strong>
              <ReviewContext review={review} investigation={investigation} item={item} />
              {review.note && <p>{review.note}</p>}
              <div className="investigation-content">{review.contentSnapshot || "No text snapshot."}</div>
              <CapturedSource label={review.sourceLabel} url={review.sourceUrl} excerpt={review.sourceExcerpt} />
              {review.contentTruncated && <p className="investigation-muted investigation-small">This saved snapshot is an excerpt.</p>}
              <ReviewedRelationships review={review} item={item} />
              <Disclosure title={"Recorded inputs (" + formatCount(review.inputSnapshots.length) + ")"}>
                <ul className="investigation-history">{review.inputSnapshots.map(input => <li key={input.nodeId}>
                  <h4>{input.role && roleLabel(input.role) + " · "}{input.title}</h4><div className="investigation-content">{input.contentSnapshot || "No text captured."}</div>
                  <CapturedSource label={input.sourceLabel} url={input.sourceUrl} excerpt={input.sourceExcerpt} />
                  {input.contentTruncated && <p className="investigation-muted investigation-small">Saved excerpt.</p>}
                </li>)}</ul>
              </Disclosure>
            </li>)}</ol>}
          </Disclosure>}
          <div className="investigation-subsection"><Button variant="ghost" size="sm" destructive disabled={busy}
            onClick={() => run(async () => {
              if (await askConfirm({ title: "Remove item from investigation?", body: "This removes its role, relationships and review history. Any existing canvas node stays available.", confirmLabel: "Remove item", destructive: true })) {
                await store.removeInvestigationItem(item.nodeId, item.currentFingerprint, item.reviewedAt);
                onDraft();
              }
            })}>Remove from investigation</Button></div>
        </>}
  </section>;
}
