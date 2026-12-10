# Investigations

An investigation gives a graph a question, a standard for a useful answer, and explicit relationships between its assumptions, evidence and conclusions. Graphlink records the inputs you reviewed. When one of those inputs changes, the affected findings need review and their previous text stays available.

Open **Investigate** in the application bar, or choose **Start an investigation** on an empty canvas. Creating and reviewing an investigation does not require a model.

## Try the worked example

Choose **Try a worked example** in the Investigation dialog. The example asks **Which option fits our monthly budget?** It creates eight ordinary canvas nodes with investigation roles, including an editable cost table, a calculated grouped table, a report and a provisional conclusion.

The amounts are invented tutorial inputs, not current prices or measured evidence:

| Option | Hosting | Maintenance | Monthly total |
| --- | ---: | ---: | ---: |
| Keep current | $40 | $120 | $160 |
| Migrate | $90 | $40 | $130 |

The assumed monthly budget is $200. The initial conclusion says Migrate has the lower recurring cost by $30; it also states that migration effort and reliability have not been measured. Every item starts **Unreviewed**.

1. Select **Conclusion: Provisional recommendation**. Inspect its inputs, enter a **Review note**, and choose **Record review**. The status becomes **Reviewed · inputs unchanged**. This records your review of the current inputs; it does not validate the tutorial's invented figures.
2. Close the dialog and find **Illustrative monthly costs** on the canvas. Choose **Edit table**, change the Migrate hosting value from `90` to `190`, and choose **Save table**.
3. Open **Investigate** again. The conclusion is now **Needs review**. Its old recommendation remains visible, with the changed inputs identified.
4. Choose **Preview affected steps**. In Graph Runner, choose **Preview run** to inspect the grouped totals and report. Check both steps, then choose **Run to here** to update them. Migrate's calculated total becomes $230. Keep current remains $160.
5. Return to the conclusion. Revise its text using **Edit text**, explain the new assessment in **Review note**, and choose **Record review**. Earlier review snapshots remain in the history.

The grouped totals and report use the existing table calculation engine. Updating those results does not rewrite the manually authored conclusion or record a review on your behalf.

![The previous recommendation stays visible beside the old and changed cost inputs.](assets/investigations/changed-inputs-dark.png)

These screenshots come from the production SPA against the real local backend. [Light theme](assets/investigations/changed-inputs-light.png) · [Report before the rerun](assets/investigations/calculation-before.png) · [Report after the rerun](assets/investigations/calculation-after.png).

## Start your own investigation

Enter an **Investigation question** and answer **What would a useful answer establish?** For example:

> Should we replace our current database?
>
> Compare measured throughput and operational effort at our expected workload. Identify missing evidence and the conditions that would change the recommendation.

Choose a **Starting structure** and select **Create investigation**. A guided structure gives you places to develop hypotheses and evidence; it is not an AI-generated answer. You can also start with a blank investigation and add items as your work develops.

With **Start empty**, you can save the question and criteria before adding a node. If there are no messages, the Chat Library uses the question to name the graph. Reopen it and choose **Continue investigation** on the canvas.

![A restored question on an otherwise empty canvas.](assets/investigations/resume-question.png)

Use **Add an item** to create a note or attach an existing canvas node. Each item has one role:

| Role | What to record |
| --- | --- |
| Question | What you are trying to establish. |
| Hypothesis | An explanation or option that can be challenged. |
| Assumption | An input you are treating as given, with its limits. |
| Evidence | A supplied source, observation, measurement or result. |
| Experiment | Work that tests a hypothesis or produces evidence. |
| Claim | A statement supported or challenged by other items. |
| Conclusion | Your current assessment, including uncertainty and remaining gaps. |

These roles annotate existing nodes. They do not change a node's execution permissions or turn a note into a runnable tool.

## Connect the evidence to the finding

Select the item that receives an input, choose **Source item** and **Relationship**, then select **Add relationship**. Every relationship points from a source to the item it influences:

| Relationship | Example |
| --- | --- |
| Supports | A benchmark result supports a performance claim. |
| Contradicts | A failed reproduction contradicts a proposed explanation. |
| Is required by | A workload assumption is required by a cost conclusion. |
| Tests | An experiment tests a hypothesis. |

Changes can travel through several explicit relationships. A revised assumption can affect an experiment, its evidence and a conclusion. Unrelated items remain unaffected. A contradictory source is also relevant: if it changes, the finding that considered it needs another look.

Investigation relationships are separate from conversation ancestry and executable input bindings. Drawing a supporting relationship does not grant execution permission or cause Graph Runner to run a source. Relationships must not introduce a dependency cycle.

### Check what changed when the evidence stays the same

Suppose you are deciding whether to retire a legacy queue. The log shows three retries during a pilot. You initially treat them as expected test traffic and record a review. Later you learn the retries might have come from a production client.

1. Select the conclusion and open **Inspect inputs**. Check the log, the source details and the path from the evidence to the conclusion. Open the canvas node for the full content of a long input.
2. Remove the **Supports** relationship and add **Contradicts** from the same log. Leave the log text alone.
3. The finding now **Needs review**. Graphlink shows the removed and added relationships and keeps the earlier decision visible. Check which client sent the retries before recording another review.

![The same queue log now contradicts the decision to retire the queue. The previous supporting relationship is visible after reopening the graph.](assets/investigations/relationship-reversal.png)

## Record sources and reviews

Use **Edit details** to record a **Source label**, optional **Source URL**, and **Source excerpt**. Describe the exact passage, measurement or limitation you relied on. These fields are material you supply; adding a URL does not fetch it, authenticate it, or establish that it supports a claim. External websites are not monitored: update the excerpt or linked canvas item when your evidence changes. Knowledge Library's retrieved passage citations remain a separate feature.

For an item you have checked, enter a **Review note** and choose **Record review**. Graphlink records the item's current content and input fingerprints, along with review snapshots. The review is tied to the state you inspected; a concurrent change requires you to inspect the new state before recording it.

| Status | Meaning |
| --- | --- |
| Unreviewed | No review has been recorded for this item. |
| Reviewed · inputs unchanged | The item still matches the inputs captured by its latest review. |
| Needs review | Its content, relevant inputs or relationships have changed since that review, or a referenced input is missing. |

Freshness is not truth. A review can preserve a mistaken judgment, incomplete evidence or a bad assumption. Keep those limitations in the review note. Missing sources and blocked relationships are shown explicitly rather than silently being treated as unchanged. Moving a card on the canvas does not change its evidence.

Review tracking covers saved text, code, documents, tables, chart and research results, local images, supported chat attachments, and supported Graph Runner/MCP outputs. Local image bytes and chat attachments contribute content fingerprints; the text report records their manifests, while the saved workspace retains the images themselves. Missing image bytes block a review. Results that this version cannot track reliably, including Fal media, scientific nodes and unknown plugin states, also block review even when a source excerpt is supplied. Capture the specific result in an evidence note or a saved local image before using it in a reviewed finding.

Each new review preserves the question, success criteria, role and source reference alongside the finding. **Review history** also shows the input snapshots. The comparison highlights the span between the first and last changed lines. When a preview is truncated, open the original node to check changes beyond that excerpt. An imported review is a record from the file. It cannot authenticate who made it.

New reviews also capture the roles and relationships of direct and indirect inputs. **Recorded relationships** shows the paths used at review time. The Markdown report lists those separately from today's links. Older reviews may lack this information. Graphlink does not reconstruct earlier relationships from the current graph.

Review notes in progress stay in this tab when you switch items, close the dialog or visit Graph Runner. If the inputs change while you write, inspect the latest evidence and confirm that you checked it before submitting. Only **Record review** adds a note to the saved history. Discarding a draft, removing its item, reloading the page or opening another graph clears it.

An edited calculation, an outdated chat reply or an unfinished agent answer can block review even when the visible output looks plausible. Check the original step and rerun it, or put your interpretation in a separate evidence note. For audio, record the relevant transcript in a note. New saves flag incomplete research and script runs even when an earlier result is still visible. Older files may lack that record, so rerun uncertain steps before relying on them.

The first version supports 200 items and 800 relationships per investigation, and retains the latest 20 reviews per item. Each captured content excerpt is at most 16,000 characters; a review has a shared 64,000-character budget for finding text and input excerpts. The investigation also has a total captured-history budget. If it fills, export the report and remove obsolete items before recording more reviews. These limits keep a saved graph bounded rather than silently retaining an unlimited document history.

## Ask AI to help

**Ask AI to investigate** hands the question, success criteria and current investigation to the existing Builder in Co-pilot mode. **Challenge conclusion** asks it to look for counterevidence, unsupported assumptions and tests that would distinguish alternatives.

Builder starts with a compact index. Its investigation reader can request pages of items, source excerpts and incoming relationships. This reader omits human review notes and history. The investigation handoff and reader redact recognized credentials and private paths. Other graph tools retain their usual access to the canvas. Check what you include before using a model.

Builder can propose items, annotations and relationships. Each annotation and each replacement of tracked content requires fresh approval, even in Autopilot. A decision applies to one prompt. If the proposal or target changes while waiting, inspect a fresh proposal. Reload any browser tab left open across an upgrade before approving work.

Models cannot record a human review through these tools. A configured model is needed for AI work. Manual investigation editing, the example, review and export work without one.

## Rerun affected calculations

**Preview affected steps** is available when a tracked calculation needs a fresh result, even before the first review. It opens Graph Runner with **Run to here** selected. This includes stale investigation outputs and their prerequisites. Other downstream work stays outside the plan unless you change the scope. Choose **Preview run** and check the steps before running them. For a saved model connection on a note, use **Run a local model into a note** in Graph Runner and preview the model step separately. Existing provider configuration, source checks, approvals and interruption handling still apply.

Manually written notes and semantic relationships do not execute. A calculation can become current while a conclusion still needs your review. Decide whether the new evidence warrants revising the conclusion, and record that assessment explicitly.

## Save and share

**Save** keeps investigation roles, relationships and review history with the graph in the Chat Library. Reopening the saved graph restores those references alongside the canvas nodes. A new chat has no investigation until you start one.

If Graphlink cannot restore an investigation, it warns you and blocks saving over the original, including autosaves. Open the original with a compatible version before continuing.

**Export report** downloads a Markdown snapshot of the question, criteria, items, relationships, review status and recorded reviews. It does not run calculations or refresh external sources. Graphlink redacts recognized credentials and private paths in the report while keeping the original graph intact. Check the report for other sensitive content before sharing. Use the Chat Library's workspace export for an editable archive.
