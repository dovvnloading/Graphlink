# <img src="assets/branding/icon-h2-branch-chevron.svg" width="36" height="36" alt=""> Graphlink

**Don’t just generate answers. Investigate them.**

Graphlink is a local-first AI investigation workbench. Explore competing hypotheses, connect evidence and assumptions to conclusions, and see which findings need review when an input changes. Keep the earlier answer, inspect what changed, and explicitly rerun the connected work you want to update.

Branching conversations, source notes, code, charts, and executable workflows share one canvas. An investigation adds a question, success criteria, evidence relationships, and a human review history to that work. A reviewed conclusion means its recorded inputs are unchanged; it is not a guarantee that the conclusion is true.

[Install Graphlink](#getting-started) · [Start an investigation](#start-an-investigation) · [Connect a model](#connect-a-model) · [Knowledge Library](#knowledge-library) · [Executable Workflows](#executable-workflows) · [MCP Connect](#mcp-connect) · [Build your first graph](#build-your-first-graph) · [Workspace agent guide](docs/WORKSPACE_AGENT.md) · [API providers](#api-providers) · [Developer guide](#development)

<picture>
  <source media="(prefers-color-scheme: dark)" srcset="docs/assets/investigations/changed-inputs-dark.png">
  <img src="docs/assets/investigations/changed-inputs-light.png" alt="An investigation preserves its earlier conclusion and marks it for review beside the original and changed cost assumptions.">
</picture>

*An input changes. The previous conclusion stays visible, and Graphlink shows the evidence that needs another look. This is the actual worked example with illustrative costs.* [Follow the investigation walkthrough](docs/INVESTIGATIONS.md).

## Getting started

Graphlink opens a native desktop window backed by a local server. For a source install, use **Python 3.12** (the version used for the dependency lock), **Node.js 24**, npm, and Git. Windows uses the WebView2 Runtime. Linux needs GTK, WebKitGTK, and PyGObject. macOS uses Cocoa and WebKit through PyObjC. [Native desktop setup by OS](docs/PLATFORM_GUI_INSTALL.md).

Clone the repository on any platform.

```sh
git clone https://github.com/dovvnloading/Graphlink.git
cd Graphlink
```

**Windows (PowerShell)**

```powershell
py -3.12 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
npm --prefix web_ui ci
npm --prefix web_ui run build
.\.venv\Scripts\python.exe graphlink_desktop.py
```

**Linux or macOS**

Prepare a Python environment with the native desktop bindings for your OS. The Linux instructions include the GTK packages and the venv option that exposes them to Python. [Platform setup](docs/PLATFORM_GUI_INSTALL.md).

From the repository root with that environment active, build and launch the app.

```sh
python -m pip install -r requirements.txt
npm --prefix web_ui ci
npm --prefix web_ui run build
python graphlink_desktop.py
```

On first launch, choose **Load Sample Workspace** in the welcome wizard to explore a small graph without a model or API key. To send your own prompts, connect a model below. To reopen the app, run the last command again. Rebuild the frontend after updating its source.

## Start an investigation

Open **Investigate** and choose **Try a worked example**. The example compares two options against a $200 monthly budget using invented cost inputs, a real grouped table calculation and a report. Review the provisional conclusion, then change one hosting cost from $90 to $190. Graphlink marks the affected conclusion **Needs review**, keeps the previous recommendation visible, and lets you preview and rerun the affected calculations. The new total becomes $230 while the old conclusion remains available for you to revise.

For your own work, enter a question and success criteria, create a guided structure or start blank, and assign roles to notes or existing canvas nodes. Link assumptions, experiments and evidence to the findings they influence. Record source excerpts and human reviews, ask Builder to investigate or challenge a conclusion, and export a Markdown report. Manual editing and the worked example need no model or API key.

Investigation relationships track meaning; existing typed bindings determine what can execute. A **Reviewed · inputs unchanged** status records freshness against a human review, not factual correctness. [Investigation guide, worked example and limits](docs/INVESTIGATIONS.md).

## Connect a model

| Where the model runs | How to get your first reply |
| --- | --- |
| **Ollama** on your machine | Open **Settings → Ollama (Local)** to check server status or **Start Ollama** if it is installed but stopped. Use **Pull** to download a model, then choose it under **Model Selection (per task) → Chat Model**. Ollama is the default on a fresh install. |
| **Llama.cpp** on your machine | In Graphlink’s Python environment, install `llama-cpp-python` with `python -m pip install llama-cpp-python`. Open **Settings → Llama.cpp (Local)**, choose a GGUF under **Chat Model File**, then **Save Settings**. Choose **Use This Provider** if it is inactive. |
| **Hosted API** or a **custom endpoint** | Open **Settings → API Endpoint**. Pick a provider, supply its credential and any requested **Base URL**, then choose **Load available models** or type the exact ID into **Default text model**. Select **Save and activate**. |

The composer shows the selected model. Its searchable picker lists installed local models and configured cloud models. Use **Model Selection (per task)** in Ollama settings or **Per-task models** in API Endpoint settings to choose separate models for naming, charts, or web research. To pin a model to a branch, open the branch root’s chat card menu and choose **Pin to Current Model**. Switch back to that provider before continuing a cloud-pinned branch.

### Local models

Graphlink can start an already-installed Ollama server, download and remove models in Settings, display capability badges, and configure a **per-model context window** with a memory estimate. It also supports locally selected llama.cpp GGUF files. For downloads, model cards, **Check**, composer and Agent model pickers, and capability warnings, see the [Local models setup guide](docs/LOCAL_MODELS.md).

## Knowledge Library

Open **Knowledge** in the top bar to import files or folders, search indexed passages, inspect sources in **Document View**, and manage watched folders that sync about every 10 minutes. **Settings → Knowledge** defaults to local keyword search; installed Ollama models or explicitly consented cloud embeddings can add semantic matches. The composer’s **Use knowledge** toggle controls retrieval for chat. See the [Knowledge Library guide](docs/KNOWLEDGE_LIBRARY.md) for imports, privacy choices, citations and agent tools.

## Build your first graph

![Panning the incident graph, searching for the database reply, jumping to it at full zoom, then choosing Branch from here and typing a follow-up question in the composer.](assets/gifs/canvas-navigation.gif)

1. On an empty canvas choose **Write a message**. Ask *“Search got slower after a deploy. What should I check first?”* Your question and the reply appear as connected cards.
2. Right-click the **reply’s header** and choose **Branch from Here**. Ask *“How would I test whether a database query regressed?”* Return to the **same original reply**, branch again, and ask *“How would I test the application layer?”* The two follow-ups now share an ancestor. Each can continue independently.
3. Click the header of the first branch’s answer, then **Ctrl-click** the second (**Cmd-click** on macOS). Open the command palette with **Ctrl+K** or **Cmd+K**, choose **Synthesize Branches**, and send *“Give me one test that distinguishes these explanations.”* The resulting card records both source branches.
4. Use **Fit All** to see the whole graph. **Save** keeps it in the **Chat Library**. To share an editable workspace, choose **Export Workspace…** in the Library. To share a snapshot, use **Export Canvas as PNG** in the command palette.

### Edit and re-run branches

![Editing the incident question in place, switching between its two saved versions, then opening Re-run from here and widening the scope to All branches below so the preview lists four replies and the skipped tool and code nodes.](assets/gifs/branch-edit-rerun.gif)

You can edit a sent **You** message in place or save the revision as a new branch. Message versions can be switched and compared in Document View; changed inputs can mark replies **Out of date** and derived cards **Upstream changed**. **Re-run from here** previews one path or all branches below and regenerates only ordinary chat replies—not agents, Builder, code sandbox, tool, plugin, or data-bound nodes. See the [branch editing and re-run user guide](docs/BRANCH_RERUN.md) for keyboard steps, scope choices, cancellation, and undo.

### Connect text to a note

To count the words in a draft, add a plain note using **Add Note** in the command palette. Open **Text input** on that note, choose the Drafter document as the **Text source**, select **Word count**, and choose **Connect**. **Run text input** writes the count into the note. After you edit the draft, the note marks its input as changed and keeps the previous count. Run it again when you want a fresh count.

You can also use a chat message or another plain note as the source. To copy its text exactly, drag its right-hand text port to the note’s left-hand port and choose **Run text input**. You can connect one source to several notes. Each destination runs separately. Disconnecting keeps its last result, and saving the graph keeps the connections for the next session. [View a connected word-count note](assets/screenshots/note-text-input.png).

### Build a chart and report from the same table

Choose **Add a table** on an empty canvas or **Add Table** in the command palette. To use an existing CSV, open **Edit CSV**, choose **Import CSV file**, then **Save table**. The starter table records 2 hours for Design, 4 for Engineering, and another 3 for Design. Choose **Team** under **Group by** and **Hours** under **Sum column**. **Create chart** and **Create report** produce a bar chart and an editable Drafter document from the same grouped totals. Choose **Fit All** to see all three cards.

![Adding the starter table, grouping Hours by Team, creating a bar chart and a report from it, then editing the first Design entry from 2 to 7 so both outputs show that their source changed.](assets/gifs/table-chart-report.gif)

In **Edit table**, change the first Design entry from 2 to 7 and choose **Save table**. Each output marks its input as changed and keeps its previous result. Choose **Rerun from table** on the chart to update Design to 10 while the report still shows 5. Rerun the report when ready. **Compare versions** lets you inspect the previous result and restore it. On a current result, **Inspect source rows** shows the original data row numbers and cell values behind each group. For Design, rows 1 and 3 contribute 7 and 3. Saving and reopening the graph preserves these versions and their source connections. [View the chart and report after a table edit](assets/screenshots/table-workflow.png).

### Run connected outputs together

To add a shared intermediate step, choose **Create grouped table** on the source, then create the chart and report from the grouped table. After editing the original table, open **Plugins → Graph Runner**, choose **Whole graph**, and select **Preview run**. The preview shows the order of the steps and which outputs need updating. The chart and report still show their old totals until you choose **Run graph**. If a report feeds a word-count note, the runner uses the updated report to calculate the count. Choose **Selected nodes** to limit the run to a branch and the inputs it needs.

![Opening Graph Runner from Plugins, previewing the whole graph with the chart and report marked ready, running it, and the chart and report updating Design to 10.](assets/gifs/graph-runner.gif)

Open Graph Runner again to inspect the saved result. If the app closed during execution, reopen the graph from the **Chat Library** and choose **Resume run**. Each completed step and its output were saved together. Deterministic text and table transforms run locally; explicit Model and MCP steps use their configured connections. Existing chat replies can supply text to a workflow. [See the completed three-step run](assets/screenshots/graph-runner.png).

To run a local AI model explicitly, start **Ollama** and install a chat model. In **Plugins → Graph Runner**, expand **Run a local model into a note**. The existing one-shot and saved model-to-note options remain available. For a multi-step workflow, choose a source and model ID, then **Create Model node**. You can connect an upstream card's named text-output handle to a Model node's text-input handle, or create a second Model from the first one's output. Connect a downstream plain note to the final Model output to copy or count its words. **Preview run** shows which nodes will run and which are waiting on a real model reply—preview does not call Ollama. **Run graph** explicitly executes and checkpoints each step in dependency order, without automatically retrying uncertain remote requests. Changed sources mark model outputs stale but preserve earlier replies. First-class Model nodes use local Ollama. MCP Connect adds explicitly configured tool steps, including remote services and write-capable tools, with server approval policies and durable receipts. Graph Runner can schedule independent branches within its selected concurrency limit; remote/cloud Model-node execution remains separate follow-on work. [Model-node workflow guide](docs/GRAPH_RUN_MODEL_NODES.md) · [One-shot model guide](docs/GRAPH_RUN_LOCAL_MODEL.md).

## Executable Workflows

Turn connected operations into repeatable work. Use **Graph Runner** for the
live canvas, or **Workflows** in the app bar to capture connected text
operations and save immutable library revisions. Insert a pinned Workflow
node in another graph, bind its inputs, preview and run it.

![Animated schematic: preview the graph, review the inputs and effects, run and inspect the receipt.](assets/gifs/workflow-preview-run.gif)

![Animated schematic: capture connected text operations, pin a library revision, insert and execute a reusable Workflow node.](assets/gifs/workflow-library.gif)

For a detached run, import a **Built-in starter** (including table-to-report,
model comparison, mapped summaries and quality gates), or open **Runs → Run from JSON**
in the Workflow library and enter a typed workflow request. Inspect the
preview and explicitly start it. Named ports, side-effect classes, human
approval gates, conditions, assertions, merges, bounded Maps and run budgets
make execution inspectable. Results and step receipts are retained by workspace.

In **Workflow library → Presets**, choose a workflow and its
inputs, choose permitted unattended effects and a cost cap, then save a
preset. Start it manually, through the scoped CLI or MCP server, or on an
interval, daily schedule or folder change while Graphlink is running. Code
execution and writes still require fresh operator approval; missed triggers
are not replayed.

![Animated schematic: approve a preset, fire a trigger, pause for an operator decision, and retain the run receipt.](assets/gifs/workflow-presets.gif)

*These three animations illustrate the execution lifecycle; they are not app recordings.*
[Executable Workflows guide](docs/WORKFLOWS.md) · [Headless CLI and MCP setup](docs/HEADLESS_MCP.md)

## MCP Connect

Enable **MCP Connect** in **Settings → Plugins**, then open **Settings → MCP servers**. Add a local stdio command or a remote Streamable HTTP endpoint, enter any required environment variables or Bearer/custom-header credentials, and choose **Test connection and discover tools**. Review the server’s tool allowlist and approval policy. HTTP authentication uses configured credentials; browser OAuth sign-in is not included.

Open **Plugins → MCP Connect**, select the server, choose **Discover tools**, and select a tool. Fill its schema-generated arguments or connect an upstream node and bind its text, JSON, or table output to an argument. **Save inputs** prepares the node for Graph Runner. **Preview tool** shows the resolved request; **Run tool** sends it after review. The node saves text, structured data, content blocks, result versions, and provenance. Compatible outputs can feed notes, local Model nodes, tables, charts, reports, or another MCP tool.

**Plugins → Graph Runner** previews connected tool steps without invoking them, waits for real upstream results, and asks for any required tool approvals. Each external call has a durable request receipt. Interrupted calls with uncertain outcomes require checking the connected service and explicitly acknowledging the receipt before another attempt; they are never automatically retried. Undo restores canvas data and saved outputs, while completed actions in the connected service remain in effect. [MCP Connect setup, workflows, limits and developer guide](docs/MCP_CONNECT.md).

## Scientific Workbench

Enable **Scientific Core** and a domain pack in **Settings → Plugins**. Open **Plugins → Scientific Workbench** to create a calculation node. For example, import a numeric CSV, branch a **Statistics** node from it, and select a measured column to compute its mean and sample standard deviation. Each result retains its inputs, method version, and source fingerprint and can be exported as JSON or CSV. [Pack specifications and worked example](docs/SCIENTIFIC_WORKBENCH.md).

![Creating a Chemistry node from Plugins, choosing Convert transmission to absorbance, loading the example scan, running it, and turning the absorbance spectrum into a chart with Chart this.](assets/gifs/scientific-workbench.gif)

### Biology Workbench

Ten biology packs sit under **Plugins → Biology Workbench**: Biology and Ecology, Plate Assays, Cell Culture, Enzyme Kinetics, Genetics, Epidemiology and Biostatistics, Pharmacokinetics, Physiology, Gene Expression and Phylogenetics. Each is enabled separately in **Settings → Plugins**. They cover quantitative work such as 4PL/5PL standard curves, qPCR ΔΔCt and Pfaffl ratios, inhibition model selection, Kaplan–Meier and Cox survival analysis, differential expression with volcano plots, population projection and tree building. Results carry verifiable receipts and typed views (plate maps, survival curves, forest plots, trees, volcano plots), and any result can be discussed in chat or turned into a methods paragraph. The packs analyse the numbers you supply; they do not fetch data from biological databases. [Biology Workbench user guide with five end-to-end workflows](docs/BIOLOGY_WORKBENCH.md) · [Pack reference pages](docs/biology/README.md).

![Creating a Plate Assays node from Plugins, fitting a 4PL standard curve to seven ELISA standards, reading the two dilution-corrected unknowns from the result table, and opening Discuss in chat with the verified result.](assets/gifs/biology-workbench.gif)

## API providers

The directory includes **26 named providers** and a **Custom endpoint** for OpenAI Chat Completions-compatible servers. Search by service or model family, such as Claude, Grok, Kimi, or Qwen. You can browse another provider’s settings while your current connection stays active.

| Directory group | Providers |
| --- | --- |
| Model labs | OpenAI, Anthropic Claude, Google Gemini, xAI, Meta, Mistral AI, DeepSeek, Cohere, Moonshot AI, Z.AI, MiniMax, Baidu Qianfan, ByteDance ModelArk, Tencent Hunyuan |
| Cloud platforms | Alibaba Cloud Model Studio, Amazon Bedrock, Azure OpenAI, Google Vertex AI, NVIDIA, Groq, Cerebras, Together AI, Fireworks AI |
| Model gateways | OpenRouter, Hugging Face Inference Providers, Perplexity |

If **Load available models** is unavailable or your deployment is missing from the list, enter its ID directly. Model discovery, tool calling, and media support vary by provider and model. The provider’s **Setup guide** links to its API documentation.

<details>
<summary>Cloud deployment details and provider directory screenshot</summary>

- **Azure OpenAI** takes your resource URL and deployment name.
- **Google Vertex AI** takes your project and location endpoint and a Google Cloud OAuth access token. Replace the token when it expires.
- **Amazon Bedrock** takes a regional endpoint and a Bedrock API key. For Runtime, use `https://bedrock-runtime.<region>.amazonaws.com/openai/v1` and enter a model or inference-profile ID. For Mantle, use `https://bedrock-mantle.<region>.api.aws/v1` for catalog discovery. Some models use the `/openai/v1` path on the same host.
- **Custom endpoint** accepts a local server without an API key on loopback. For remote services, enter a key for that URL.

![Graphlink’s provider picker filtered to cloud platforms in API Endpoint settings.](assets/screenshots/cloud-providers.png)

</details>

## Tools on the canvas

| When you want to… | Use |
| --- | --- |
| Research a claim or draft a document | **Web Research** gathers sources on a branch. **Artifact / Drafter** opens a Markdown document you can revise alongside the conversation. You can also search documents you’ve ingested into the local knowledge base. |
| Connect external tools to a workflow | **MCP Connect** discovers tools from configured stdio or Streamable HTTP servers, binds graph inputs to validated arguments, and saves structured/text/table results with provenance. Use Graph Runner for connected steps and approvals. [MCP Connect guide](docs/MCP_CONNECT.md) |
| Work with a repository | **Review Lens** reviews a GitHub pull request and links findings to lines in the diff. **Gitlink** previews proposed file changes and lets you apply selected files to a local checkout. |
| Run code or preview a page | **Virtual Environment Runner** runs Python with per-node dependencies and your user account’s permissions. **HTML Renderer** opens a separate source and preview surface. |
| Generate media | **Fal Media Studio** browses Fal’s live catalog from a canvas node. Configure **Settings → Fal.ai**, review the price, and confirm each paid generation. The node tracks the job and shows its results. [Studio guide](docs/FAL_MEDIA_STUDIO.md) · [Fal API and agent workflows](docs/FAL_AI.md) |
| Give one branch its own instructions | Add a **System Prompt** from **Plugins**, or use a **Conversation Node** to keep a linear exchange inside one card. |

### The Builder and the workspace agent

Open **Builder** to give the graph a goal. Choose **Plan the build**, edit the checklist on its plan card, then choose **Start build**. **Co-pilot** asks before edits to the canvas. **Autopilot** can make ordinary canvas edits on its own within your step, token, and time budgets. Python execution and web fetches still require approval. A paused or interrupted build can resume from its plan card. **Stop** ends the run. [View the Builder and a recipe](assets/screenshots/builder-launcher.png).

Open **Agent** for tasks involving files. It starts in a private scratch folder, or you can grant an existing project with **Choose folder…**. Its activity and approvals appear on the canvas. **Ask** is the default permission mode; **Auto-edit** skips approval for confined file edits, and **Autonomous** is Isolated-only (Docker/Podman) with narrowly vetted offline shell commands, cached-package installs and session-management exemptions. Every `python.exec` call still needs approval. The launcher's first task uses **Host**; switch to Isolated before sending subsequent work. **Always allow** stores v2 exact shell-command rules bound to the workspace, shell and profile—not prefixes—but cannot bypass sensitive-command checks. Reopening a graph resets permissions to Ask and clears saved approval grants. Models without native tool calling can use the Agent when constrained JSON output is supported.

[Workspace agent user guide](docs/WORKSPACE_AGENT.md) · [Permission modes](docs/WORKSPACE_PERMISSION_MODES.md) · [Isolated execution](docs/WORKSPACE_ISOLATION.md) · [Shell approvals](docs/WORKSPACE_SHELL_APPROVAL_AUDIT_2026-11-20.md) · [JSON tool protocol](docs/WORKSPACE_JSON_TOOLS.md).

Put reusable skills in `.graphlink/skills/<package>/SKILL.md` within your selected workspace, or in `~/.graphlink/skills/<package>/SKILL.md` to make them available to all your workspace agents. Each file needs YAML frontmatter with `name` and `description`. The agent sees only these summaries in its prompt and reads the full instructions with `skills.load` when relevant; skills cannot override tool approvals.

### Browser Agent (optional)

Browser Agent uses a disposable, headless Playwright Chromium session to render public HTTPS websites. Install the optional dependency and Chromium once:

```bash
python -m pip install "graphlink[browser]"
python -m playwright install chromium
```

Choose **Plugins → Browser Agent** to create a normal, editable workspace-agent card. Enter a target website and research goal, then run it. The agent can call `browser.run` to navigate, click, fill search fields, scroll, and extract page text, links and tables; each new site and interactive action requires approval. Its `browser.publish` tool turns an in-task capture into an undoable, source-linked canvas document and optionally a screenshot image. Browser Agent does not require a cloud model: it works with any compatible local or hosted workspace-agent model.

Browsing is **read-only at the network boundary**: non-GET methods are blocked; there are no persistent cookies, downloads, passwords, arbitrary JavaScript execution, or authenticated profiles. Pages may be incomplete if a site relies on POST APIs or third-party resources. Requests are intercepted by Graphlink and fetched over individually validated, IP-pinned public HTTPS connections. Treat all captured material as untrusted reference text. See [Browser Agent guide](docs/BROWSER_AGENT.md) for limitations, safety, setup and testing.

## Local data and privacy

Graphs and workspaces live in `~/.graphlink/chats.db`. The knowledge base has its own database at `~/.graphlink/knowledge/knowledge.db`, and stored images live under `~/.graphlink/assets/`. Local models can answer offline once installed. Hosted inference sends conversation context to the selected provider. Web research, GitHub integrations, and Fal media jobs also contact their respective services.

Saved keys and GitHub tokens live in `~/.graphlink/session.dat`. Graphlink uses account-bound Windows DPAPI when available. On macOS, Linux, or when DPAPI fails, saved credentials are plaintext. For providers that support them, Settings shows the environment variables you can use in place of a saved key. [Asset storage and cleanup](docs/ASSET_MAINTENANCE.md) · [Security policy](SECURITY.md).

## Development

The [desktop launcher](graphlink_desktop.py) starts FastAPI on loopback and opens the native webview. The Python backend owns the graph and persists edits. The React and TypeScript frontend renders the canvas and sends actions over a WebSocket. Shared types are generated from Python contracts. [Backend](backend) · [Frontend](web_ui/src/app) · [Wire contracts](contracts) · [Plugin examples](plugins).

For automation, run `python -m backend.headless --port 8765` and connect the local MCP stdio adapter. Inspection is read-only by default. Canvas edits require explicit opt-in and a separate write token. The desktop and headless launchers share the same single-instance lock for each data directory. [Headless and MCP setup](docs/HEADLESS_MCP.md).

The README screenshots and GIFs come from a seeded demo graph, so no model is needed. Run `npm --prefix web_ui run build`, then `npm --prefix web_ui run capture:screenshots` or `npm --prefix web_ui run capture:gifs`. The GIF capture needs ffmpeg 3.0 or newer.

[Contributor setup and checks](CONTRIBUTING.md) · [Codebase map](GRAPHLINK_REPO_NAVIGATION.md) · [MIT license](LICENSE)
