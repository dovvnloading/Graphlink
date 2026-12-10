import { type Node, type NodeProps } from "@xyflow/react";
import { memo, useEffect, useId, useRef, useState } from "react";
import { resolveShortcut } from "../chrome/shortcuts";
import { GroupColorPicker } from "./GroupColorPicker";
import { Icon } from "../ui/icons/Icon";
import { Button } from "../ui/Button";
import { IconButton } from "../ui/IconButton";
import { InlineAlert } from "../ui/InlineAlert";
import { Tooltip } from "../ui/Tooltip";
import "./NoteNodeView.css";
import { NodeMarkdown } from "./NodeMarkdown";
import { NodeHeading } from "./NodeHeading";
import { swatchStyle } from "./nodeSwatch";
import TableSource from "./TableSource";
import type { TableOutputBinding } from "./TableOutput";
import type { SceneStore } from "./sceneStore";
import { NodeShell } from "./NodeShell";
import { NoteTextInput, type NoteTextInputProps } from "./NoteTextInput";

/**
 * The note node (Qt-removal plan R6.1) - the free-floating markdown sticky
 * note the legacy canvas placed directly (never a branch-point child - see
 * backend/canvas.py's add_note docstring). UNLIKE every R3+ content kind,
 * it renders NO Handle-driven collapse/LOD posture of its own and has no
 * fixed width class - size is entirely content-driven (grows with its
 * markdown), the one deliberate exception to every other scene-node's
 * min-width-plus-scroll convention.
 *
 * It DOES still render target/source Handle endpoints (unlike its "never a
 * branch-point child" creation posture might suggest): the "System Prompt"
 * plugin (backend/plugins.py) creates a note via add_note(is_system_prompt=
 * True) and then explicitly connects note -> branch-root
 * (SceneDocument.connect), so a note can genuinely be a real edge endpoint
 * once created - the Handle elements are what let that edge draw a visible
 * connector line, same as every other kind.
 *
 * Real: render (markdown body, the shared NodeMarkdown.tsx renderer every
 * other node kind now uses - node redesign stage 1), double-click-to-edit (plain
 * textarea, native browser undo - no custom undo/redo stack, confirmed as an
 * accepted simplification), color popover (shared GroupColorPicker), delete.
 * isSystemPrompt gets a dashed border + a small gear badge in the header;
 * isSummaryNote gets a small "grouped items" badge (no border change) - both
 * badges are purely presentational, neither is user-togglable from this
 * view (they are set once at creation, by the plugin/creation path that made
 * the note). isBranchComparison (ADR-002 Workstream 1, "Compare Branches")
 * gets a third badge the same way - a distinct icon/tooltip from
 * isSummaryNote's, since it is a different feature (see backend/canvas.py's
 * SceneNode.is_branch_comparison for why they aren't the same flag), showing
 * how many source branches compareSourceNodeIds records.
 */

export interface NoteNodeData extends Record<string, unknown>, NoteTextInputProps {
  tableStore?: SceneStore;
  tableOutput?: TableOutputBinding;
  title?: string;
  content: string;
  color: string | null;
  headerColor: string | null;
  isSystemPrompt: boolean;
  isSummaryNote: boolean;
  isBranchComparison: boolean;
  compareSourceNodeIds: string[];
  /** A guarded edit: expectedContent is the text the editor started from (#1144). */
  onSetContent: (content: string, expectedContent: string, onSettled: (success: boolean) => void) => void;
  onSetColor: (color: string | null, headerColor: string | null) => void;
  onDelete: () => void;
}

export type NoteFlowNode = Node<NoteNodeData, "note">;

function NoteNodeViewImpl({ data, selected }: NodeProps<NoteFlowNode>) {
  const [editing, setEditing] = useState(false);
  const [draft, setDraft] = useState(data.content);
  // Suppresses the redundant onBlur commit that fires when Escape/Enter
  // programmatically unmounts the textarea (removing a focused element
  // triggers a native blur as a side effect) - without this, Escape's
  // "revert without committing" contract would be silently undone a tick
  // later by that same blur calling onSetContent anyway.
  const skipBlurRef = useRef(false);
  const textareaRef = useRef<HTMLTextAreaElement | null>(null);
  const controlsRef = useRef<HTMLDivElement | null>(null);
  const focusEditButton = () =>
    controlsRef.current?.querySelector<HTMLButtonElement>("[data-note-edit]")?.focus();
  // The authoritative text this edit started from (#1144). Only a changed
  // draft is written, and only against this baseline.
  const baselineRef = useRef(data.content);
  const [conflict, setConflict] = useState("");
  const editorId = useId();

  // Moves focus into the edit textarea imperatively (rather than JSX
  // autoFocus) the moment `editing` flips true - same "focus follows entry
  // into edit mode" UX as autoFocus would give, but scoped to this one
  // mount-of-editing transition instead of every mount of the component.
  useEffect(() => {
    if (editing) {
      textareaRef.current?.focus();
    }
  }, [editing]);

  function beginEdit() {
    baselineRef.current = data.content;
    setDraft(data.content);
    setConflict("");
    setEditing(true);
  }

  /** Write a changed draft against its baseline; `close` leaves the editor. */
  function save(value: string, close: boolean) {
    if (value === baselineRef.current) {
      if (close) setEditing(false);
      return;
    }
    if (data.content !== baselineRef.current) {
      // Newer text arrived while editing: never overwrite it silently.
      setConflict("This note changed while you were editing. Keep your edit to replace the new text, "
        + "or use the new version to discard your draft.");
      return;
    }
    const expected = baselineRef.current;
    baselineRef.current = value;
    setConflict("");
    if (close) setEditing(false);
    data.onSetContent(value, expected, (success) => {
      if (success) return;
      baselineRef.current = expected;
      setDraft(value);
      setEditing(true);
      setConflict("Your edit wasn't saved. The note may have changed; keep your edit or use the saved version.");
    });
  }

  function keepMyEdit() {
    baselineRef.current = data.content;
    save(draft, true);
  }

  function useSavedVersion() {
    skipBlurRef.current = editing;
    baselineRef.current = data.content;
    setDraft(data.content);
    setConflict("");
    setEditing(false);
    focusEditButton();
  }

  function onKeyDown(event: React.KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key === "Escape") {
      // R8a (UI/UX issue list finding #16): claims Escape so the overlay
      // system's own document-level handler (overlays.tsx) - which now
      // checks event.defaultPrevented before closing anything - doesn't
      // also close an unrelated open popover behind this note. Without
      // this, Escape while editing a note with e.g. Pins open would revert
      // the note AND close Pins in the same keystroke.
      event.preventDefault();
      skipBlurRef.current = true;
      setDraft(data.content);
      setConflict("");
      setEditing(false);
      // Keyboard exit returns focus to the control that opened the editor.
      focusEditButton();
    } else if (resolveShortcut(event) === "save-chat") {
      // Save is exempt from the while-typing shortcut gate (see
      // shortcuts.ts), so Ctrl+S reaches App's document-level handler with
      // no blur. React's root listener runs before that document listener,
      // so pushing the draft here sends setNoteContent ahead of saveChat and
      // the saved session holds the note as it reads on screen. Editing
      // stays open; an unchanged draft is not re-sent (#1144).
      save(draft, false);
    }
    // Enter is a plain newline here (multi-line markdown body) - only blur
    // commits, matching the spec's "onBlur commits ... Escape reverts"
    // contract with no Enter-to-commit shortcut for this multi-line field.
  }

  function onBlur() {
    if (skipBlurRef.current) {
      skipBlurRef.current = false;
      return;
    }
    save(draft, !conflict);
  }

  const plain = !data.tableStore && !data.isSystemPrompt && !data.isSummaryNote && !data.isBranchComparison;
  const defaultTitle = data.tableOutput ? "Grouped table" : data.tableStore ? "Data table" : "Note";
  const savedTitle = data.title?.trim();
  const title = savedTitle && !["Note", "Table", "Data table", "Grouped table"].includes(savedTitle)
    ? savedTitle : defaultTitle;
  return (
    <NodeShell
      tablePort={data.tableOutput?.node.tableInputSourceId ? "both" : data.tableStore ? "source" : undefined}
      textInput={plain}
      textOutput={plain}
      footer={plain && <NoteTextInput {...data} />}
      kindClassName={"note-node" + (data.tableStore ? " table-source-node" : "") + (data.isSystemPrompt ? " system-prompt" : "")}
      selected={!!selected}
      // Notes render NO Handle-driven collapse/LOD posture of their own -
      // see this file's own module doc - so this is always false, never
      // wired to useLodVisibility.
      collapsed={false}
      // No borderColor override for a system prompt. It used to be the
      // picker's own "Purple" swatch, which put a SEMANTIC marker (this note
      // governs the branch) and a USER CHOICE (I coloured this note purple)
      // in the same visual channel - indistinguishable the moment someone
      // picks Purple for a note body. The meaning is carried by shape
      // instead: .note-node.system-prompt's dashed 2px border, plus the ⚙
      // badge in the header. See styles.css for the token it borders in.
      style={swatchStyle(data.color)}
      header={
        <NodeHeading className="note-node-header" style={swatchStyle(data.headerColor)}>
          <span className="note-node-badges">
            <span>{title}</span>
            {data.isSystemPrompt && (
              <Tooltip label="System Prompt"><span className="note-node-badge" aria-label="System Prompt"><Icon name="settings" size="xs" /></span></Tooltip>
            )}
            {data.isSummaryNote && (
              <Tooltip label="Summary Note"><span className="note-node-badge" aria-label="Summary Note"><Icon name="layers" size="xs" /></span></Tooltip>
            )}
            {data.isBranchComparison && (
              <Tooltip label={`Branch comparison (${data.compareSourceNodeIds.length} sources)`}>
                <span className="note-node-badge" aria-label="Branch Comparison"><Icon name="compare" size="xs" /></span>
              </Tooltip>
            )}
          </span>
          <div className="note-node-controls" ref={controlsRef}>
            {!data.tableStore && (
              <IconButton data-note-edit="" icon="edit" size="sm" className="nodrag"
                label="Edit note" aria-pressed={editing}
                onClick={() => (editing ? textareaRef.current?.focus() : beginEdit())} />
            )}
            <GroupColorPicker color={data.color} headerColor={data.headerColor} onSelect={data.onSetColor} />
            <IconButton icon="trash" size="sm" className="note-node-delete-btn nodrag"
              label="Delete note" onClick={data.onDelete} />
          </div>
        </NodeHeading>
      }
      bodyClassName="note-node-content"
      onBodyDoubleClick={data.tableStore ? undefined : beginEdit}
    >
      {data.tableStore ? <TableSource id={data.targetId} store={data.tableStore} content={data.content} derived={data.tableOutput} /> : editing ? (
        <>
          {conflict && (
            <div className="note-node-conflict nodrag">
              <InlineAlert variant="warning" title="Note changed" body={conflict} />
              <div className="note-node-conflict-actions">
                <Button size="sm" variant="secondary" onMouseDown={(event) => event.preventDefault()}
                  onClick={keepMyEdit}>Keep my edit</Button>
                <Button size="sm" variant="ghost" onMouseDown={(event) => event.preventDefault()}
                  onClick={useSavedVersion}>Use the new version</Button>
              </div>
            </div>
          )}
          <textarea
            ref={textareaRef}
            className="note-node-editor nodrag"
            aria-label="Note text"
            aria-describedby={editorId}
            value={draft}
            onChange={(event) => setDraft(event.target.value)}
            onKeyDown={onKeyDown}
            onBlur={onBlur}
            spellCheck={false}
          />
          <span id={editorId} className="note-node-editor-hint">
            Markdown. Changes save when you leave the editor; Escape cancels.
          </span>
        </>
      ) : (
        // Nested wrapper (not applied to the outer scene-node-body div,
        // which is shared with the textarea above) - same established
        // pattern ArtifactBubble/ConversationBubble already use to scope
        // .chat-node-content's shared markdown-body rules to just the
        // rendered markdown, not a sibling edit control.
        <div className="chat-node-content note-node-markdown">
          <NodeMarkdown content={data.content} />
        </div>
      )}
    </NodeShell>
  );
}

/** Order-sensitive elementwise compare - `compareSourceNodeIds` is the one
 * array field on NoteNodeData, and toFlowNodes may mint a fresh array
 * instance even when its contents haven't changed, so a plain `===` here
 * would be "too tight" (defeats memoization for every branch-comparison note
 * on every unrelated snapshot). */
function stringArraysEqual(a: readonly string[], b: readonly string[]): boolean {
  if (a === b) return true;
  if (a.length !== b.length) return false;
  for (let i = 0; i < a.length; i++) {
    if (a[i] !== b[i]) return false;
  }
  return true;
}

/** ADR-011 stage 11.1: every prop this view actually reads - it never
 * destructures `id`, so it is intentionally absent here (this instance never
 * receives a changed `id` without React Flow remounting it under a new key
 * anyway). Every other `data` field is compared; `compareSourceNodeIds` gets
 * the shape-aware array compare above instead of `===`, everything else here
 * is a primitive or stable callback reference. */
function noteNodeDataAreEqual(prev: NoteNodeData, next: NoteNodeData): boolean {
  return (
    prev.tableStore === next.tableStore &&
    prev.tableOutput === next.tableOutput &&
    prev.title === next.title &&
    prev.content === next.content &&
    prev.color === next.color &&
    prev.headerColor === next.headerColor &&
    prev.isSystemPrompt === next.isSystemPrompt &&
    prev.isSummaryNote === next.isSummaryNote &&
    prev.isBranchComparison === next.isBranchComparison &&
    stringArraysEqual(prev.compareSourceNodeIds, next.compareSourceNodeIds) &&
    prev.targetId === next.targetId &&
    prev.textInputSourceId === next.textInputSourceId &&
    prev.textInputSourceLabel === next.textInputSourceLabel &&
    prev.textInputOperation === next.textInputOperation &&
    prev.textInputStatus === next.textInputStatus &&
    prev.getScene === next.getScene &&
    prev.subscribeScene === next.subscribeScene &&
    prev.onBindTextInput === next.onBindTextInput &&
    prev.onRunTextInput === next.onRunTextInput &&
    prev.onUnbindTextInput === next.onUnbindTextInput &&
    prev.onSetContent === next.onSetContent &&
    prev.onSetColor === next.onSetColor &&
    prev.onDelete === next.onDelete
  );
}

function noteNodePropsAreEqual(
  prev: Readonly<NodeProps<NoteFlowNode>>,
  next: Readonly<NodeProps<NoteFlowNode>>,
): boolean {
  return prev.selected === next.selected && noteNodeDataAreEqual(prev.data, next.data);
}

export const NoteNodeView = memo(NoteNodeViewImpl, noteNodePropsAreEqual);
