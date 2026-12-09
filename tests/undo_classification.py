"""ADR-010 close-out: the hand-authored undo/redo classification table.

Every intent the app registers (bus.register_intent, any topic) is listed
here EXACTLY ONCE, with a deliberate call: "A" (undoable - its handler wraps
its document mutation in CommandOps.record_command, so it lands on the
Ctrl+Z stack) or "B" (not undoable, WITH A REASON).

This table is not derived from the code - it is the actual decision a human
made about what SHOULD be undoable, entry by entry. test_undo_classification_
gate.py (same directory) cross-checks it against the real registered intents
AND against what the handlers actually do, in both directions:

  1. every intent bus.register_intent() actually registers must appear here
     (a newly-added intent with no entry fails the build - you must decide
     A or B, not silently inherit "not undoable" by omission);
  2. every entry here must still name a real, currently-registered intent
     (a removed/renamed intent leaves a stale entry - fails the build);
  3. every "A" entry's handler must actually call record_command somewhere
     in its reachable body (a claimed-A intent whose wrap was reverted or
     never written - fails the build, catches the claim going stale);
  4. every "B" entry's handler must NOT call record_command anywhere in its
     reachable body (a "B" intent that quietly grew a wrap - and so should
     have been reclassified "A" - fails the build too).

This is what closes the loop the user asked for: "no more wandering or
patchwork... all doors closed." A future PR that adds a new mutating intent
and forgets to either wrap it or explicitly mark it "B: <reason>" cannot
merge - CI fails, not "trust me, I checked."

Reason-category prefixes (informal, for fast scanning - not machine-checked):
  content         - a real document-content mutation; SHOULD be undoable (A)
  view-state      - zoom/scroll/splitter/per-node-scroll position
  preference      - appearance/behavior setting (grid, fonts, drag, routing,
                    reasoning level, model assignment, notification prefs)
  draft-state     - composer draft text/staged attachments before Send
  run-lifecycle   - start/progress/complete/fail/cancel of an agent run, or
                    a fetch/scan/cache of externally-sourced data
  read-only       - no document mutation at all
  security        - execution-approval / source-build-approval gate
  whole-session   - load/save/delete/rename/new chat session
  notification    - ephemeral UI banner, not document state
  undo-machinery  - the undo/redo intents themselves (self-referential)

See doc/adr/ADR-010-undo-redo-command-layer.md for the design; see
backend/domain/commands.py for record_command/CommandOps itself.
"""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class Classified:
    topic: str
    intent: str
    call: str  # "A" or "B"
    reason: str


CLASSIFICATION: tuple[Classified, ...] = (
    Classified("scene", "startInvestigation", "A", "content: starts an investigation or revises its question and criteria"),
    Classified("scene", "setInvestigationItem", "A", "content: assigns a semantic role and source reference to a canvas item"),
    Classified("scene", "addInvestigationNote", "A", "content: creates an investigation note and its role together"),
    Classified("scene", "removeInvestigationItem", "A", "content: removes an annotation and its semantic relationships"),
    Classified("scene", "addInvestigationLink", "A", "content: adds an explicit evidence relationship, without execution"),
    Classified("scene", "removeInvestigationLink", "A", "content: removes an evidence relationship and invalidates dependent review"),
    Classified("scene", "reviewInvestigationItem", "A", "content: captures an explicit human review against current inputs"),
    Classified("scene", "getInvestigation", "B", "read-only: computes the investigation and changed-input view"),
    Classified("scene", "exportInvestigation", "B", "read-only: returns a report with current content and captured review inputs"),
    Classified("scene", "workflowLibrary", "B", "Global library actions do not edit the canvas."),
    Classified("scene", "mutateWorkflowNode", "A", "Placement, configuration, upgrade and unpack are undoable."),
    # -- backend/app.py (system) --------------------------------------------
    Classified("system", "ping", "B", "read-only: diagnostic echo, no document mutation"),

    # -- backend/notifications.py (notification) -----------------------------
    Classified("notification", "dismiss", "B", "notification: ephemeral UI banner, not document state"),
    Classified("notification", "showInfo", "B", "notification: ephemeral UI banner, not document state"),
    Classified("notification", "showError", "B", "notification: ephemeral UI banner, not document state"),

    # -- backend/composer.py (app-composer) ----------------------------------
    Classified("app-composer", "attachFile", "B", "draft-state: staged attachment before Send, not committed content"),
    Classified("app-composer", "removeAttachment", "B", "draft-state: staged attachment before Send, not committed content"),
    Classified("app-composer", "selectModel", "B", "preference: per-task model assignment"),
    Classified("app-composer", "selectPickerModel", "B", "preference: provider-qualified model selection"),
    Classified("app-composer", "updateDraft", "B", "draft-state: native-text-edit equivalent - the composer's own draft field before Send"),
    Classified("app-composer", "setReasoningLevel", "B", "preference: reasoning level, mirrors Settings' own reasoning-level setters"),

    # -- backend/agents.py (app-composer) ------------------------------------
    Classified("app-composer", "cancelChatRequest", "B", "run-lifecycle: cancel an in-flight generation"),

    # -- backend/chat_library.py (app-chat-library) --------------------------
    Classified("app-chat-library", "renameChat", "B", "whole-session: renames a saved session's title, not the live document"),
    Classified("app-chat-library", "deleteChat", "B", "whole-session: deletes a saved chat session record"),
    Classified("app-chat-library", "loadChat", "B", "whole-session: load - clear_for_load already clears command_log/redo_stack"),
    Classified("app-chat-library", "saveChat", "B", "whole-session: persistence, not an in-document edit"),
    Classified("app-chat-library", "newChat", "B", "whole-session: new - clear_for_load already clears command_log/redo_stack"),
    # ADR-020 stage 20.2: favorite/archived/tags/workspace mutations all
    # write chats.db rows directly (backend/chat_library.py's own
    # set_graph_favorite/set_graph_archived/set_graph_tags/create_workspace/
    # rename_workspace/archive_workspace) - none of the six touch
    # canvas_document (the live in-document scene) at all, same posture as
    # renameChat/deleteChat immediately above.
    Classified("app-chat-library", "setGraphFavorite", "B", "whole-session: favorites a saved session record, not the live document"),
    Classified("app-chat-library", "setGraphArchived", "B", "whole-session: archives a saved session record, not the live document"),
    Classified("app-chat-library", "setGraphTags", "B", "whole-session: replaces a saved session's tag set, not the live document"),
    Classified("app-chat-library", "createWorkspace", "B", "whole-session: creates a new workspace organizing unit, not a document edit"),
    Classified("app-chat-library", "renameWorkspace", "B", "whole-session: renames a workspace, not a document edit"),
    Classified("app-chat-library", "archiveWorkspace", "B", "whole-session: archives a workspace (its graphs are untouched), not a document edit"),
    Classified("app-chat-library", "setWorkspaceDefaultModel", "B", "whole-session: sets a workspace's own default-model pin, not a document edit"),
    Classified("app-chat-library", "loadGraphAndFocusNode", "B", "whole-session: load - same clear_for_load/command_log-clear shape as loadChat, just also replies with the focused node's coordinates"),

    # -- backend/plugins.py (app-plugins) ------------------------------------
    Classified("app-plugins", "executePlugin", "A", "content: creates a new node (Web Research/Gitlink/Sandbox/Artifact/System-Prompt note/Conversation/HTML) - every branch wraps its own pluginX command_type"),
    # ADR-014 stage 14.4:
    Classified("app-plugins", "invokePluginIntent", "B", "run-lifecycle: dispatches to a plugin's own custom intent handler defined outside backend/ (invisible to this same-file AST walk) - if that handler mutates the document it must call record_command itself, same posture as register_builtin_plugin's own escape-hatch handler"),
    Classified("app-plugins", "setPluginGrant", "B", "preference: plugin install-time consent grant is settings-store configuration, not document content, same posture as setMcpServers"),

    # -- backend/api/intents_grid.py (grid-control) --------------------------
    Classified("grid-control", "setGridSize", "B", "preference: grid appearance"),
    Classified("grid-control", "setGridOpacityPercent", "B", "preference: grid appearance"),
    Classified("grid-control", "setGridStyle", "B", "preference: grid appearance"),
    Classified("grid-control", "setGridColor", "B", "preference: grid appearance"),

    # -- backend/api/intents_view.py (scene) ---------------------------------
    Classified("scene", "setSnapToGrid", "B", "preference: canvas behavior toggle"),
    Classified("scene", "setFadeConnections", "B", "preference: canvas appearance toggle"),
    Classified("scene", "setOrthogonalConnections", "B", "preference: connection routing style"),
    Classified("scene", "setSmartGuides", "B", "preference: canvas behavior toggle"),
    Classified("scene", "setDragFactor", "B", "preference: drag sensitivity"),
    Classified("scene", "setViewState", "B", "view-state: zoom/scroll position"),
    Classified(
        "scene", "reportNodeSizes", "B",
        "render-observation: the client reporting what nodes actually laid out to, "
        "so group bounds can enclose them - not a user action, and replaying layout "
        "noise through Ctrl+Z would be meaningless",
    ),
    Classified("scene", "organizeNodes", "A", "content: auto-layout repositions every node - one Ctrl+Z restores them all"),
    Classified("scene", "previewOrganize", "B", "read-only: computes proposed layout from a safe clone without touching live graph state"),
    Classified("scene", "applyOrganize", "A", "content: applies a server-recomputed layout as one undoable command after verifying the preview fingerprint"),
    Classified("scene", "setFontFamily", "B", "preference: canvas-appearance font"),
    Classified("scene", "setFontSize", "B", "preference: canvas-appearance font"),
    Classified("scene", "setFontColor", "B", "preference: canvas-appearance font"),

    Classified("scene", "previewGraphRun", "B", "read-only: previews bound transforms on a projected graph"),
    Classified("scene", "getGraphRun", "B", "read-only: inspects saved run history"),
    Classified("scene", "getWorkflowHistory", "B", "read-only: lists durable receipts in the open graph"),
    Classified("scene", "getWorkflowRunDetail", "B", "read-only: inspects durable step receipts and events"),
    Classified("scene", "showWorkflowStep", "B", "read-only: explicitly reveals fingerprint-matching content"),
    Classified("scene", "showWorkflowPreviewStep", "B", "read-only: reveals a fingerprint-matching preview input"),
    Classified("scene", "getWorkflowCanvasState", "B", "read-only: reads execution badges and progress"),
    Classified("scene", "cancelGraphRun", "B", "run control: cancels active tasks and checkpoints the terminal receipt; no undo command"),
    Classified("scene", "executeGraphRun", "A", "content: records each completed output with its run id"),
    Classified("scene", "resumeGraphRun", "A", "content: records remaining output changes under the original run id"),
    Classified("scene", "getGraphModelBindings", "B", "read-only: inspect saved typed model ports and freshness"),
    Classified("scene", "bindGraphModel", "A", "content: save a local model input binding, without execution"),
    Classified("scene", "unbindGraphModel", "A", "content: remove a model input binding"),
    Classified("scene", "addModelNode", "A", "content: create a first-class executable Model card"),
    Classified("scene", "configureModelNode", "A", "content: change a Model input and invalidate provenance"),
    Classified("scene", "connectModelInput", "A", "content: bind a typed canvas source to a Model node"),
    Classified("scene", "previewGraphModel", "B", "read-only: previews a local model request and pinned input"),
    Classified("scene", "executeGraphModel", "A", "content: saves a local model reply with its durable request and run IDs"),

    # MCP Connect: undo affects graph configuration/results, never remote effects.
    Classified("scene", "listMcpTools", "B", "read-only: explicit server discovery, without a tool invocation"),
    Classified("scene", "configureMcpTool", "A", "content: save the chosen tool and its explicit input bindings"),
    Classified("scene", "getMcpToolSources", "B", "read-only: list connected typed input sources"),
    Classified("scene", "getMcpToolStatus", "B", "read-only: validate output freshness against current graph bindings"),
    Classified("scene", "previewMcpTool", "B", "read-only: resolve and fingerprint one request without dispatch"),
    Classified("scene", "runMcpTool", "A", "content: save a tool output and provenance; undo cannot reverse remote side effects"),
    Classified("scene", "cancelMcpTool", "B", "run-lifecycle: cancel one MCP request and retain any uncertainty fence"),
    Classified("scene", "getMcpToolApprovals", "B", "read-only: inspect pending session-local MCP approval prompts"),
    Classified("scene", "approveMcpTool", "B", "security: approve or deny the displayed immutable tool request"),
    Classified("scene", "getMcpToolAttempts", "B", "read-only: inspect saved MCP request identities and outcomes"),
    Classified("scene", "reconcileMcpTool", "B", "security: persist acknowledgement of a checked external outcome; never retry or undo remote effects"),

    # -- backend/api/intents_undo.py (scene) - the machinery itself ---------
    Classified("scene", "undo", "B", "undo-machinery: pops command_log itself, self-referential"),
    Classified("scene", "redo", "B", "undo-machinery: pops redo_stack itself, self-referential"),
    Classified("scene", "undoRun", "B", "undo-machinery: reverses a whole run via command_log, self-referential"),

    # -- backend/api/intents_web_research.py (scene) -------------------------
    Classified("scene", "runWebResearch", "B", "run-lifecycle: starts an agent run; node creation itself is executePlugin's job"),
    Classified("scene", "setWebResearchRetainToKnowledge", "B", "run option for the next research run, not document content - same class as setCodeSandboxAllowSourceBuilds"),
    Classified("scene", "cancelWebResearchRequest", "B", "run-lifecycle: cancel"),

    # -- backend/api/intents_nodes.py (scene) --------------------------------
    Classified("scene", "addNode", "A", "content: create"),
    Classified("scene", "addChatNode", "A", "content: create"),
    Classified("scene", "discussScientificResult", "A", "content: create a chat linked to a verified scientific result"),
    Classified("scene", "exportScientificWorkspaceMethods", "B", "read-only: formats already-saved verified scientific receipts as Markdown; no graph mutation"),
    Classified("scene", "addCodeNode", "A", "content: create"),
    Classified("scene", "addDocumentNode", "A", "content: create"),
    Classified("scene", "addThinkingNode", "A", "content: create"),
    Classified("scene", "addHtmlNode", "A", "content: create"),
    Classified("scene", "setHtmlSplitterState", "B", "view-state: per-node UI splitter position"),
    Classified("scene", "setHtmlContent", "A", "content: text edit"),
    Classified("scene", "addImageNode", "A", "content: create"),
    Classified("scene", "addConversationNode", "A", "content: create"),
    Classified("scene", "moveNode", "A", "content: move"),
    Classified("scene", "moveNodes", "A", "content: move (bulk)"),
    Classified("scene", "removeNodes", "A", "content: delete"),
    Classified("scene", "connectNodes", "A", "content: connect"),
    Classified("scene", "removeEdges", "A", "content: delete edges"),
    Classified("scene", "setEdgeRole", "A", "content: persisted edge ancestry changes, with before/after edge snapshots"),
    Classified("scene", "getEdgeRoles", "B", "read-only: returns the current semantic roles without mutation"),

    # -- backend/api/intents_artifact.py (scene) -----------------------------
    Classified("scene", "sendArtifactMessage", "A", "content: user instruction + agent reply, both recorded"),
    Classified("scene", "setArtifactContent", "A", "content: revision-checked, undoable Markdown edit"),
    Classified("scene", "fetchArtifactProposal", "B", "read-only: lazily fetches the bounded pending AI suggestion"),
    Classified("scene", "acceptArtifactProposal", "A", "content: atomic compare-and-swap acceptance of reviewed draft"),
    Classified("scene", "discardArtifactProposal", "A", "content: undoable cancellation of proposed document change"),
    Classified("scene", "cancelArtifactRequest", "B", "run-lifecycle: cancel"),

    # -- backend/api/intents_conversation.py (scene) -------------------------
    Classified("scene", "sendConversationMessage", "A", "content: user message"),
    Classified("scene", "appendConversationAssistantMessage", "A", "content: message append (agent reply or direct)"),
    Classified("scene", "deleteConversationMessage", "A", "content: sub-node message delete"),
    Classified("scene", "setNodeDocked", "A", "content: docked flag is document state"),
    Classified("scene", "deleteChatNode", "A", "content: delete"),
    Classified("scene", "setChatCollapsed", "A", "content: collapsed flag is document state"),
    Classified("scene", "setChatVersion", "A", "content: selecting a saved chat alternative is undoable"),
    Classified("scene", "editChatMessage", "A", "content: user edit appends a version with one undoable command"),
    Classified("scene", "editChatMessageAsNewBranch", "A", "content: edited sibling creation is one undoable command"),
    Classified("scene", "compareChatVersions", "B", "read-only: fetches two saved reply snapshots without changing selection"),
    Classified("scene", "setBranchStatus", "A", "content: branch status is document state"),
    Classified("scene", "setFinalDeliverable", "A", "content: final-deliverable flag is document state"),
    Classified("scene", "collapseBranch", "A", "content: collapsed flag is document state"),
    Classified("scene", "collapseAllNodes", "A", "content: bulk collapsed-flag change, one composite undo"),
    Classified("scene", "expandAllNodes", "A", "content: bulk collapsed-flag change, one composite undo"),
    Classified("scene", "setChatScrollValue", "B", "view-state: per-node scroll position"),

    # -- backend/api/intents_gitlink.py (scene) ------------------------------
    Classified("scene", "fetchGitlinkRepositories", "B", "read-only: fetches provider repo list for display"),
    Classified("scene", "loadGitlinkRepoTree", "B", "run-lifecycle: caches a fetched repo-tree listing"),
    Classified("scene", "setGitlinkLocalRoot", "A", "content: user-typed/picked local folder path"),
    Classified("scene", "pickGitlinkLocalRoot", "A", "content: same field via the native folder picker"),
    Classified("scene", "importGitlinkSnapshot", "B", "run-lifecycle: caches an imported snapshot root from disk"),
    Classified("scene", "buildGitlinkContext", "B", "run-lifecycle: caches a built context artifact for review"),
    Classified("scene", "fetchGitlinkContext", "B", "read-only: fetches the built context XML, no mutation"),
    Classified("scene", "runGitlinkChangeSet", "B", "run-lifecycle: start/complete/fail an agent run"),
    Classified("scene", "cancelGitlinkRequest", "B", "run-lifecycle: cancel"),
    Classified("scene", "applyGitlinkChanges", "B", "run-lifecycle: writes real files to disk, an external side effect Ctrl+Z cannot safely reverse"),

    # -- backend/api/intents_code_review.py (scene) --------------------------
    Classified("scene", "setCodeReviewPrUrl", "A", "content: user-pasted pull-request URL"),
    Classified("scene", "fetchCodeReviewDiff", "B", "run-lifecycle: caches a fetched PR diff for review"),
    Classified("scene", "fetchCodeReviewDiffText", "B", "read-only: fetches the stored diff text, no mutation"),
    Classified("scene", "runCodeReview", "B", "run-lifecycle: start/complete/fail an agent run"),
    Classified("scene", "cancelCodeReviewRequest", "B", "run-lifecycle: cancel"),
    Classified("scene", "askCodeReviewQuestion", "B", "run-lifecycle: answers one follow-up over the cached diff"),
    Classified("scene", "dismissCodeReviewFinding", "A", "content: dismissal flag is document state"),
    Classified("scene", "previewCodeReviewComment", "B", "read-only: fetches and binds an authenticated, expiring PR comment preview"),
    Classified("scene", "postCodeReviewComment", "B", "external-store: approved GitHub PR comment cannot be undone in the scene"),
    Classified("scene", "proposeCodeReviewFix", "A", "content: creates an undoable Gitlink draft; no external write"),

    # -- backend/api/intents_groups.py (scene) -------------------------------
    Classified("scene", "addNote", "A", "content: create"),
    Classified("scene", "setNoteContent", "A", "content: text edit"),
    Classified("scene", "bindNoteTextInput", "A", "content: bind a note to a text source and operation"),
    Classified("scene", "runNoteTextInput", "A", "content: replace note text with the selected operation's result"),
    Classified("scene", "unbindNoteTextInput", "A", "content: remove a note's text input binding"),
    Classified("scene", "addTable", "A", "content: create an editable table"),
    Classified("scene", "setTableCsv", "A", "content: commit edited table data"),
    Classified("scene", "addTableOutput", "A", "content: create a chart or report and its initial result"),
    Classified("scene", "runTableOutput", "A", "content: generate an output revision from its source"),
    Classified("scene", "restoreTableOutput", "A", "content: restore the previous generated result"),
    Classified("scene", "getTableOutputHistory", "B", "read-only: inspect output revisions"),
    Classified("scene", "getTableContributors", "B", "read-only: inspect source rows behind one group total"),
    Classified("scene", "createFrame", "A", "content: create/group"),
    Classified("scene", "createContainer", "A", "content: create/group"),
    Classified("scene", "setGroupLabel", "A", "content: label edit"),
    Classified("scene", "setGroupColor", "A", "content: color edit"),
    Classified("scene", "toggleFrameLock", "A", "content: lock flag is document state (snapshot/restore, not replay - safe to flip)"),
    Classified("scene", "toggleGroupCollapsed", "A", "content: collapsed flag is document state"),
    Classified("scene", "resizeFrame", "A", "content: size is document state"),
    Classified("scene", "fitFrameToContent", "A", "content: size is document state"),
    Classified("scene", "ungroup", "A", "content: delete grouping"),

    # -- backend/api/intents_onboarding.py (scene) - ADR-012 stage 12.6 -----
    Classified("scene", "loadSampleWorkspace", "A", "content: 3-node fixture create, wrapped in one composite command"),

    # -- backend/api/intents_model_routing.py (scene) - ADR-018 stage 18.3 --
    Classified("scene", "setModelOverride", "A", "content: model pin is document state, same posture as setGroupColor"),
    Classified("scene", "clearModelOverride", "A", "content: model pin is document state, same posture as setGroupColor"),

    # -- backend/api/intents_pins.py (scene) ---------------------------------
    Classified("scene", "addPin", "A", "content: user-placed navigation waypoint"),
    Classified("scene", "movePin", "A", "content: user-placed navigation waypoint"),
    Classified("scene", "removePin", "A", "content: user-placed navigation waypoint"),
    Classified("scene", "updatePin", "A", "content: user-placed navigation waypoint"),

    # -- backend/api/intents_chart.py (scene) --------------------------------
    Classified("scene", "generateChart", "A", "content: agent-produced chart node"),
    Classified("scene", "setChartAnalysis", "A", "content: chart axis locks and annotations persist and are undoable"),
    Classified("scene", "setCompositeDesign", "A", "content: versioned composite visual layers are undoable; numeric source columns stay immutable"),
    Classified("scene", "branchCompositeSelection", "A", "content: source-indexed chart selection creates a connected, undoable derived chart"),
    Classified("scene", "resizeChart", "A", "content: size is document state"),
    Classified("scene", "toggleChartAspectLock", "A", "content: lock flag is document state (snapshot/restore, safe to flip)"),
    Classified("scene", "exportPublicationChart", "B", "read-only: produces chart file bytes without mutating the scene"),

    # -- backend/api/intents_chat.py (scene) ---------------------------------
    Classified("scene", "sendMessage", "A", "content: user message (hidden create - internally adds a chat node)"),
    Classified("scene", "compareModels", "A", "content: one user message plus sibling model replies, each recorded via record_command"),
    Classified("scene", "listComparisonModels", "B", "read-only: configured comparison catalog; does not mutate graph or settings"),
    Classified("scene", "listPickerModels", "B", "read-only: installed Ollama inventory and configured cloud models"),
    Classified("scene", "regenerateResponse", "A", "content: delete-then-recreate of a node's content, one composite undo"),
    Classified("scene", "previewChatRerun", "B", "read-only: canonical reply preview with model and input estimates"),
    Classified("scene", "startChatRerun", "A", "content: successful reply versions form one undoable batch"),
    Classified("scene", "getChatRerunStatus", "B", "run-lifecycle: inspect ephemeral batch progress"),
    Classified("scene", "cancelChatRerun", "B", "run-lifecycle: cooperatively cancel the batch"),
    Classified("scene", "inspectChatContext", "B", "read-only: previews the next chat send's sources and budget without a graph mutation"),
    Classified("scene", "getChatKnowledgePreference", "B", "read-only: resolves branch preference and workspace document presence"),
    Classified("scene", "setChatUseKnowledge", "A", "content: persists a per-chat-branch knowledge retrieval override"),
    Classified("scene", "cancelChatRequest", "B", "run-lifecycle: cancel"),

    # -- backend/api/intents_chat_image.py (scene) ---------------------------
    Classified("scene", "generateImage", "A", "content: mints an image node + asset bytes via the shared _dispatch_image path"),
    Classified("scene", "regenerateImage", "A", "content: mints an image node + asset bytes via the shared _dispatch_image path"),

    # -- backend/api/intents_branches.py (scene) -----------------------------
    Classified("scene", "generateKeyTakeaway", "A", "content: agent-produced note via the shared _generate_note_from_node path"),
    Classified("scene", "generateExplainerNote", "A", "content: agent-produced note via the shared _generate_note_from_node path"),
    Classified("scene", "compareBranches", "A", "content: agent-produced comparison note"),
    Classified("scene", "synthesizeBranches", "A", "content: agent-produced synthesis chat node"),

    # -- backend/api/intents_code_sandbox.py (scene) -------------------------
    Classified("scene", "setCodeSandboxRequirements", "A", "content: requirements text is document state"),
    Classified("scene", "setCodeSandboxCode", "A", "content: undoable optimistic Python source edit"),
    Classified("scene", "setCodeSandboxAllowSourceBuilds", "B", "security: source-build approval gate"),
    Classified("scene", "runCodeSandbox", "B", "run-lifecycle: start/complete/fail an agent run"),
    Classified("scene", "cancelCodeSandboxRequest", "B", "run-lifecycle: cancel"),

    # The shared approve/deny code-execution gate (retired Py-Coder plugin
    # used to share this request_id namespace too; Execution Sandbox is now
    # its sole owner).
    Classified("scene", "approveCodeExecution", "B", "security: code-execution approval gate"),
    Classified("scene", "denyCodeExecution", "B", "security: code-execution approval gate"),

    # -- backend/api/intents_builder.py (builder + scene) --------------------
    # ADR-008 stage 8.3. Run-lifecycle intents are B exactly like
    # runCodeSandbox above: the CONTENT a build produces is undoable
    # through its own
    # run_id-stamped commands (and reversible wholesale via scene/undoRun);
    # starting/steering/stopping the run is not itself a document mutation.
    Classified("builder", "start", "A", "content: creates the plan node (the run it then starts is separate lifecycle; the build's own mutations are run_id-stamped commands)"),
    Classified("builder", "startExecution", "B", "run-lifecycle: start/resume the build's executor run"),
    Classified("builder", "cancel", "B", "run-lifecycle: cancel"),
    Classified("builder", "approveTool", "B", "security: builder tool-call approval gate"),
    Classified("builder", "denyTool", "B", "security: builder tool-call approval gate"),
    Classified("builder", "listRecipes", "B", "read-only: returns the recipe list"),
    Classified("builder", "saveRecipe", "B", "preference: writes the settings store's recipe list, not document state"),
    Classified("builder", "deleteRecipe", "B", "preference: writes the settings store's recipe list, not document state - same posture as saveRecipe"),
    Classified("scene", "setPlanSteps", "A", "content: the plan checklist is document state"),

    # -- backend/api/intents_harness.py (harness) ----------------------------
    # PLAN-2026-08-24 H1. Same split as the builder topic: node creation is
    # content (an ordinary Ctrl+Z-undoable command, run_id-stamped after the
    # claim); the run itself and its transcript live outside the undo domain.
    Classified("harness", "start", "A", "content: creates the harness node (the run it then starts is separate lifecycle; history lives in the workspace transcript, not the document)"),
    Classified("harness", "composerSend", "A", "content: creates an undoable harness node if none is selected; dispatch to an existing agent is run-lifecycle only"),
    Classified("harness", "send", "B", "run-lifecycle: start a follow-up task against the existing node's transcript"),
    Classified("harness", "modelCapabilityPreview", "B", "read-only: checks known model capabilities and installed alternatives"),
    Classified("harness", "cancel", "B", "run-lifecycle: cancel"),
    Classified("harness", "approveTool", "B", "security: harness tool-call approval gate"),
    Classified("harness", "approveNetworkOnce", "B", "security: token-bound authorization for one Isolated shell command; no document mutation"),
    Classified("harness", "approveNetworkForTask", "B", "security: token-bound authorization for network in the current Isolated task; no document mutation"),
    Classified("harness", "denyTool", "B", "security: harness tool-call approval gate"),
    Classified("harness", "approveToolForSession", "B", "security: harness tool-call approval gate, session-scoped grant (PLAN §2.4 graded consent)"),
    Classified("harness", "answer", "B", "run-lifecycle: resolves a run parked on user.ask with the user's typed answer; the answer enters the workspace transcript, not the document"),
    Classified("harness", "pickLaunchWorkspace", "B", "run-config: the launcher's folder pick, before any node exists - writes the settings trust grant and answers with the path, touching no document content"),
    Classified("harness", "pickWorkspace", "B", "run-config: binds the node to a trusted user dir and writes the settings trust grant, not document content"),
    Classified("harness", "useScratch", "B", "run-config: reverts the node to the scratch workspace"),
    Classified("harness", "listWorkspaceFiles", "B", "read-only: lists files and directories in the currently authorized workspace without modifying the document"),
    Classified("harness", "readWorkspaceFile", "B", "read-only: previews a file in the currently authorized workspace without modifying the document"),
    Classified("harness", "revealWorkspace", "B", "read-only: opens the authorized workspace in the native file manager without modifying the document"),
    Classified("harness", "getHooks", "B", "read-only: returns editable workspace hook definitions; never grants execution"),
    Classified("harness", "setHooks", "B", "run-config: opt-in local command definitions; undo must not silently restore execution behavior"),
    Classified("harness", "setShell", "B", "run-config: persists the node shell choice for subsequent tasks, not an in-flight execution"),
    Classified("harness", "removeShellAllowRule", "B", "security: immediately revokes a node's saved shell prefix; undo must not silently restore execution consent"),
    Classified("harness", "setExecutionProfile", "B", "run-config: persists the node execution profile for subsequent tasks and retires idle sessions; not wrapped in an undo command"),
    Classified("harness", "setPermissionMode", "B", "run-config: changes permission preferences for future tasks; undo must not silently change execution authorization"),
    Classified("harness", "setNetworkAlways", "B", "run-config: persists the Isolated network preference for future tasks, like setExecutionProfile, not an undoable edit"),
    Classified("harness", "getIsolationEngine", "B", "read-only: probes Docker/Podman CLI availability on the backend host"),

    # -- backend/api/intents_fal_media.py (scene) ----------------------------
    Classified("scene", "saveFalMediaDraft", "A", "content: undoable Fal Studio draft edit"),
    Classified("scene", "prepareFalMedia", "A", "content: save an exact reviewed studio draft before producing a transient quote"),
    Classified("scene", "searchFalMediaCatalog", "B", "read-only: external model catalog fetch and cache"),
    Classified("scene", "inspectFalMediaModel", "B", "read-only: external model schema fetch and cache"),
    Classified("scene", "setFalMediaFavorite", "B", "preference: persistent shared favorite model list"),
    Classified("scene", "generateFalMedia", "B", "run-lifecycle: user-confirmed billable remote inference"),
    Classified("scene", "refreshFalMedia", "B", "run-lifecycle: remote queued job status/result refresh"),
    Classified("scene", "cancelFalMedia", "B", "run-lifecycle: request remote job cancellation"),
    Classified("scene", "acknowledgeFalMediaSubmission", "B", "run-lifecycle: manual unlock after checking unconfirmed remote billing"),

    # -- backend/api/intents_settings_general.py (app-settings) -------------
    Classified("app-settings", "setActiveSection", "B", "preference: which Settings page is open"),
    Classified("app-settings", "getPricingOverrides", "B", "read-only: locally saved per-model pricing"),
    Classified("app-settings", "setPricingOverrides", "B", "preference: replace the per-model pricing table"),
    Classified("app-settings", "setShowTokenCounter", "B", "preference: appearance toggle"),
    Classified("app-settings", "setEnableSystemPrompt", "B", "preference: behavior toggle"),
    Classified("app-settings", "setNotificationPreference", "B", "preference: notification-type toggle"),
    Classified("app-settings", "setGithubToken", "B", "preference: write-only credential field, not document content"),
    Classified("app-settings", "clearGithubToken", "B", "preference: write-only credential field, not document content"),
    # ADR-006 stage 6.5:
    Classified("app-settings", "setProviderMode", "B", "preference: which provider mode is live/persisted"),
    # ADR-016 stage 16.1:
    Classified("app-settings", "setLogLevel", "B", "preference: local logging verbosity"),
    # ADR-018 stage 18.4:
    Classified("app-settings", "setAutoModelPolicy", "B", "preference: auto-routing policy, not document content"),
    # ADR-012 stage 12.2:
    Classified("app-settings", "setTheme", "B", "preference: local theme choice, not document content"),
    # ADR-012 stage 12.6:
    Classified("app-settings", "setHasCompletedOnboarding", "B", "preference: first-run wizard's own completion flag, not document content"),
    Classified("app-settings", "setMcpServers", "B", "preference: MCP server list is settings-store configuration, not document content"),
    Classified("app-settings", "revokeHarnessTrustedDir", "B", "preference: revokes a single workspace-agent folder consent in the settings store, not document content"),

    # -- backend/api/intents_settings_fal.py (app-settings) ------------------
    Classified("app-settings", "searchFalModels", "B", "read-only: fetch Fal live model catalog"),
    Classified("app-settings", "inspectFalModel", "B", "read-only: fetch model metadata/OpenAPI schema"),
    Classified("app-settings", "getFalModelPricing", "B", "read-only: current Fal model pricing"),
    Classified("app-settings", "estimateFalModelCost", "B", "read-only: current nonbinding cost estimate"),
    Classified("app-settings", "setFalApiKey", "B", "preference: protected, write-only fal API credential"),
    Classified("app-settings", "clearFalApiKey", "B", "preference: clears a saved fal credential"),
    Classified("app-settings", "submitFalJob", "B", "run-lifecycle: external billed job, not a graph edit"),
    Classified("app-settings", "runFalSync", "B", "run-lifecycle: external billed inference, not a graph edit"),
    Classified("app-settings", "refreshFalJob", "B", "run-lifecycle: query remote status/result"),
    Classified("app-settings", "cancelFalJob", "B", "run-lifecycle: request remote cancellation"),
    Classified("app-settings", "uploadFalFile", "B", "run-lifecycle: external media upload, not a graph edit"),

    # -- backend/api/intents_settings_api_provider.py (app-settings) --------
    Classified("app-settings", "setViewingApiProvider", "B", "preference: which provider sub-page is viewed"),
    Classified("app-settings", "loadApiModels", "B", "run-lifecycle: fetches a live model catalog"),
    Classified("app-settings", "saveApiConfiguration", "B", "preference: API provider/key/model configuration"),
    Classified("app-settings", "resetApiSettings", "B", "preference: API provider/key/model configuration"),

    # -- backend/api/intents_settings_ollama.py (app-settings) --------------
    Classified("app-settings", "setOllamaReasoningLevel", "B", "preference: reasoning level"),
    Classified("app-settings", "setOllamaModelAssignment", "B", "preference: per-task model assignment"),
    Classified("app-settings", "checkOllamaStatus", "B", "read-only: probes local Ollama daemon and installed executable"),
    Classified("app-settings", "startOllama", "B", "run-lifecycle: launches an already installed local Ollama application"),
    Classified("app-settings", "inspectOllamaContextModel", "B", "read-only: inspect model trained limit and memory"),
    Classified("app-settings", "setOllamaContextWindow", "B", "preference: per-model local serving budget"),
    Classified("app-settings", "scanOllamaSystem", "B", "run-lifecycle: scans/caches locally installed models"),
    Classified("app-settings", "pullOllamaModel", "B", "run-lifecycle: downloads a model"),
    Classified("app-settings", "cancelOllamaPull", "B", "run-lifecycle: cancels an active model download"),
    Classified("app-settings", "removeOllamaModel", "B", "external-store: removes a local Ollama model"),
    Classified("app-settings", "pickOllamaScanFolder", "B", "run-lifecycle: native folder pick + scan"),
    Classified("app-settings", "checkOllamaModel", "B", "read-only: transient local-model timing and tool-call probe"),
    Classified("app-settings", "cancelOllamaModelCheck", "B", "run-lifecycle: interrupts a model probe"),
    # -- backend/api/intents_settings_knowledge.py (app-settings) ------------
    Classified("app-settings", "scanKnowledgeOllamaModels", "B", "read-only: list installed local embedding models"),
    Classified("app-settings", "setKnowledgeEmbedding", "B", "preference: persisted knowledge embedding choice and consent"),
    Classified("app-settings", "testKnowledgeEmbedding", "B", "read-only: test synthetic text against selected embedding endpoint"),

    # -- backend/api/intents_settings_llama_cpp.py (app-settings) -----------
    Classified("app-settings", "setLlamaCppReasoningLevel", "B", "preference: reasoning level"),
    Classified("app-settings", "setLlamaCppChatFormat", "B", "preference: runtime tunable"),
    Classified("app-settings", "setLlamaCppNCtx", "B", "preference: runtime tunable"),
    Classified("app-settings", "setLlamaCppNGpuLayers", "B", "preference: runtime tunable"),
    Classified("app-settings", "setLlamaCppNThreads", "B", "preference: runtime tunable"),
    Classified("app-settings", "pickLlamaCppChatModelFile", "B", "preference: staged model file path, not saved until saveLlamaCppSettings"),
    Classified("app-settings", "pickLlamaCppTitleModelFile", "B", "preference: staged model file path, not saved until saveLlamaCppSettings"),
    Classified("app-settings", "setLlamaCppChatModelPath", "B", "preference: staged model file path, not saved until saveLlamaCppSettings"),
    Classified("app-settings", "setLlamaCppTitleModelPath", "B", "preference: staged model file path, not saved until saveLlamaCppSettings"),
    Classified("app-settings", "scanLlamaCppSystem", "B", "run-lifecycle: scans/caches locally installed models"),
    Classified("app-settings", "pickLlamaCppScanFolder", "B", "run-lifecycle: native folder pick + scan"),
    Classified("app-settings", "saveLlamaCppSettings", "B", "preference: runtime configuration"),

    # -- backend/api/intents_diagnostics.py (diagnostics) --------------------
    # ADR-016 stage 16.4:
    Classified("diagnostics", "exportDiagnosticBundle", "B", "read-only: assembles a redacted diagnostic snapshot, no document mutation"),
    Classified("diagnostics", "openLogFolder", "B", "read-only: opens the OS file browser, no document mutation"),

    # -- backend/api/intents_knowledge.py (knowledge, scene) - ADR-017 stage 17.5 --
    Classified("knowledge", "search", "B", "read-only: queries the local knowledge store, no document mutation"),
    Classified("knowledge", "openCitation", "B", "read-only: verifies and reads a workspace-scoped indexed source"),
    Classified("knowledge", "addFiles", "B", "external-store: launches a local knowledge import job, not a scene undo"),
    Classified("knowledge", "addFolder", "B", "external-store: launches a local folder import job, not a scene undo"),
    Classified("knowledge", "addWatchedFolder", "B", "external-store: opts a native-picked folder into knowledge sync"),
    Classified("knowledge", "removeWatchedFolder", "B", "external-store: stops a subscription without scene mutation"),
    Classified("knowledge", "listWatchedFolders", "B", "read-only: lists the workspace's explicit watches and last sync"),
    Classified("knowledge", "syncWatchedFolders", "B", "external-store: schedules existing knowledge ingestion jobs"),
    Classified("knowledge", "addChatAttachment", "B", "external-store: imports a staged chat attachment into workspace knowledge"),
    Classified("knowledge", "addWorkspaceFile", "B", "external-store: imports an authorized agent workspace file"),
    Classified("knowledge", "cancelIngest", "B", "run-lifecycle: signals cancellation of a background knowledge job"),
    Classified("knowledge", "getIngestJobs", "B", "read-only: retrieves background knowledge job progress"),
    Classified("knowledge", "getEmbeddingJobs", "B", "read-only: retrieves knowledge embedding job progress"),
    Classified("knowledge", "cancelEmbedding", "B", "run-lifecycle: cancels future embedding batches"),
    Classified("knowledge", "resumeEmbedding", "B", "run-lifecycle: resumes pending workspace embeddings"),
    Classified("knowledge", "refreshEmbeddings", "B", "run-lifecycle: restarts embedding for a changed settings choice"),
    Classified("knowledge", "listDocuments", "B", "read-only: lists current workspace collection"),
    Classified("knowledge", "openDocument", "B", "read-only: fetches indexed text for Document View"),
    Classified("knowledge", "removeDocument", "B", "external-store: deletes a workspace knowledge document"),
    Classified("knowledge", "reindexDocument", "B", "external-store: starts a job from indexed file sources"),
    Classified("knowledge", "beginUpload", "B", "external-store: starts a bounded browser file transfer"),
    Classified("knowledge", "appendUpload", "B", "external-store: stores a validated upload chunk"),
    Classified("knowledge", "finishUpload", "B", "external-store: imports the completed browser transfer"),
    Classified("knowledge", "cancelUpload", "B", "external-store: discards a browser transfer"),
    Classified("scene", "setChatIndexIntoKnowledge", "A", "content: branch-indexing opt-in is document state, same posture as setGroupColor"),

    # -- backend/api/intents_global_search.py - ADR-020 stage 20.4 --
    Classified("globalSearch", "search", "B", "read-only: queries the FTS index across graphs/documents/workspaces, no document mutation"),

    # -- backend/chat_library.py (app-chat-library) - ADR-020 stage 20.5 --
    Classified("app-chat-library", "exportWorkspace", "B", "read-only: reads chats.db and writes an external .graphlink file, no document mutation"),
    Classified("app-chat-library", "importWorkspace", "B", "whole-session: restores archive graphs, notes, pins and assets into persistent stores, not an in-document undoable change"),
)
