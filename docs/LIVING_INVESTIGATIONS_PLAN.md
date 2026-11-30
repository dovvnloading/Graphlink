# Living Investigations — next-phase engineering plan

> Status: Proposed / awaiting maintainer approval. No implementation is claimed by this document.
>
> Strategy review: 2026-11-30. Reviewed baseline: [1df23f0ef1c6](https://github.com/dovvnloading/Graphlink/commit/1df23f0ef1c62565f59205b4f83c5eaa1cad6a28) (2026-11-29). This is a working plan, not a release promise. Reconcile it against the current checkout before starting each slice.
>
> Relationship to [the advanced capability roadmap](../roadmap.md): this document selects the next delivery sequence within that larger vision. It does not replace the broader roadmap or reopen capabilities that are already implemented.

## 1. Mission and product thesis

Build Graphlink into a local-first workbench for living investigations: questions, evidence, computations, alternative explanations, and decisions that remain connected as their inputs change.

**Keep the question, the evidence, the work, and the reason for a decision connected — even when any of them changes.**

Graphlink should not simply add more tools to its canvas. Its existing conversation branches, scientific calculations, knowledge retrieval, typed workflows, model comparison, and bounded agents should compound into durable work that another person can inspect, challenge, revise, reproduce where possible, and inherit.

The first release must make this real through a narrow, complete experience:

**Change one source → see what depends on it → explicitly rerun affected work → compare and retain both conclusions → reopen and share the investigation.**

Initial audience hypothesis: analysts, research engineers, scientists, software developers, and technically capable community researchers who need a defensible result rather than an ephemeral answer. This is a strategic hypothesis, not validated customer research. Prove it with real tasks.

### Principles

- Local-first ownership; disclose when data leaves the device.
- Use the existing graph, SQLite and content-addressed assets; extend rather than replace.
- Differentiate conversation ancestry, execution dependencies and evidence relationships. An annotation or support edge must never imply execution or prompt ancestry. Executable dependencies remain acyclic; evidence relationships need not.
- Make preview, historical inspection, deterministic reproduction and fresh execution distinct.
- Preserve historical inputs and outputs, explicit uncertainty, limitations and human edits.
- Treat a receipt, content hash, quote match, model agreement and human review as different kinds of evidence. None alone establishes empirical truth.
- Keep imports inert; historical permission records confer no execution authority.
- Prefer one vertical slice demonstrated against the real backend to a new abstraction that has no working consumer.
- Keep capability development and measurable end-to-end outcomes ahead of cosmetic polish.

## 2. Baseline and gaps

These are findings from the November 29 strategy review, not assertions about subsequent commits. LI-01 must verify them at the actual implementation baseline.

| Existing foundation | Next-phase gap |
| --- | --- |
| Conversation branches, synthesis, versions, selective reruns, undo | Durable source/result references and explicit cross-branch evidence |
| Table → grouped table → chart/report, selected-column fingerprints, stale indicators, comparison | Retention beyond the existing limited result versions, exact historical inputs, shared impact explanations |
| Knowledge Library, retrieval, Context Engine and citation ledger | Retained source revisions and actual dispatched context, corpus/retrieval freshness |
| Web Research with claims and supporting/conflicting quotations | Common inspection without losing native claim and evidence semantics |
| Scientific calculations with input/method fingerprints and receipts | Reusable lineage and version comparisons across the calculation and downstream products |
| Live Graph Runner, detached workflows, receipts, checkpoints, triggers and effect policies | Supported canvas capture beyond plain-note operations, explicit integration of application service host, result lineage |
| Parallel model comparison and bounded read-only subagents | Repeatable experiments and independently inspectable durable tasks |
| Workspace archives and immutable pinned pure workflow revisions | Self-contained investigation packages with selected evidence, outputs, decisions and omissions |

Specific integration seams from the reviewed baseline:

- [Workflow canvas capture](../backend/workflow/canvas.py): narrow capture path for supported text operations; do not assume all visible nodes can be captured or detached.
- [Workflow library](../backend/workflow/library.py): reusable definitions are pure. Model and external calls are effectful even when local; keep reusable pure definitions separate from admitted effectful execution.
- [Application wiring](../backend/app.py) and [workflow service host](../backend/workflow/step_services.py): reviewed desktop setup did not bind the service host into the default WorkflowService. Verify current wiring; an adapter descriptor alone does not prove an executable application path.
- [Result materialization](../backend/workflow/scratch_adapters.py): preserve references to originating run and actual inputs when publishing results.
- [Citation ledger](../backend/context_engine/citations.py), [web evidence](../graphlink_plugins/web_research/evidence_report.py), [scientific workbench](SCIENTIFIC_WORKBENCH.md): integrate through adapters; preserve native information rather than flattening it into an ambiguous score.
- [Archive portability](../backend/workspace_archive.py) and [workflow library store](../backend/workflow_library_store.py): build on transactional restoration of immutable pure pins, including externalized state.
- [External-attempt contract](GRAPH_RUN_EXTERNAL_ATTEMPTS.md): preserve the pre-dispatch durable request fence, reconciliation and no automatic retry of unknown outcomes.
- [Subagents](../backend/harness/subagents.py): build on existing bounded delegation rather than implementing a new generic agent framework.

The earlier strategy review reported 147 passing focused existing tests, 13 current generated contract sets, four successful scripted offline workflow evaluations and an offline retrieval regression fixture. Those were limited historical checks, not current CI evidence or a certification of native/runtime/model quality. Re-run the appropriate checks during implementation.

## 3. Target experience and golden scenario

Use a fictional community water-monitoring investigation (synthetic data, no real-world environmental or health claims) as the first proving ground. The user imports a CSV and a short methods document; groups measurements by site or period; creates a chart and a report; branches alternative explanations; then corrects a source value.

A minimal deterministic fixture can use the existing table workflow: Design 2 hours, Engineering 4 hours, Design 3 hours; columns Team, Hours, Cost and Notes. Group and sum Hours to obtain Design 5 and Engineering 4. Change Design's first Hours value from 2 to 7 and expect Design 10, Engineering 4. Include a separate Cost output and an independent branch. Editing Notes (not consumed) must not invalidate the Hours or Cost calculation. Editing Hours must invalidate the affected Hours-derived results, not the Cost output solely because the table revision changed. Use the actual current operation semantics when establishing the fixture.

Required user journey:

1. Import or create table and derive grouped result, chart and report using existing operations.
2. Inspect exact source revision, relevant columns/rows, method and result.
3. Save and reopen; preserve the same identities and evidence.
4. Correct the source and inspect an explanation of which outputs are affected.
5. Preview a selective rerun; no execution on observation or preview.
6. Explicitly rerun, compare old/new results, retain the old version; respect manual report edits.
7. Add a short contradictory methods document and distinguish changed retrieval context from changed consumed inputs.
8. Capture the supported pure method with named inputs, run it separately, and inspect resulting receipts.
9. Export the investigation; inspect it in a fresh workspace and explicitly reproduce the deterministic subset. No credential or permission transfer.

A secondary offline software-investigation fixture should verify that pinned repository/file references, measurements and test artifacts can fit the same reference model. Do not require a full repository agent workflow for v1.

## 4. Architecture and contracts

### 4.1 References and retained versions

Start with one existing CSV → grouped-table operation. Introduce the smallest additive reference shape necessary to identify a logical artifact, exact revision, producer/operation version and recorded dependencies. Reuse the existing assets/store, schema and migration conventions. Names in this section are conceptual; choose actual code names after reading the current code.

Retain the source snapshot used by the result, output revision, relevant selection/fingerprint and native receipt. Distinguish a mutable logical artifact from immutable revisions. Persist output and its references under the owning transactional/checkpoint boundary; prevent a visible result pointing at uncommitted provenance. Make retention pins protect historical evidence and required asset closure from ordinary pruning. Explicit user deletion/redaction must remain possible and produce a clear unavailable-evidence state.

Do not introduce a parallel graph database, duplicate every node's content, or implement all prospective Claim, Decision, Task, Experiment and Package records before the first slice works. Document migrations, older workspace behavior, rollback, workspace scope and retention/cleanup semantics before expanding the model.

### 4.2 Dependencies and freshness

Record actual consumed inputs and selection semantics. Prefer exact relevant-column/value fingerprints when the deterministic adapter knows them; use conservative dependencies where selection is not known. Preserve stable identity and original input snapshots even where a new source revision has an identical consumed slice.

Expose separate dimensions, not one misleading green check:

| Dimension/state | Meaning |
| --- | --- |
| Current against recorded inputs | Known consumed inputs still match |
| Input changed | A recorded consumed input differs |
| Retrieval context changed | Corpus, index or retrieval settings may yield different evidence |
| Needs review | A conclusion needs human or explicit task reassessment |
| Pinned historical | User intentionally retained an earlier result |
| Evidence unavailable | A required historic source/result cannot be inspected |

Distinguish changed direct inputs, downstream dependencies and review-only evidence relationships. New contradictory evidence can warrant reassessment even if every previously cited quote is unchanged. Record retrieval query, filters, corpus/index identity, ranking/embedding configuration, context budget and selected passages when available; unknown freshness is explicit. Use conservative invalidation rather than invent precise dependencies. Updating a source or corpus is not permission to execute downstream work.

### 4.3 Evidence and context

Provide a common read-only inspector with actions such as Show inputs, Show evidence, What changed?, Compare versions and Pin result. Resolve to the exact captured version or explain why unavailable. Native adapters expose the provenance they genuinely possess: source selections, chat citation ledger, claim support/conflict, scientific methods and receipts, workflow step records. Do not silently reinterpret a source citation as support for a claim.

For consequential model calls record actual dispatched context separately from preview: branch history, artifact revisions, passages, excluded/truncated material, accepted constraints, model route and destination. Preserve exact input identity or explicit unavailable/redacted state; minimize sensitive duplication. Store reviewed decisions/facts with scope, evidence and supersession, not automatically promoted model assertions.

### 4.4 Execution and reuse

Reuse current Graph Runner and detached workflow execution. No hidden runner replacement. Capture only supported operations into versioned pure definitions with named ports, adapter/version and input bindings; identify omitted/unsupported nodes, external dependencies and effects before save. Do not make local model calls pure or relax library validation. Compose a separately admitted local-model/knowledge step with pure workflow outputs. Effectful reusable definitions require separate later design and admission.

Bind actual execution to an admitted workspace and provider/collection configuration, budget, approval delivery and request identity. Visible graph changes must not retarget an active run. Preserve checkpointing, cancellation and unknown-outcome reconciliation; never automatically repeat an uncertain external request. Undo of a canvas edit does not undo external effects. A preview must never dispatch a model or tool call.

### 4.5 Portability

Extend existing archive infrastructure incrementally, with a versioned manifest for selected source snapshots, output versions, pinned workflow definitions, receipts, decisions, dependencies and omissions. Include hashes and adapter identities; validate complete required closure for claimed reproducibility. Missing dependencies may permit inspection with an explicit limitation but must prevent unsupported reproduction. Reject malformed/conflicting required entries atomically. Opening/importing is inert and cannot install or run tools, restore grants, or activate schedules. Exclude credentials, private data not selected for publication and reusable approval state. Offer three explicit actions: inspect recorded result, reproduce supported deterministic work, start a fresh admitted model/external run. The last can produce different outputs.

## 5. Milestones and scope

| Milestone | Required outcome | Exit gate |
| --- | --- | --- |
| M0 — Baseline | Current capability matrix and fixed synthetic fixtures | Every operation maps to a real route or a documented gap |
| M1 — Retain one result | CSV and grouped-table input/output revision references | Prior inputs and outputs survive edits, save/reopen and retention policy |
| M2 — Explain changes | Chart/report coverage, impact and retrieval freshness, inspector | Relevant changes are explained, unrelated work remains unaffected, no implicit runs |
| M3 — Rerun deliberately | Selective execution, compare versions, admitted local model/knowledge integration | Old/new outputs survive interruption, actual dispatched context is inspectable |
| M4 — Capture and package | Pure method capture, grounded report/decision, investigation export | Fresh workspace opens inertly and explicitly reproduces deterministic subset |
| M5 — Compare methods/models | Repeatable experiments and reviewed memory | Fixed cases expose quality, context, time and cost differences |
| M6 — Durable delegated tasks | Structured read-only work with independently inspectable results | Cancellation, partial failure and restart preserve useful completed work |

**M0–M4 = Living Investigations v1. M5–M6 = following expansion.** Reduce adapter breadth rather than cutting the complete v1 experience. If the local-model/knowledge integration is larger than estimated, ship the deterministic vertical slice as an explicit intermediate delivery, then complete M3–M4 before claiming v1.

Planning envelope from the strategy review: 10–16 weeks for M0–M4 assuming two experienced engineers plus part-time QA/review. This is speculative; a solo maintainer should work sequentially, re-estimating after LI-02/LI-03. Dependencies and verified milestones, not calendar dates, control implementation.

## 6. Implementation backlog — 15 reviewable slices

All statuses start unchecked. Each slice should normally be a focused PR (or a small sequence if warranted), following [AGENTS.md](../AGENTS.md). Locations are starting points, not permission to ignore the current repository map. Update this document with PR/issue links, actual validation and deviations as work lands. Existing implementations that satisfy a gate should be reused and verified, not rebuilt.

### M0 — Establish the baseline

- [ ] **LI-01 — Capability inventory and golden fixture (P0; no dependency).** Reconcile the older roadmap with the current checkout. Map CSV/grouped table/chart/report operations, fingerprints, saves, graph-run adapters, knowledge citation and workflow host paths. Establish synthetic fixture and a small software-reference fixture; record current behavior and known gaps. Locations: [repository navigation](../GRAPHLINK_REPO_NAVIGATION.md), [domain](../backend/domain/), [workflow](../backend/workflow/), existing table and graph-run tests. **Done:** fixture runs offline, expected results and changed/irrelevant/independent cases are documented; candidate seams identified; baseline revision recorded. No new runtime architecture in this PR.

### M1 — Retain one result

- [ ] **LI-02 — Immutable source/output references for CSV → grouped table (P0; LI-01).** Add only the minimum version/reference and snapshot retention required for the existing deterministic operation. Reuse asset and save infrastructure. Locations: table operation/state, [session save](../backend/session_save.py), [session load](../backend/session_load.py), [chat library](../backend/chat_library.py), [asset store](../backend/asset_store.py). **Done:** original source and result resolve after a second edit and a restart; identical inputs retain meaningful identity; failed publication does not leave dangling visible references; old workspaces still open. Defer generic claim/task stores.
- [ ] **LI-03 — Retention pins and lifecycle (P0; LI-02).** Preserve referenced revisions under pruning and cleanup, including explicit unavailable/redacted states. Use existing transactions, asset reachability and archive closure. **Done:** pinned result survives ordinary cleanup and repeated edits, unrelated assets remain collectible, explicit deletion has clear consequences, rollback and restart preserve consistency. Test existing database migrations, backup/restore and workspace isolation. Defer new storage engine.

### M2 — Explain changes

- [ ] **LI-04 — Chart/report lineage (P0; LI-02/03).** Attach stable references to existing grouped-table → chart/Drafter outputs and retain native receipts/row links. Locations: existing chart/table plugins, [graphlink_chart_data.py](../graphlink_chart_data.py), graph-run steps, session publication. **Done:** trace both outputs to their exact recorded source selection and method; independently compare old/new outputs; user-edited report content is not overwritten without acceptance.
- [ ] **LI-05 — Dependency impact query (P0; LI-04).** Reuse existing fingerprint and graph dependency machinery to explain direct and transitive changes. Distinguish execution and evidence links. Locations: [domain graph runner](../backend/domain/graph_runner.py), existing stale-state and planner paths. **Done:** Hours edit marks Hours-dependent outputs; unrelated Cost output and independent branch stay current; unused Notes edit does not cause false stale state; explain path and reason; no calls during source edit/preview.
- [ ] **LI-06 — Native evidence adapters and retrieval freshness (P0; LI-03/05).** Adapt chat citation ledger and Web Research claims/quotes to retained references; include retrieval scope/index/config identity and a conservative review signal. Add scientific receipt adapter as a bounded read-only validation of the shape if capacity permits. Locations: [context citations](../backend/context_engine/citations.py), knowledge store/retrieval, [evidence report](../graphlink_plugins/web_research/evidence_report.py). **Done:** historical quote resolves or is unavailable; adding a contradictory document signals retrieval/review change without pretending the previous quoted input changed; no invented semantic support; no automatic requery.
- [ ] **LI-07 — Common evidence and impact inspector (P0; LI-04–06).** Add consistent read-only inspection within the existing UI kit and graph/Document View; display inputs, revision, evidence kind, change reasons, limitations and historical pins. Locations: [web UI](../web_ui/src/app/), [design system](DESIGN_SYSTEM.md), generated contracts. **Done:** golden fixture inspectable by keyboard and both themes; source and result navigation works after reopen; distinct freshness dimensions are legible; missing evidence is explicit. Use existing tokens and component ratchets; no global canvas redesign.

### M3 — Deliberate reruns

- [ ] **LI-08 — Selective rerun and version comparison (P0; LI-05/07).** Extend existing Graph Runner previews and result comparison, not a second scheduler. Keep previous outputs, identify affected steps and unsupported operations, preserve user report edits until accept. Locations: [workflow](../backend/workflow/), [domain planner](../backend/domain/graph_runner.py), run UI. **Done:** explicit preview → run affected subset → compare; independent branch unaffected, cancellation/partial failure preserve completed work and original results; saved history survives restart. Model/network calls remain explicit.
- [ ] **LI-09 — Real application-admitted local model/knowledge path (P0; LI-06/08).** Verify service host wiring, bind one supported local model and knowledge route through ordinary application preview/admission and detached execution. Freeze workspace/configuration scope and actual dispatched context; reuse existing request fences and budgets. Locations: [app](../backend/app.py), [step services](../backend/workflow/step_services.py), [external attempt contract](GRAPH_RUN_EXTERNAL_ATTEMPTS.md). **Done:** real app integration test with deterministic fixture/provider stub plus an explicitly exercised local runtime when available; preview makes no provider request; context record reflects dispatch, workspace switch does not retarget; uncertain interrupted request is not automatically retried. Pure library remains pure; no broad hosted provider or agent admission expansion.

### M4 — Capture and package

- [ ] **LI-10 — Pure canvas method capture (P0; LI-04/08).** Expand existing capture to supported table/group/chart/report subset through explicit typed mappings. Locations: [workflow canvas](../backend/workflow/canvas.py), [library](../backend/workflow/library.py), library UI and existing contracts. **Done:** named inputs/outputs, pinned adapter versions and unsupported-node preview; capture does not execute; fresh input reproduces deterministic expected results; effectful nodes cannot enter pure library; compare captured results with canvas results. If an operation lacks a valid pure mapping, omit it visibly and implement it separately.
- [ ] **LI-11 — Grounded synthesis and decision record (P0; LI-06/07/09).** Compose manual branches into a report/decision with source links, known computations, conflicting evidence, assumptions, unresolved questions and explicit review state. Preserve ordinary editing. **Done:** evidence references remain attached to exact versions; report identifies insufficient/conflicting evidence; user can pin/supersede a conclusion; generated replacement is a proposal until accepted. Do not infer truth from a quote match or agent consensus.
- [ ] **LI-12 — Investigation export/import (P0; LI-03/10/11).** Extend existing workspace archive path with selected retained evidence and method closure. Locations: [workspace archive](../backend/workspace_archive.py), [chat library](../backend/chat_library.py), [workflow store](../backend/workflow_library_store.py), archive/UI tests. **Done:** fresh workspace opens inertly; exact pure pins and required asset refs resolve; deterministic subset can be explicitly reproduced; missing/unsupported dependencies identified; invalid conflicting required content fails atomically; no credentials, transferable approvals, schedules or detached execution authority.
- [ ] **LI-13 — v1 end-to-end proof and regression suite (P0; LI-08–12).** Exercise the full synthetic investigation using production frontend and backend, recovery fault cases, native desktop smoke, accessibility and representative performance. **Done:** all release gates in §7 pass or the release is held; native platform limitations and actual validation commands documented; user guide/demo reflects actual running software. Add durable fixtures for future regression testing. This is the v1 completion gate, not a separate feature.

### M5 — Experiments

- [ ] **LI-14 — Reviewed project context and repeatable comparison (P1; LI-09/11/13).** Build on Context Engine and existing model comparison. Store a scoped, user-approved memory/decision record with evidence and supersession. Save task, inputs, candidate routes/prompts/retrieval/methods, checks, results and usage. Locations: [Context Engine guide](CONTEXT_ENGINE.md), [model comparison guide](MODEL_COMPARISON.md), current provider routing/eval modules. **Done:** common context or route-specific differences disclosed; deterministic checks and human rubric; repeated fixture runs retain artifacts, route, reported usage, latency and known/unknown cost; human-approved facts can be edited/revoked. Optional model graders disclose configuration and limitations. Defer autonomous memory promotion and automatic model quality claims.

### M6 — Durable delegated work

- [ ] **LI-15 — Structured bounded read-only tasks (P1; LI-09/11/13/14).** Extend existing subagent/harness machinery, retain each task's input/context, allowed capabilities, route/budget, status, artifacts, evidence and unresolved questions. Start with gather evidence, verify calculation and challenge interpretation. Locations: [subagents](../backend/harness/subagents.py), existing task persistence and approval UI. **Done:** independent task inspection and controls; cancellation, failed sibling and restart retain successful outputs; parent receives structured references not just summary; no authority expansion or write-capable team orchestration in this slice. Future writes require separately reviewed isolation, ownership, tests and merge policy.

## 7. Release verification

### Structural and recovery gates

- [ ] Exact evidence revision resolves or is explicitly unavailable; source reindex cannot redirect historical references.
- [ ] Prior outputs and required snapshots survive edits, ordinary cleanup while pinned, save/reopen and archive round trip.
- [ ] Relevant edit marks only known consumers and downstream dependents; irrelevant-column/independent-branch tests pass.
- [ ] New contradictory evidence triggers retrieval/review signal even if cited bytes are unchanged.
- [ ] Source observation, preview and package import cannot authorize downstream execution.
- [ ] Manual report edits survive until a replacement is accepted.
- [ ] Pure capture rejects effectful operations; actual model admission is separate and records actual context.
- [ ] Cancellation, partial failure, crash and restart preserve completed results; uncertain external calls are never silently retried.
- [ ] Export omits credentials and reusable authority; malformed/conflicting required entries fail safely and atomically.
- [ ] Fresh workspace explicitly reproduces supported deterministic work; unavailable dependencies are surfaced.
- [ ] Existing schema compatibility, retention/cleanup, workspace scope, accessibility, performance and required CI gates hold.
- [ ] Native runtime evidence collected on supported target platforms; browser tests do not substitute for desktop tests.

### Quality and evaluation

Build 12–20 offline/controlled investigation cases including numerical traps, corrected values, missing data, conflicting documents, and cases where the correct outcome is not established. Compare with baseline Graphlink using equivalent tasks. Score deterministic results against expected outputs; review citations for correct identity AND actual support; have humans independently assess interpretive claims, conflict handling, missing-information disclosure and task completion. Measure time/actions to locate evidence and update an investigation; record model usage/cost when reported and mark unknowns. Set numeric improvement targets only after baseline measurement; do not treat model agreement as a quality oracle.

### Engineering discipline

Follow the current [AGENTS.md](../AGENTS.md), CI workflows and repo navigation. In particular retain generated Python/TS/schema parity, domain purity, undo classification, prompt registry/versioning, packaging and coverage gates, Qt removal, frontend render/token/accessibility ratchets and security boundaries. Do not loosen tests or increase limits to make a regression pass. For schema changes regenerate both artifacts and review old workspace compatibility. Run focused tests during each slice, required full CI for PRs, and applicable production-browser/native/performance tests. Record commands actually run, skips and blockers. Keep external-service tests controlled; do not require paid calls for offline CI. For runtime verification also consult [issue #1220](https://github.com/dovvnloading/Graphlink/issues/1220) and its current status.

## 8. Later expansion and deliberate non-goals

After v1 and repeatable experiments, expand the same contracts to reusable scientific methods, literature synthesis, dataset audits, incident investigations, richer document/media pipelines, plugin conformance checks and portable community-contributed methods. Asynchronous collaboration can begin with inert packages, forks, competing assumptions, proposals and explicit review/merge before real-time synchronization.

Optional formal reasoning is a separate research track: narrow propositions and verifiable proof receipts, not automatic proof of empirical claims. Preserve the experimental boundary described in [Lean toolchain status](FORMAL_LEAN_TOOLCHAIN_LOCK.md); do not block v1 on it.

Defer broad hosted-model workflow expansion, effectful reusable definitions, write-capable agent teams, universal orchestration rewrite, graph database migration, marketplace, unrestricted browser automation and real-time collaboration until the bounded first experience works. Before broadening persistent external connections or write capabilities, address documented credential-storage and worker-isolation limits; do not represent a constrained worker as a general OS security sandbox.

## 9. Reference points and product precedents

These informed the strategy review. They are inspiration, not evidence of an uncontested market or a requirement to copy a product.

- [Heptabase AI](https://wiki.heptabase.com/work-with-ai): spatial context and source navigation.
- [Miro Flows](https://help.miro.com/hc/en-us/articles/29687970855442-Flows): canvas-based multistep AI workflows.
- [marimo runtime configuration](https://docs.marimo.io/guides/configuration/runtime_configuration/): deferred reactive execution and stale outputs.
- [n8n workflow evaluation](https://docs.n8n.io/build/integrate-ai/test-and-improve-ai-workflows/understand-why-to-test.md): repeatable task evaluation.
- [LangGraph time travel](https://docs.langchain.com/oss/python/langgraph/use-time-travel): replay/fork distinction and fresh calls.
- [Galaxy Orbit](https://galaxyproject.org/agents/orbit/): close precedent in scientific investigation and recorded decisions.
- [NotebookLM source behavior](https://support.google.com/gemininotebook/answer/16215270?hl=en): relationship between source changes and existing generated outputs.

Repo reading: [README](../README.md), [original roadmap](../roadmap.md), [workflows](WORKFLOWS.md), [headless/MCP](HEADLESS_MCP.md), [knowledge](KNOWLEDGE_LIBRARY.md), [branch rerun](BRANCH_RERUN.md), [scientific workbench](SCIENTIFIC_WORKBENCH.md), [MCP Connect](MCP_CONNECT.md), [developer navigation](../GRAPHLINK_REPO_NAVIGATION.md). Use pinned review baseline for historical findings and current checkout for implementation.

## 10. Working agreement and status

- Current milestone: M0; next actionable slice: LI-01 (after maintainer approval/merge).
- For each PR, link slice ID in title/body, state dependencies and scope, list actual validation, document behavior changes, mark checklist only when accepted.
- Record new evidence and update plans when assumptions fail; do not silently expand scope or claim unverified completion.
- Use existing open issues/PRs where they already implement a slice. Do not manufacture duplicate work.
- Keep decisions, dependencies and progress in this plan; link deeper design records when necessary.

| Date | Slice / decision | Status / evidence |
| --- | --- | --- |
| 2026-11-30 | Living Investigations strategy and ordered backlog | Proposed; documentation only; review before implementation |

**First concrete engineering outcome:** make one existing grouped-table result retain the exact CSV revision it used, survive editing and reopening, and expose that earlier input. Everything else should build from that demonstrable capability.
