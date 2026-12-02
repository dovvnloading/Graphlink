import { act, render, screen, within } from "@testing-library/react";
import { StrictMode } from "react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { SettingsDialog, parseEnvLines } from "./SettingsDialog";
import { OverlayProvider, useOverlays } from "../overlays/overlays";
import { ExecutionLimitsProvider } from "../canvas/ExecutionLimitsContext";
import { WsTimeoutError, WsUnavailableError, type WsTransport } from "../../lib/ws/transport";
import { ConfirmDialog } from "../ui/ConfirmDialog";

// R7.4a: the first dedicated test file for SettingsDialog.tsx - recon for
// this increment confirmed every sibling chrome dialog built in the same
// R2.5/R2.6 batch had one except this file, a real gap rather than a
// documented decision. Focuses on the new API-provider page; General/
// Integrations are exercised indirectly through the same render/subscribe
// path and are lower-risk (no async network-shaped intents, no secrets).


const snapshot = {
  schemaVersion: 1,
  minCompatibleSchemaVersion: 1,
  revision: 1,
  activeSection: "general",
  showTokenCounter: true,
  enableSystemPrompt: true,
  notificationPreferences: { info: true, success: true, warning: true, error: true },
  githubTokenConfigured: false,
  falApiKeySource: "none",
  falJobsJson: "[]",
  falNotice: "",
  falBusy: false,
  falSyncResultJson: "",
  falDiscoveryJson: "",
  falUploadUrl: "",
  secretsEncryptedAtRest: true,
  logLevel: "INFO",
  autoModelPolicy: "cheapest-capable",
  theme: "system",
  // ADR-012 stage 12.6: required by the app-settings-state contract - see
  // OnboardingDialog.test.tsx for the surface that actually exercises this.
  hasCompletedOnboarding: false,
  // ADR-012 stage 12.6: required by the app-settings-state contract
  // (SettingsDialog.tsx's own initialState default is "Ollama (Local)").
  providerMode: "Ollama (Local)",
  activeApiProvider: "OpenAI-Compatible",
  viewingApiProvider: "OpenAI-Compatible",
  apiBaseUrl: "https://api.openai.com/v1",
  apiKeyConfigured: { openai: false, anthropic: false, gemini: false },
  apiKeySource: { openai: "none", anthropic: "none", gemini: "none" },
  apiProviders: [
    { id: "OpenAI-Compatible", label: "Custom endpoint", group: "Custom", description: "OpenAI-compatible API",
      docsUrl: "", defaultBaseUrl: "https://api.openai.com/v1", editableEndpoint: true, endpointHint: "",
      supportsCatalog: true, supportsImageGeneration: true, keySlot: "openai", envVar: "OPENAI_API_KEY" },
    { id: "Anthropic Claude", label: "Anthropic", group: "Model labs", description: "Claude",
      docsUrl: "https://platform.claude.com/docs", defaultBaseUrl: "https://api.anthropic.com", editableEndpoint: false,
      endpointHint: "", supportsCatalog: true, supportsImageGeneration: false, keySlot: "anthropic", envVar: "ANTHROPIC_API_KEY" },
    { id: "Google Gemini", label: "Google Gemini", group: "Model labs", description: "Gemini",
      docsUrl: "", defaultBaseUrl: "", editableEndpoint: false, endpointHint: "", supportsCatalog: true,
      supportsImageGeneration: true, keySlot: "gemini", envVar: "GEMINI_API_KEY" },
    { id: "Azure OpenAI", label: "Azure OpenAI", group: "Cloud platforms", description: "Deployment names",
      docsUrl: "", defaultBaseUrl: "", editableEndpoint: true, endpointHint: "Use your resource endpoint.",
      supportsCatalog: false, supportsImageGeneration: false, keySlot: "azure", envVar: "" },
  ],
  apiModels: {},
  apiModelCatalog: [],
  apiCatalogBaseUrl: "",
  apiCatalogStatus: "idle",
  apiCatalogMessage: "Model catalog has not been refreshed yet.",
  geminiStaticModels: ["gemini-2.5-flash", "gemini-2.5-pro"],
  geminiStaticImageModels: ["gemini-2.5-flash-image"],
  ollamaReasoningLevel: "high",
  ollamaCurrentModel: "",
  ollamaModelAssignments: {},
  ollamaContextWindows: {},
  ollamaContextModel: "",
  ollamaContextStatus: "idle",
  ollamaContextNotice: "",
  ollamaContextTrainedLength: 0,
  ollamaContextModelSizeBytes: 0,
  ollamaContextKvBytesPerToken: 0,
  ollamaContextAvailableMemoryBytes: 0,
  ollamaScannedModels: [],
  ollamaInventory: [],
  ollamaModelChecks: [],
  ollamaInventorySource: "",
  ollamaServerReachable: null,
  ollamaServerStatus: "checking",
  ollamaStartStatus: "idle",
  ollamaStartError: "",
  ollamaScanSummary: "No saved scan yet. Run a system scan or choose a folder to build the local model list.",
  ollamaScanStatus: "idle",
  ollamaPullStatus: "idle",
  ollamaPullModel: "",
  ollamaPullMessage: "",
  ollamaPullCompleted: 0,
  ollamaPullTotal: 0,
  ollamaRemoveStatus: "idle",
  ollamaRemoveModel: "",
  ollamaNotice: "",
  knowledgeEmbeddingSource: "off",
  knowledgeEmbeddingModel: "",
  knowledgeCloudProvider: "OpenAI",
  knowledgeCloudOptIn: false,
  knowledgeOllamaModels: [],
  knowledgeOllamaCapableModels: [],
  knowledgeScanStatus: "idle",
  knowledgeTestStatus: "idle",
  knowledgeNotice: "",
  llamaCppReasoningLevel: "high",
  llamaCppChatModelPath: "",
  llamaCppTitleModelPath: "",
  llamaCppChatFormat: "",
  llamaCppNCtx: 4096,
  llamaCppNGpuLayers: 0,
  llamaCppNThreads: 0,
  llamaCppScannedModels: [],
  llamaCppModels: [],
  llamaCppScanSummary: "No saved GGUF scan yet. Run a system scan or choose a folder to build the local model list.",
  llamaCppScanStatus: "idle",
  llamaCppNotice: "",
  // ADR-012 stage 12.6: required by the app-settings-state contract.
  harnessTrustedDirs: [],
  mcpServers: [],
};

function makeTransport() {
  const intents: unknown[][] = [];
  const requests: Array<[string, string, unknown[], number | undefined]> = [];
  // Topic-keyed, not a single shared listener slot - ADR-012 stage 12.6's
  // new Resource Limits section pulls in ExecutionLimitsProvider (below),
  // which subscribes to its own "execution-limits" topic on mount alongside
  // this dialog's own "app-settings" subscribe. Mirrors
  // ExecutionLimitsContext.test.tsx's own makeFakeTransport shape.
  const listeners = new Map<string, (payload: Record<string, unknown>) => void>();
  const transport = {
    subscribe: (topic: string, l: (payload: Record<string, unknown>) => void) => {
      listeners.set(topic, l);
      return () => {
        listeners.delete(topic);
      };
    },
    intent: (topic: string, intent: string, args: unknown[]) => {
      intents.push([topic, intent, args]);
    },
    // ADR-003 stage 3.1: SettingsDialog's own mutating call sites now go
    // through fireIntent, not the bare intent() above.
    fireIntent: (topic: string, intent: string, args: unknown[] = []) => {
      intents.push([topic, intent, args]);
    },
    request: (topic: string, intent: string, args: unknown[] = [], timeoutMs?: number) => {
      intents.push([topic, intent, args]);
      requests.push([topic, intent, args, timeoutMs]);
      return Promise.resolve(null);
    },
  } as unknown as WsTransport;
  return {
    transport,
    intents,
    requests,
    push: (payload: Record<string, unknown>) => listeners.get("app-settings")?.(payload),
    pushExecutionLimits: (payload: Record<string, unknown>) => listeners.get("execution-limits")?.(payload),
    // ADR-014 stage 14.4: the Plugins page reads a SECOND, independent
    // subscription ("app-plugins", the same topic PluginPicker.tsx already
    // reads) - separate from the dialog's own "app-settings" push above.
    pushPlugins: (payload: Record<string, unknown>) => listeners.get("app-plugins")?.(payload),
  };
}

function OpenSettingsButton() {
  const overlays = useOverlays();
  return (
    <button type="button" onClick={() => overlays.open("settings", "dialog")}>
      open settings
    </button>
  );
}

function setup(initial: Record<string, unknown> = snapshot, strict = false) {
  const user = userEvent.setup();
  const fake = makeTransport();
  render(
    <OverlayProvider>
      <OpenSettingsButton />
      {/* Mirrors App.tsx's own real wiring (ADR-012 stage 12.6 widened
          ExecutionLimitsProvider's scope to cover SettingsDialog, not just
          SceneCanvas) - without this ancestor, useExecutionLimits() inside
          the new Resource Limits page would silently fall back to blank
          text rather than exercising the real subscribe path. */}
      <ExecutionLimitsProvider transport={fake.transport}>
        <SettingsDialog transport={fake.transport} />
        <ConfirmDialog />
      </ExecutionLimitsProvider>
    </OverlayProvider>,
    { wrapper: strict ? StrictMode : undefined },
  );
  act(() => fake.push(initial));
  return { user, ...fake };
}

async function goToApiEndpoint(
  user: ReturnType<typeof userEvent.setup>,
  push: (payload: Record<string, unknown>) => void,
  overrides: Record<string, unknown> = {},
) {
  await user.click(screen.getByText("open settings"));
  await user.click(screen.getByRole("button", { name: "API Endpoint" }));
  // setActiveSection is fire-and-forget over the fake transport - nothing
  // echoes the new activeSection back automatically the way the real
  // backend's republish-on-mutation does, so the round trip is simulated
  // explicitly here (matching every other section's real activeSection
  // being server, not client, state).
  act(() => push({ ...snapshot, ...overrides, activeSection: "api endpoint" }));
}

async function goToOllama(
  user: ReturnType<typeof userEvent.setup>,
  push: (payload: Record<string, unknown>) => void,
  overrides: Record<string, unknown> = {},
) {
  await user.click(screen.getByText("open settings"));
  await user.click(screen.getByRole("button", { name: "Ollama (Local)" }));
  act(() => push({ ...snapshot, ...overrides, activeSection: "ollama (local)" }));
}

async function goToLlamaCpp(
  user: ReturnType<typeof userEvent.setup>,
  push: (payload: Record<string, unknown>) => void,
  overrides: Record<string, unknown> = {},
) {
  await user.click(screen.getByText("open settings"));
  await user.click(screen.getByRole("button", { name: "Llama.cpp (Local)" }));
  act(() => push({ ...snapshot, ...overrides, activeSection: "llama.cpp (local)" }));
}

async function goToResourceLimits(
  user: ReturnType<typeof userEvent.setup>,
  push: (payload: Record<string, unknown>) => void,
  overrides: Record<string, unknown> = {},
) {
  await user.click(screen.getByText("open settings"));
  await user.click(screen.getByRole("button", { name: "Resource Limits" }));
  act(() => push({ ...snapshot, ...overrides, activeSection: "resource limits" }));
}

async function goToMcpServers(
  user: ReturnType<typeof userEvent.setup>,
  push: (payload: Record<string, unknown>) => void,
  overrides: Record<string, unknown> = {},
) {
  await user.click(screen.getByText("open settings"));
  await user.click(screen.getByRole("button", { name: "MCP Servers" }));
  act(() => push({ ...snapshot, ...overrides, activeSection: "mcp servers" }));
}

async function goToWorkspaceAgent(
  user: ReturnType<typeof userEvent.setup>,
  push: (payload: Record<string, unknown>) => void,
  overrides: Record<string, unknown> = {},
) {
  await user.click(screen.getByText("open settings"));
  await user.click(screen.getByRole("button", { name: "Workspace Agent" }));
  act(() => push({ ...snapshot, ...overrides, activeSection: "workspace agent" }));
}

async function goToPlugins(
  user: ReturnType<typeof userEvent.setup>,
  push: (payload: Record<string, unknown>) => void,
  overrides: Record<string, unknown> = {},
) {
  await user.click(screen.getByText("open settings"));
  await user.click(screen.getByRole("button", { name: "Plugins" }));
  act(() => push({ ...snapshot, ...overrides, activeSection: "plugins" }));
}

// Settings' selects are CustomSelect.tsx (chrome/CustomSelect.tsx), not
// native <select> - opening one and picking an option is a click on the
// trigger button (named via aria-label, matching the field's own visible
// label) followed by a click on the option button that appears (findBy,
// not getBy: the option panel portals to document.body asynchronously
// after the trigger click).
async function chooseCustomOption(
  user: ReturnType<typeof userEvent.setup>,
  triggerName: string,
  optionName: string,
) {
  await user.click(screen.getByRole("button", { name: triggerName }));
  // Kit Select options include their description in the accessible name.
  await user.click(within(await screen.findByRole("listbox", { name: triggerName })).getByRole("option", { name: (name) => name.startsWith(optionName) }));
}

describe("SettingsDialog", () => {
  it("navigates to Model pricing with distinct accessible rail and list labels", async () => {
    const { user, push, intents } = setup();
    await user.click(screen.getByText("open settings"));
    await user.click(screen.getByRole("button", { name: "Model pricing" }));
    expect(intents).toContainEqual(["app-settings", "setActiveSection", ["model pricing"]]);
    act(() => push({
      ...snapshot, activeSection: "model pricing",
      pricingOverrides: [],
      effectiveModelPrices: [{ modelId: "gpt-4o-mini", provider: "OpenAI-Compatible",
        inputPerMillion: 0.15, outputPerMillion: 0.6, source: "built-in" }],
    }));
    expect(screen.getByRole("region", { name: "Model pricing" })).toBeInTheDocument();
    expect(screen.getByRole("list", { name: "Effective model prices" })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Edit pricing for OpenAI-Compatible / gpt-4o-mini" }))
      .toBeInTheDocument();
  });

  it("navigating sections fires setActiveSection with the clicked section's key", async () => {
    const { user, intents } = setup();
    await user.click(screen.getByText("open settings"));

    await user.click(screen.getByRole("button", { name: "Integrations" }));

    expect(intents).toContainEqual(["app-settings", "setActiveSection", ["integrations"]]);
  });

  it("switches sections immediately and supports roving rail arrow navigation without a server echo", async () => {
    const { user, intents } = setup();
    await user.click(screen.getByText("open settings"));
    const rail = screen.getByRole("navigation", { name: "Settings sections" });
    await user.click(within(rail).getByRole("button", { name: "Knowledge" }));
    expect(screen.getByRole("region", { name: "Knowledge" })).toBeInTheDocument();
    expect(within(rail).getByRole("button", { name: "Knowledge" })).toHaveAttribute("aria-current", "page");
    await user.keyboard("{ArrowDown}");
    expect(screen.getByRole("region", { name: "Workspace Agent" })).toBeInTheDocument();
    expect(within(rail).getByRole("button", { name: "Workspace Agent" })).toHaveFocus();
    expect(intents).toContainEqual(["app-settings", "setActiveSection", ["knowledge"]]);
    expect(intents).toContainEqual(["app-settings", "setActiveSection", ["workspace agent"]]);
  });

  it("honors targeted navigation after an acknowledged rail selection (#1142)", async () => {
    const { user, push } = setup();
    await user.click(screen.getByText("open settings"));
    const rail = () => screen.getByRole("navigation", { name: "Settings sections" });
    await user.click(within(rail()).getByRole("button", { name: "Knowledge" }));
    act(() => push({ ...snapshot, activeSection: "knowledge" }));
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("navigation", { name: "Settings sections" })).toBeNull();

    // Manage models... asks for Ollama while Settings is closed.
    act(() => push({ ...snapshot, activeSection: "ollama (local)" }));
    await user.click(screen.getByText("open settings"));
    expect(within(rail()).getByRole("button", { name: "Ollama (Local)" })).toHaveAttribute("aria-current", "page");

    // And a targeted navigation while open.
    act(() => push({ ...snapshot, activeSection: "api endpoint" }));
    expect(within(rail()).getByRole("button", { name: "API Endpoint" })).toHaveAttribute("aria-current", "page");
  });

  it("a stale snapshot does not bounce a newer rail selection (#1142)", async () => {
    const { user, push } = setup();
    await user.click(screen.getByText("open settings"));
    const rail = screen.getByRole("navigation", { name: "Settings sections" });
    await user.click(within(rail).getByRole("button", { name: "Knowledge" }));
    await user.click(within(rail).getByRole("button", { name: "Integrations" }));
    act(() => push({ ...snapshot, activeSection: "knowledge" }));
    expect(within(rail).getByRole("button", { name: "Integrations" })).toHaveAttribute("aria-current", "page");
    act(() => push({ ...snapshot, activeSection: "integrations" }));
    expect(within(rail).getByRole("button", { name: "Integrations" })).toHaveAttribute("aria-current", "page");
  });

  it("General page renders the auto model policy select at its current value", async () => {
    const { user } = setup();
    await user.click(screen.getByText("open settings"));

    expect(screen.getByRole("button", { name: "Model selection policy" })).toHaveTextContent(
      "Cheapest capable",
    );
  });

  it("choosing an auto model policy option fires setAutoModelPolicy with the option's id", async () => {
    const { user, intents } = setup();
    await user.click(screen.getByText("open settings"));

    await chooseCustomOption(user, "Model selection policy", "Best quality");

    expect(intents).toContainEqual(["app-settings", "setAutoModelPolicy", ["best-quality"]]);
  });

  it("General page renders the theme select at its current value", async () => {
    const { user } = setup();
    await user.click(screen.getByText("open settings"));

    expect(screen.getByRole("radio", { name: "Match system" })).toBeChecked();
  });

  it("choosing a theme option fires setTheme with the option's id", async () => {
    const { user, intents } = setup();
    await user.click(screen.getByText("open settings"));

    await user.click(screen.getByRole("radio", { name: "Dark" }));

    expect(intents).toContainEqual(["app-settings", "setTheme", ["dark"]]);
  });

  it("API Endpoint page renders for the real (not deferred-placeholder) section", async () => {
    const { user, push } = setup();
    await goToApiEndpoint(user, push);

    expect(screen.queryByText(/lands in R7\.4b\/R7\.4c/)).toBeNull();
    expect(screen.getByRole("region", { name: "API provider" })).toBeInTheDocument();
  });

  it("Llama.cpp page renders for the real (not deferred-placeholder) section", async () => {
    const { user, push } = setup();
    await goToLlamaCpp(user, push);

    expect(screen.queryByText(/lands in R7\.4c/)).toBeNull();
    expect(screen.getAllByText("Reasoning level").length).toBeGreaterThan(0);
  });

  it("Ollama page renders for the real (not deferred-placeholder) section", async () => {
    const { user, push } = setup();
    await goToOllama(user, push);

    expect(screen.queryByText(/lands in R7\.4c/)).toBeNull();
    expect(screen.getByRole("radiogroup", { name: "Reasoning level" })).toBeInTheDocument();
  });

  it("checks health on Settings open, focus, and each 30-second tick, stopping on close", async () => {
    const { user, intents } = setup();
    const checks = () => intents.filter((entry) =>
      entry[0] === "app-settings" && entry[1] === "checkOllamaStatus",
    );
    expect(checks()).toHaveLength(0);

    let poll: () => void = () => { throw new Error("30-second timer not registered"); };
    const realSetInterval = window.setInterval.bind(window);
    const intervalSpy = vi.spyOn(window, "setInterval").mockImplementation((handler, delay, ...args) => {
      if (delay === 30_000 && typeof handler === "function") {
        poll = handler;
        // The test uses a numeric window timer ID; Node's typings expect Timeout.
        return 2026 as unknown as ReturnType<typeof setInterval>;
      }
      return realSetInterval(handler, delay, ...args) as unknown as ReturnType<typeof setInterval>;
    });
    const clearSpy = vi.spyOn(window, "clearInterval");
    try {
      await user.click(screen.getByText("open settings"));
      expect(checks()).toHaveLength(1);
      act(() => window.dispatchEvent(new Event("focus")));
      expect(checks()).toHaveLength(2);
      act(() => poll());
      expect(checks()).toHaveLength(3);

      await user.click(screen.getByRole("button", { name: "Close Settings" }));
      expect(clearSpy).toHaveBeenCalledWith(2026);
      act(() => window.dispatchEvent(new Event("focus")));
      expect(checks()).toHaveLength(3);

      await user.click(screen.getByText("open settings"));
      expect(checks()).toHaveLength(4);
    } finally {
      intervalSpy.mockRestore();
      clearSpy.mockRestore();
    }
    expect(intents).not.toContainEqual(["app-settings", "scanOllamaSystem", []]);
  });

  it("shows a persistent unencrypted-secrets warning when DPAPI is unavailable, regardless of section", async () => {
    const { user, push } = setup();
    await user.click(screen.getByText("open settings"));
    act(() => push({ ...snapshot, secretsEncryptedAtRest: false }));

    // getByRole("alert") - not just getByText - pins the adversarial-review
    // fix that gave this banner role="alert" so screen readers actually
    // encounter it (the dialog's focus trap otherwise skips straight past
    // a non-focusable <p> to the rail buttons).
    expect(screen.getByRole("alert")).toHaveTextContent(/API keys are stored unencrypted on this system/);

    await user.click(screen.getByRole("button", { name: "Integrations" }));
    expect(screen.getByRole("alert")).toHaveTextContent(/API keys are stored unencrypted on this system/);
  });

  it("hides the unencrypted-secrets warning when secrets are encrypted at rest", async () => {
    const { user, push } = setup();
    await user.click(screen.getByText("open settings"));
    act(() => push({ ...snapshot, secretsEncryptedAtRest: true }));

    expect(screen.queryByText(/API keys are stored unencrypted on this system/)).toBeNull();
  });

  it("keeps the API key blank and shows the viewed provider's credential source", async () => {
    const { user, push } = setup();
    await goToApiEndpoint(user, push, {
      viewingApiProvider: "Anthropic Claude",
      apiKeySource: { anthropic: "environment" },
    });

    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(screen.getByText("From environment")).toBeVisible();
    expect(screen.getByText("ANTHROPIC_API_KEY")).toBeVisible();
    expect(screen.getByRole("link", { name: /setup guide/i })).toHaveAttribute("href", "https://platform.claude.com/docs");
    expect(screen.queryByLabelText("Base URL")).toBeNull();
    expect(screen.getByRole("button", { name: /load available models/i })).toBeEnabled();
  });

  it("searches by model family, selects with Enter, and drops the previous provider's drafts", async () => {
    const { user, push, intents } = setup();
    await goToApiEndpoint(user, push);
    const trigger = screen.getByRole("button", { name: "API provider" });
    await user.type(screen.getByLabelText("API key"), "draft-key");
    await user.type(screen.getByLabelText("Default text model"), "private-model");
    await user.click(trigger);
    const results = await screen.findByRole("listbox", { name: "API provider" });
    expect(within(results).getByRole("option", { name: /Anthropic/ })).toBeVisible();
    await user.click(within(results).getByRole("option", { name: /Anthropic/ }));
    expect(intents).toContainEqual(["app-settings", "setViewingApiProvider", ["Anthropic Claude"]]);
    expect(trigger).toHaveFocus();
    act(() => push({ ...snapshot, activeSection: "api endpoint", viewingApiProvider: "Anthropic Claude" }));
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(screen.getByLabelText("Default text model")).toHaveValue("");
    expect(screen.queryByLabelText("Base URL")).toBeNull();
  });

  it("keeps keyboard navigation and Escape inside Settings", async () => {
    const { user, push, intents } = setup();
    await goToApiEndpoint(user, push);
    const trigger = screen.getByRole("button", { name: "API provider" });
    await user.click(trigger);
    await user.keyboard("{ArrowDown}{Escape}");
    expect(screen.queryByRole("listbox", { name: "API provider" })).toBeNull();
    expect(screen.getByRole("dialog", { name: "Settings" })).toBeVisible();
    expect(trigger).toHaveFocus();
    await user.click(trigger);
    await user.keyboard("{ArrowDown}{Enter}");
    expect(intents).toContainEqual(["app-settings", "setViewingApiProvider", ["Anthropic Claude"]]);
  });

  it("saves one text default, leaves overrides inherited, and clears the key", async () => {
    const { user, push, intents, transport } = setup();
    await goToApiEndpoint(user, push);
    const request = transport.request;
    vi.spyOn(transport, "request").mockImplementation((topic, intent, args, timeoutMs) =>
      intent === "saveApiConfiguration" ? (request(topic, intent, args, timeoutMs), Promise.resolve({ saved: true }))
        : request(topic, intent, args, timeoutMs));
    const save = screen.getByRole("button", { name: "Save and activate" });
    expect(save).toBeDisabled();
    await user.type(screen.getByLabelText("API key"), "test-key");
    expect(save).toBeDisabled();
    await user.type(screen.getByLabelText("Default text model"), "custom-chat");
    await user.click(save);
    expect(intents).toContainEqual(["app-settings", "saveApiConfiguration", [
      "OpenAI-Compatible", snapshot.apiBaseUrl, "test-key", {
        task_chat: "custom-chat",
      },
    ]]);
    expect(await screen.findByText("Saved and activated.")).toBeInTheDocument();
    expect(screen.getByLabelText("API key")).toHaveValue("");
  });

  it("keeps the key and every edit when a save is refused, then retries deliberately (#1217)", async () => {
    const { user, push, transport } = setup();
    await goToApiEndpoint(user, push);
    let reply!: (value: unknown) => void;
    const save = vi.spyOn(transport, "request").mockImplementation(() => new Promise((resolve) => { reply = resolve; }));
    await user.type(screen.getByLabelText("API key"), "dummy-key");
    await user.type(screen.getByLabelText("Default text model"), "custom-chat");
    await user.click(screen.getByRole("button", { name: "Save and activate" }));
    // Pending: the submitted fields are frozen, so no later edit can be lost.
    expect(screen.getByRole("button", { name: "Saving…" })).toBeDisabled();
    expect(screen.getByLabelText("API key")).toBeDisabled();
    expect(screen.getByLabelText("Default text model")).toBeDisabled();
    await act(async () => reply({ saved: false, message: "The endpoint rejected the model." }));
    expect(screen.getByRole("alert")).toHaveTextContent("The endpoint rejected the model.");
    expect(screen.getByLabelText("API key")).toHaveValue("dummy-key");
    expect(screen.getByLabelText("Default text model")).toHaveValue("custom-chat");
    expect(save).toHaveBeenCalledTimes(1);
    await user.click(screen.getByRole("button", { name: "Save and activate" }));
    expect(save).toHaveBeenCalledTimes(2);
  });

  it("keeps provider controls locked and preserves settlement across a saved snapshot remount", async () => {
    const { user, push, transport } = setup();
    await goToApiEndpoint(user, push, {
      apiKeySource: { openai: "stored" }, apiKeyConfigured: { openai: true },
    });
    let reply!: (value: unknown) => void;
    const save = vi.spyOn(transport, "request").mockImplementationOnce(() =>
      new Promise(resolve => { reply = resolve; }));
    await user.type(screen.getByLabelText("API key"), "dummy-key");
    await user.type(screen.getByLabelText("Default text model"), "new-model");
    await user.click(screen.getByRole("button", { name: "Save and activate" }));
    expect(screen.getByRole("button", { name: "API provider" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Reset API settings" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Load available models" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Use saved Custom endpoint" })).toBeDisabled();
    act(() => push({ ...snapshot, activeSection: "api endpoint", providerMode: "API Endpoint",
      apiModels: { task_chat: "new-model" }, apiKeyConfigured: { openai: true },
      apiKeySource: { openai: "stored" } }));
    expect(screen.getByLabelText("Default text model")).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Saving…" }));
    expect(save).toHaveBeenCalledTimes(1);
    await act(async () => reply({ saved: true }));
    expect(screen.getByText("Saved and activated.")).toBeVisible();
    expect(screen.getByLabelText("Default text model")).toHaveValue("new-model");
    expect(screen.getByLabelText("Default text model")).toBeEnabled();
    expect(screen.getByLabelText("API key")).toHaveValue("");
  });

  it("settles a provider save under StrictMode", async () => {
    const { user, push, transport } = setup(snapshot, true);
    await goToApiEndpoint(user, push);
    vi.spyOn(transport, "request").mockResolvedValueOnce({ saved: true });
    await user.type(screen.getByLabelText("API key"), "dummy-key");
    await user.type(screen.getByLabelText("Default text model"), "new-model");
    await user.click(screen.getByRole("button", { name: "Save and activate" }));
    expect(await screen.findByText("Saved and activated.")).toBeVisible();
    expect(screen.getByLabelText("API key")).toHaveValue("");
    expect(screen.getByLabelText("Default text model")).toBeEnabled();
  });

  it("does not apply a late save response to a reopened provider form", async () => {
    const { user, push, transport } = setup();
    await goToApiEndpoint(user, push);
    let reply!: (value: unknown) => void;
    vi.spyOn(transport, "request").mockImplementationOnce(() =>
      new Promise(resolve => { reply = resolve; }));
    await user.type(screen.getByLabelText("API key"), "old-dummy-key");
    await user.type(screen.getByLabelText("Default text model"), "old-model");
    await user.click(screen.getByRole("button", { name: "Save and activate" }));
    await user.click(screen.getByRole("button", { name: "Close Settings" }));
    await user.click(screen.getByText("open settings"));
    expect(screen.getByLabelText("API key")).toHaveValue("");
    await user.type(screen.getByLabelText("API key"), "new-dummy-key");
    await user.type(screen.getByLabelText("Default text model"), "new-model");
    await act(async () => reply({ saved: true }));
    expect(screen.queryByText("Saved and activated.")).toBeNull();
    expect(screen.getByLabelText("API key")).toHaveValue("new-dummy-key");
    expect(screen.getByLabelText("Default text model")).toHaveValue("new-model");
    expect(screen.getByRole("button", { name: "Save and activate" })).toBeEnabled();
  });

  it.each(["connection closed", "transport disposed"])("treats %s after sending as an unknown save outcome", async (reason) => {
    const { user, push, transport } = setup();
    await goToApiEndpoint(user, push);
    const save = vi.spyOn(transport, "request").mockRejectedValueOnce(new WsUnavailableError(reason));
    await user.type(screen.getByLabelText("API key"), "dummy-key");
    await user.type(screen.getByLabelText("Default text model"), "new-model");
    await user.click(screen.getByRole("button", { name: "Save and activate" }));
    expect(await screen.findByText("Couldn't confirm the save")).toBeVisible();
    expect(screen.queryByText(/nothing was sent/)).toBeNull();
    expect(screen.getByLabelText("API key")).toHaveValue("dummy-key");
    expect(save).toHaveBeenCalledTimes(1);
  });

  it("reports an unconfirmed save without replaying it, and a definite offline refusal (#1217)", async () => {
    const { user, push, transport } = setup();
    await goToApiEndpoint(user, push);
    const save = vi.spyOn(transport, "request").mockRejectedValueOnce(new WsTimeoutError("timed out"))
      .mockRejectedValueOnce(new WsUnavailableError("not connected"));
    await user.type(screen.getByLabelText("API key"), "dummy-key");
    await user.type(screen.getByLabelText("Default text model"), "custom-chat");
    await user.click(screen.getByRole("button", { name: "Save and activate" }));
    expect(await screen.findByText("Couldn't confirm the save")).toBeInTheDocument();
    expect(save).toHaveBeenCalledTimes(1);
    expect(screen.getByLabelText("API key")).toHaveValue("dummy-key");
    await user.click(screen.getByRole("button", { name: "Save and activate" }));
    expect(await screen.findByText(/isn't connected, so nothing was sent/)).toBeInTheDocument();
    expect(screen.getByLabelText("API key")).toHaveValue("dummy-key");
  });

  it("preserves existing task assignments and sends only explicit overrides", async () => {
    const { user, push, intents } = setup();
    await goToApiEndpoint(user, push, {
      apiKeySource: { openai: "stored" }, apiKeyConfigured: { openai: true },
      apiModels: { task_chat: "old", task_title: "cheap", task_chart: "old", task_image_gen: "image" },
    });
    await user.clear(screen.getByLabelText("Default text model"));
    await user.type(screen.getByLabelText("Default text model"), "new");
    await user.click(screen.getByRole("button", { name: /per-task models/i }));
    expect(screen.getByLabelText("Chat naming")).toHaveValue("cheap");
    expect(screen.getByLabelText("Chart generation")).toHaveValue("old");
    expect(screen.getByLabelText("Image generation")).toHaveValue("image");
    await user.clear(screen.getByLabelText("Chart generation"));
    await user.type(screen.getByLabelText("Chart generation"), "code");
    await user.click(screen.getByRole("button", { name: "Save and activate" }));
    expect(intents).toContainEqual(["app-settings", "saveApiConfiguration", [
      "OpenAI-Compatible", snapshot.apiBaseUrl, "", {
        task_chat: "new", task_title: "cheap", task_chart: "code",
        task_image_gen: "image",
      },
    ]]);
  });

  it("requests a fresh key when the editable endpoint changes before load or save", async () => {
    const { user, push, intents } = setup();
    await goToApiEndpoint(user, push, {
      apiKeySource: { openai: "stored" }, apiKeyConfigured: { openai: true }, apiModels: { task_chat: "chat" },
    });
    const baseUrl = screen.getByLabelText("Base URL");
    const load = screen.getByRole("button", { name: /load available models/i });
    const save = screen.getByRole("button", { name: "Save and activate" });
    expect(save).toBeEnabled();
    await user.click(load);
    expect(intents).toContainEqual(["app-settings", "loadApiModels", ["OpenAI-Compatible", "", snapshot.apiBaseUrl]]);
    await user.clear(baseUrl);
    await user.type(baseUrl, "https://new.example/v1");
    expect(load).toBeDisabled();
    expect(save).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent("Enter a key for the new endpoint");
    await user.type(screen.getByLabelText("API key"), "replacement");
    expect(load).toBeEnabled();
    expect(save).toBeEnabled();
  });

  it("allows a local custom endpoint without a key and keeps remote endpoints credential-gated", async () => {
    const { user, push, intents } = setup();
    await goToApiEndpoint(user, push, { apiKeyConfigured: { openai: true }, apiModels: { task_chat: "local-model" } });
    const save = screen.getByRole("button", { name: "Save and activate" });
    const load = screen.getByRole("button", { name: /load available models/i });
    const base = screen.getByLabelText("Base URL");
    await user.clear(base);
    await user.type(base, "http://localhost.example/v1");
    expect(save).toBeDisabled();
    await user.clear(base);
    await user.type(base, "http://127.0.0.1:8080/v1");
    expect(screen.getByText("Optional for this local endpoint.")).toBeVisible();
    expect(save).toBeEnabled();
    await user.click(load);
    expect(intents).toContainEqual(["app-settings", "loadApiModels", ["OpenAI-Compatible", "", "http://127.0.0.1:8080/v1"]]);
  });

  it("offers cached model IDs only for the endpoint that produced them", async () => {
    const { user, push } = setup();
    await goToApiEndpoint(user, push, {
      apiCatalogBaseUrl: "https://previous.example/v1/",
      apiModelCatalog: [{ modelId: "previous/model", provider: "OpenAI-Compatible", capabilities: [], ready: true, available: true }],
    });
    const field = screen.getByLabelText("Default text model") as HTMLInputElement;
    expect(field.list?.options).toHaveLength(0);
    await user.clear(screen.getByLabelText("Base URL"));
    await user.type(screen.getByLabelText("Base URL"), "https://previous.example/v1");
    expect(field.list?.options[0]?.value).toBe("previous/model");
  });

  it("keeps manual deployment IDs usable without a model listing", async () => {
    const { user, push } = setup();
    await goToApiEndpoint(user, push, { viewingApiProvider: "Azure OpenAI", apiBaseUrl: "" });
    expect(screen.queryByRole("button", { name: /load available models/i })).toBeNull();
    await user.type(screen.getByLabelText("API key"), "azure-test");
    await user.type(screen.getByLabelText("Default text model"), "my-deployment");
    expect(screen.getByRole("button", { name: "Save and activate" })).toBeDisabled();
    await user.type(screen.getByLabelText("Base URL"), "https://resource.example/openai/v1");
    expect(screen.getByRole("button", { name: "Save and activate" })).toBeEnabled();
    await user.click(screen.getByRole("button", { name: /per-task models/i }));
    expect(screen.queryByLabelText("Image generation")).toBeNull();
  });

  it("preserves Gemini offline suggestions and offers a live refresh", async () => {
    const { user, push } = setup();
    await goToApiEndpoint(user, push, {
      viewingApiProvider: "Google Gemini", apiKeySource: { gemini: "environment" },
      apiModelCatalog: [{ modelId: "gemini-new", provider: "Google Gemini", capabilities: ["text"], ready: true, available: true }],
    });
    expect(screen.getByRole("button", { name: /load available models/i })).toBeEnabled();
    const field = screen.getByLabelText("Default text model") as HTMLInputElement;
    expect(Array.from(field.list?.options ?? [], (option) => option.value)).toEqual([
      "gemini-new", ...snapshot.geminiStaticModels,
    ]);
    await user.click(screen.getByRole("button", { name: /per-task models/i }));
    expect(screen.getByLabelText("Image generation")).toBeVisible();
  });

  it("explains a failed refresh while retaining the manual save path", async () => {
    const { user, push } = setup();
    await goToApiEndpoint(user, push, {
      apiCatalogStatus: "error", apiCatalogMessage: "Model discovery is unavailable.",
      apiKeyConfigured: { openai: true }, apiModels: { task_chat: "manual-model" },
    });
    expect(screen.getByRole("status")).toHaveTextContent("Model discovery is unavailable");
    expect(screen.getByRole("button", { name: "Save and activate" })).toBeEnabled();
  });

  it("requires confirmation to reset all providers and clears local drafts too", async () => {
    const { user, push, intents } = setup();
    await goToApiEndpoint(user, push);
    await user.clear(screen.getByLabelText("Base URL"));
    await user.type(screen.getByLabelText("Base URL"), "https://custom.example/v1");
    await user.type(screen.getByLabelText("Default text model"), "test");
    await user.click(screen.getByText("Reset API settings"));
    expect(intents.some(([, intent]) => intent === "resetApiSettings")).toBe(false);
    expect(screen.getByRole("alert")).toHaveTextContent(/cannot be undone/);
    await user.click(screen.getByText("Cancel"));
    expect(screen.queryByText("Confirm reset")).toBeNull();
    await user.click(screen.getByText("Reset API settings"));
    await user.click(screen.getByText("Confirm reset"));
    expect(intents).toContainEqual(["app-settings", "resetApiSettings", []]);
    expect(screen.getByLabelText("Base URL")).toHaveValue(snapshot.apiBaseUrl);
    expect(screen.getByLabelText("Default text model")).toHaveValue("");
  });

  it("clicking a reasoning level radio fires setLlamaCppReasoningLevel", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push);

    await user.click(screen.getByRole("radio", { name: "Low" }));

    expect(intents).toContainEqual(["app-settings", "setLlamaCppReasoningLevel", ["low"]]);
  });

  it("shows 'No model selected' when no chat model path is set", async () => {
    const { user, push } = setup();
    await goToLlamaCpp(user, push, { llamaCppChatModelPath: "" });

    expect(screen.getByText("No model selected")).toBeInTheDocument();
  });

  it("shows the current active GGUF's basename, not its full path", async () => {
    const { user, push } = setup();
    await goToLlamaCpp(user, push, { llamaCppChatModelPath: "C:\\models\\chat.gguf" });

    expect(screen.getAllByText("chat.gguf")).toHaveLength(2);
  });

  it("System Scan fires scanLlamaCppSystem and disables while running", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push, { llamaCppScanStatus: "running" });

    expect(screen.getByRole("button", { name: "Scanning…" })).toBeDisabled();

    act(() => push({ ...snapshot, activeSection: "llama.cpp (local)", llamaCppScanStatus: "idle" }));
    await user.click(screen.getByText("System scan"));

    expect(intents).toContainEqual(["app-settings", "scanLlamaCppSystem", []]);
  });

  it("Scan Folder... fires pickLlamaCppScanFolder (no longer a deferred placeholder)", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push);

    await user.click(screen.getByText("Scan folder…"));

    expect(intents).toContainEqual(["app-settings", "pickLlamaCppScanFolder", []]);
  });

  it("Scan Folder... is disabled while a scan is running", async () => {
    const { user, push } = setup();
    await goToLlamaCpp(user, push, { llamaCppScanStatus: "running" });

    expect(screen.getByRole("button", { name: "Scan folder…" })).toBeDisabled();
  });

  it("the shared scanned-models datalist populates from llamaCppScannedModels", async () => {
    const { user, push } = setup();
    await goToLlamaCpp(user, push, { llamaCppScannedModels: ["C:/models/a.gguf", "C:/models/b.gguf"] });

    const datalist = document.getElementById("settings-llama-cpp-scanned-models");
    expect(datalist?.querySelectorAll("option")).toHaveLength(2);
  });

  it("the Scanned chat model select only appears once models are scanned, and selecting one fires setLlamaCppChatModelPath", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push);
    expect(screen.queryByLabelText("Scanned chat model")).toBeNull();

    await goToLlamaCpp(user, push, { llamaCppScannedModels: ["C:/models/a.gguf"] });
    // basename(path) is what the option is actually labeled - see
    // CustomSelect's options={state.llamaCppScannedModels.map(...)} call in
    // SettingsDialog.tsx, not the raw path.
    await chooseCustomOption(user, "Scanned chat model", "a.gguf");

    expect(intents).toContainEqual(["app-settings", "setLlamaCppChatModelPath", ["C:/models/a.gguf"]]);
  });

  it("the Scanned chat model select shows the blank placeholder when the configured path isn't in the scanned list", async () => {
    const { user, push } = setup();
    await goToLlamaCpp(user, push, {
      llamaCppScannedModels: ["C:/models/a.gguf", "C:/models/b.gguf"],
      llamaCppChatModelPath: "C:/models/not-in-the-scanned-list.gguf",
    });

    // CustomSelect's trigger is a <button>, not a native <select> - its
    // "current value" is its own displayed text, not a .value DOM property.
    expect(screen.getByRole("button", { name: "Scanned chat model" })).toHaveTextContent("Select a scanned model…");
  });

  it("Chat model file shows 'No file selected' by default and Browse fires pickLlamaCppChatModelFile", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push);

    expect(screen.getByText("No file selected")).toBeInTheDocument();
    const browseButtons = screen.getAllByRole("button", { name: "Browse…" });
    await user.click(browseButtons[0]);

    expect(intents).toContainEqual(["app-settings", "pickLlamaCppChatModelFile", []]);
  });

  it("Chat model file shows the staged path once one is set", async () => {
    const { user, push } = setup();
    await goToLlamaCpp(user, push, { llamaCppChatModelPath: "C:/models/chat.gguf" });

    expect(screen.getByText("C:/models/chat.gguf")).toBeInTheDocument();
  });

  it("Chat naming file shows a reuse fallback by default and its own Browse fires pickLlamaCppTitleModelFile", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push);

    expect(screen.getByText("Reusing the main chat model")).toBeInTheDocument();
    const browseButtons = screen.getAllByRole("button", { name: "Browse…" });
    await user.click(browseButtons[1]);

    expect(intents).toContainEqual(["app-settings", "pickLlamaCppTitleModelFile", []]);
  });

  it("Chat format override fires setLlamaCppChatFormat", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push);

    await user.type(screen.getByLabelText("Chat format override"), "x");

    expect(intents).toContainEqual(["app-settings", "setLlamaCppChatFormat", ["x"]]);
  });

  it("Context window fires setLlamaCppNCtx with the parsed number", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push);

    const field = screen.getByLabelText("Context window");
    await user.clear(field);
    await user.type(field, "8192");

    expect(intents).toContainEqual(["app-settings", "setLlamaCppNCtx", [8192]]);
  });

  it("shows configured GGUF cards with header metadata and capability badges", async () => {
    const path = "C:/models/chat-Q4_K_M.gguf";
    const { user, push } = setup();
    await goToLlamaCpp(user, push, {
      llamaCppChatModelPath: path,
      llamaCppNCtx: 8192,
      llamaCppModels: [{
        path, name: "chat-Q4_K_M.gguf", sizeBytes: 4 * 1024 ** 3,
        quantization: "Q4_K_M", trainedContextLength: 32768, capabilities: ["chat"],
      }],
    });

    const card = screen.getByRole("group", { name: "chat-Q4_K_M.gguf" });
    expect(card).toHaveClass("settings-ollama-model-card");
    expect(within(card).getByText("4.0 GiB on disk")).toBeInTheDocument();
    expect(within(card).getByText("Q4_K_M")).toBeInTheDocument();
    expect(within(card).getByText("Trained context: 32,768 tokens")).toBeInTheDocument();
    expect(within(card).getByText("chat")).toHaveClass("settings-ollama-capability");
    expect(within(card).getByRole("spinbutton", { name: "Context window" })).toHaveValue(8192);
  });

  it("shows separate chat and naming cards without inventing missing GGUF details", async () => {
    const chat = "C:/models/chat.gguf";
    const naming = "C:/models/naming.gguf";
    const { user, push } = setup();
    await goToLlamaCpp(user, push, {
      llamaCppChatModelPath: chat, llamaCppTitleModelPath: naming,
      llamaCppModels: [
        { path: chat, name: "chat.gguf", sizeBytes: null, quantization: "", trainedContextLength: null, capabilities: [] },
        { path: naming, name: "naming.gguf", sizeBytes: 1024, quantization: "F16",
          trainedContextLength: 4096, capabilities: [] },
      ],
    });

    const chatCard = screen.getByRole("group", { name: "chat.gguf" });
    const namingCard = screen.getByRole("group", { name: "naming.gguf" });
    expect(within(chatCard).getByText("Unknown on disk")).toBeInTheDocument();
    expect(within(chatCard).getByText("Unknown quantization")).toBeInTheDocument();
    expect(within(chatCard).getByText("Trained context: Unverified")).toBeInTheDocument();
    expect(within(chatCard).getByText("Capabilities unavailable")).toBeInTheDocument();
    expect(within(namingCard).getByText("1.0 KiB on disk")).toBeInTheDocument();
    expect(within(namingCard).getByText("F16")).toBeInTheDocument();
    expect(within(namingCard).queryByRole("spinbutton")).toBeNull();
    expect(screen.getAllByRole("spinbutton", { name: "Context window" })).toHaveLength(1);
  });

  it("keeps the shared llama.cpp context control keyboard-editable on the chat card", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push, { llamaCppChatModelPath: "C:/models/chat.gguf" });
    const chatCard = screen.getByRole("group", { name: "chat.gguf" });
    const field = within(chatCard).getByRole("spinbutton", { name: "Context window" });

    await user.click(field);
    await user.clear(field);
    await user.keyboard("8192");
    expect(intents).toContainEqual(["app-settings", "setLlamaCppNCtx", [8192]]);
    // The kit NumberField's increase stepper sits between the input and the next field.
    const next = screen.getByLabelText("Chat format override");
    for (let i = 0; i < 3 && document.activeElement !== next; i += 1) await user.tab();
    expect(next).toHaveFocus();
  });

  it("GPU layers fires setLlamaCppNGpuLayers with the parsed number", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push);

    const field = screen.getByLabelText("GPU layers");
    await user.clear(field);
    await user.type(field, "20");

    expect(intents).toContainEqual(["app-settings", "setLlamaCppNGpuLayers", [20]]);
  });

  it("CPU threads fires setLlamaCppNThreads with the parsed number", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push);

    const field = screen.getByLabelText("CPU threads");
    await user.clear(field);
    await user.type(field, "4");

    expect(intents).toContainEqual(["app-settings", "setLlamaCppNThreads", [4]]);
  });

  it("an llamaCppNotice renders as an inline error", async () => {
    const { user, push } = setup();
    await goToLlamaCpp(user, push, { llamaCppNotice: "Chat model file cannot be empty." });

    expect(screen.getByText("Chat model file cannot be empty.")).toBeInTheDocument();
  });

  it("Save settings fires saveLlamaCppSettings", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push);

    await user.click(screen.getByText("Save settings"));

    expect(intents).toContainEqual(["app-settings", "saveLlamaCppSettings", []]);
  });

  it("Llama.cpp page offers a switch action when a different mode is active, and it fires setProviderMode", async () => {
    const { user, push, intents } = setup();
    await goToLlamaCpp(user, push, { providerMode: "Ollama (Local)" });

    expect(
      screen.getByText("Llama.cpp (Local) is configured here, but Ollama (Local) is the active provider mode."),
    ).toBeInTheDocument();

    await user.click(screen.getByRole("button", { name: "Use this provider" }));

    expect(intents).toContainEqual(["app-settings", "setProviderMode", ["Llama.cpp (Local)"]]);
  });

  it("reports the active cloud profile even when a different provider is being viewed", async () => {
    const { user, push } = setup();
    await goToApiEndpoint(user, push, {
      providerMode: "API Endpoint", viewingApiProvider: "Anthropic Claude",
    });
    expect(screen.getByText("Custom endpoint")).toBeVisible();
    expect(screen.queryByRole("button", { name: /use saved/i })).toBeNull();
  });

  it("can reactivate the saved cloud profile while a local mode is active", async () => {
    const { user, push, intents } = setup();
    await goToApiEndpoint(user, push, { apiKeySource: { openai: "stored" } });
    await user.click(screen.getByRole("button", { name: "Use saved Custom endpoint" }));
    expect(intents).toContainEqual(["app-settings", "setProviderMode", ["API Endpoint"]]);
  });

  // ADR-012 stage 12.6: the new read-only Resource Limits section - the SAME
  // useExecutionLimits() disclosure CodeExecutionApprovalPanel.tsx renders
  // before a human approves code execution, made reachable ahead of time
  // instead of only mid-approval. No fireIntent call exists on this page at
  // all (see ResourceLimitsPage's own doc comment), so unlike every other
  // section above there is nothing here to pin an intents assertion to -
  // these tests only cover rendering.
  it("navigating to Resource Limits fires setActiveSection with its own key", async () => {
    const { user, push, intents } = setup();
    await goToResourceLimits(user, push);

    expect(intents).toContainEqual(["app-settings", "setActiveSection", ["resource limits"]]);
  });

  it("Resource Limits page renders the Virtual Environment Runner disclosure text", async () => {
    const { user, push, pushExecutionLimits } = setup();
    await goToResourceLimits(user, push);
    act(() =>
      pushExecutionLimits({
        schemaVersion: 1,
        minCompatibleSchemaVersion: 1,
        revision: 1,
        codeSandboxResourceLimitsText:
          "Execution is capped at approximately 2 GB of memory and 64 concurrent processes. Binary packages only.",
      }),
    );

    expect(
      screen.getByText(
        "Execution is capped at approximately 2 GB of memory and 64 concurrent processes. Binary packages only.",
      ),
    ).toBeInTheDocument();
  });

  it("Resource Limits page falls back to a placeholder message before any snapshot arrives", async () => {
    const { user, push } = setup();
    await goToResourceLimits(user, push);

    expect(screen.getByText("No resource limits have been reported for this system yet.")).toBeInTheDocument();
  });

  describe("Workspace Agent trusted folders", () => {
    it("opens a dedicated Settings section and explains the empty state", async () => {
      const { user, push, intents } = setup();
      await goToWorkspaceAgent(user, push);

      expect(intents).toContainEqual(["app-settings", "setActiveSection", ["workspace agent"]]);
      expect(screen.getByText(/No trusted folders/)).toBeInTheDocument();
    });

    it("shows the exact paths and revokes only the selected grant", async () => {
      const alpha = "/home/user/projects/alpha";
      const beta = "/home/user/projects/beta/nested";
      const { user, push, intents } = setup();
      await goToWorkspaceAgent(user, push, { harnessTrustedDirs: [alpha, beta] });

      expect(screen.getByText(alpha)).toBeInTheDocument();
      expect(screen.getByText(beta)).toBeInTheDocument();
      expect(screen.getByRole("button", { name: `Revoke access to ${alpha}` })).toBeInTheDocument();
      await user.click(screen.getByRole("button", { name: `Revoke access to ${beta}` }));

      expect(intents).toContainEqual(["app-settings", "revokeHarnessTrustedDir", [beta]]);
      act(() => push({ ...snapshot, activeSection: "workspace agent", harnessTrustedDirs: [alpha] }));
      expect(screen.getByText(alpha)).toBeInTheDocument();
      expect(screen.queryByText(beta)).not.toBeInTheDocument();
    });
  });

  // ADR-012 stage 12.6: the MCP Servers page - the deferred UI half of
  // ADR-007 stage 7.5's MCP client. Every mutation sends the FULL updated
  // array via setMcpServers (bulk-replace, matching SettingsManager.
  // set_mcp_servers' own "replace the whole collection" posture), so each
  // mutating test below pins the exact resulting array, not just that SOME
  // intent fired.
  describe("MCP Servers page", () => {
    const fsServer = {
      id: "fs-id",
      transport: "stdio",
      url: "",
      headerKeys: [],
      name: "fs",
      command: "npx",
      args: ["-y", "server-filesystem"],
      scopes: [],
      approval: "always",
      enabledTools: [],
      enabled: true,
      timeout: 30,
      envKeys: [],
    };

    it("navigating to MCP Servers fires setActiveSection with its own key", async () => {
      const { user, push, intents } = setup();
      await goToMcpServers(user, push);

      expect(intents).toContainEqual(["app-settings", "setActiveSection", ["mcp servers"]]);
    });

    it("shows a placeholder when no servers are configured", async () => {
      const { user, push } = setup();
      await goToMcpServers(user, push);

      expect(screen.getByText("No MCP servers")).toBeInTheDocument();
    });

    it("lists a configured server's name, command+args, and enabled state", async () => {
      const { user, push } = setup();
      await goToMcpServers(user, push, { mcpServers: [fsServer] });

      expect(screen.getByText("fs")).toBeInTheDocument();
      expect(screen.getByText("npx -y server-filesystem")).toBeInTheDocument();
      expect(screen.getByRole("switch")).toBeChecked();
    });

    // SECURITY-FIX (mcp-approval-auto-invisible-in-settings-ui): before this
    // fix, a server's approval policy (backend/tools.py's ApprovalPolicy -
    // "auto" runs a server's tools with NO human confirmation in either
    // Builder mode) had no visible control surface on this page at all.
    // These two tests prove the fix closes that: an "auto" server renders
    // visibly AND distinctly (a dedicated class, not just different text)
    // from an "always" server, so the two are genuinely distinguishable to
    // someone glancing at the page.
    it("renders an approval=\"auto\" server's policy visibly, styled as the risky state", async () => {
      const autoServer = { ...fsServer, id: "auto-id", approval: "auto" };
      const { user, push } = setup();
      await goToMcpServers(user, push, { mcpServers: [autoServer] });

      const approvalText = screen.getByText("Approval: Auto (no confirmation)");
      expect(approvalText).toBeInTheDocument();
      expect(approvalText).toHaveClass("settings-mcp-server-approval-auto");
    });

    it("renders an approval=\"always\" server's policy distinctly from the auto case", async () => {
      const { user, push } = setup();
      await goToMcpServers(user, push, { mcpServers: [fsServer] });

      const approvalText = screen.getByText("Approval: Always confirm");
      expect(approvalText).toBeInTheDocument();
      expect(approvalText).not.toHaveClass("settings-mcp-server-approval-auto");
      expect(screen.queryByText("Approval: Auto (no confirmation)")).not.toBeInTheDocument();
    });

    it("shows a server's granted scopes, or a placeholder when none are declared", async () => {
      const scopedServer = { ...fsServer, id: "scoped-id", scopes: ["graph.read", "graph.mutate"] };
      const { user, push } = setup();
      await goToMcpServers(user, push, { mcpServers: [scopedServer, fsServer] });

      expect(screen.getByText("Scopes: graph.read, graph.mutate")).toBeInTheDocument();
      expect(screen.getByText("Scopes: No declared scopes")).toBeInTheDocument();
    });

    it("unchecking a server's enabled toggle fires setMcpServers with the full array, that entry flipped", async () => {
      const { user, push, intents } = setup();
      await goToMcpServers(user, push, { mcpServers: [fsServer] });

      await user.click(screen.getByRole("switch"));

      expect(intents).toContainEqual([
        "app-settings",
        "setMcpServers",
        [[{ ...fsServer, enabled: false }]],
      ]);
    });

    it("Add Server stays disabled until both a name and a command are filled in", async () => {
      const { user, push } = setup();
      await goToMcpServers(user, push);

      const addButton = screen.getByRole("button", { name: "Add server" });
      expect(addButton).toBeDisabled();

      await user.type(screen.getByLabelText("Server name"), "git");
      expect(addButton).toBeDisabled();

      await user.type(screen.getByLabelText("Command"), "uvx");
      expect(addButton).toBeEnabled();
    });

    it("Add Server fires setMcpServers with the full array plus the new entry (args split on whitespace), and clears the draft", async () => {
      const { user, push, intents } = setup();
      await goToMcpServers(user, push, { mcpServers: [fsServer] });

      await user.type(screen.getByLabelText("Server name"), "git");
      await user.type(screen.getByLabelText("Command"), "uvx");
      await user.type(screen.getByLabelText("Arguments (optional, space-separated)"), "mcp-server-git --repo /tmp");
      await user.click(screen.getByRole("button", { name: "Add server" }));

      expect(intents).toContainEqual([
        "app-settings",
        "setMcpServers",
        [[
          fsServer,
          {
            name: "git",
            command: "uvx",
            args: ["mcp-server-git", "--repo", "/tmp"],
            scopes: [],
            approval: "always",
            enabledTools: [],
            enabled: true,
            timeout: 30,
            // The add path is the one place env VALUES go out (the user just
            // typed them); every other edit omits `env` entirely so the
            // backend keeps what is stored. Empty here because this test
            // typed no variables.
            envKeys: [],
            env: {},
          },
        ]],
      ]);
      expect(screen.getByLabelText("Server name")).toHaveValue("");
      expect(screen.getByLabelText("Command")).toHaveValue("");
      expect(screen.getByLabelText("Arguments (optional, space-separated)")).toHaveValue("");
    });

    it('Add Server with no arguments typed sends an empty args array, not [""]', async () => {
      const { user, push, intents } = setup();
      await goToMcpServers(user, push);

      await user.type(screen.getByLabelText("Server name"), "git");
      await user.type(screen.getByLabelText("Command"), "uvx");
      await user.click(screen.getByRole("button", { name: "Add server" }));

      const addCall = intents.find(([, intent]) => intent === "setMcpServers");
      expect(addCall).toBeDefined();
      const [, , args] = addCall as [string, string, unknown[]];
      const [addedServers] = args as [{ name: string; args: string[] }[]];
      expect(addedServers[0].args).toEqual([]);
    });

    it("Remove fires setMcpServers with the full array minus that entry", async () => {
      const gitServer = {
        id: "git-id",
        transport: "stdio",
        url: "",
        headerKeys: [],
        name: "git",
        command: "uvx",
        args: [],
        scopes: [],
        approval: "always",
        enabledTools: [],
        enabled: true,
        timeout: 30,
        envKeys: [],
      };
      const { user, push, intents } = setup();
      await goToMcpServers(user, push, { mcpServers: [fsServer, gitServer] });

      await user.click(screen.getByRole("button", { name: "Actions for fs" }));
      await user.click(await screen.findByRole("menuitem", { name: "Remove" }));
      expect(intents.some(([, intent]) => intent === "setMcpServers")).toBe(false);
      await user.click(await screen.findByRole("button", { name: "Remove server" }));

      expect(intents).toContainEqual(["app-settings", "setMcpServers", [[gitServer]]]);
    });
  });

  // ADR-014 stage 14.4: install-time consent for discovered third-party
  // plugins. Reads a SEPARATE topic ("app-plugins", via pushPlugins) than
  // every other section in this file - each test below pushes both the
  // "app-settings" snapshot (to select the Plugins section) and, where
  // needed, a distinct "app-plugins" snapshot carrying the new `grants`
  // field, mirroring how the Resource Limits tests above push
  // "execution-limits" independently of "app-settings".
  describe("Plugins page", () => {
    const helloGrant = { pluginId: "hello_node", name: "Hello Node", scopes: ["graph.mutate"], granted: false };
    const counterGrant = {
      pluginId: "counter_node",
      name: "Counter Node",
      scopes: ["graph.mutate", "graph.read"],
      granted: true,
    };

    function pushGrants(pushPlugins: (payload: Record<string, unknown>) => void, grants: unknown[]) {
      act(() =>
        pushPlugins({ schemaVersion: 1, minCompatibleSchemaVersion: 1, revision: 1, categories: [], grants }),
      );
    }

    it("navigating to Plugins fires setActiveSection with its own key", async () => {
      const { user, push, intents } = setup();
      await goToPlugins(user, push);

      expect(intents).toContainEqual(["app-settings", "setActiveSection", ["plugins"]]);
    });

    it("renders sensibly before any app-plugins snapshot has arrived", async () => {
      const { user, push } = setup();
      await goToPlugins(user, push);

      expect(screen.getByText("No discovered plugins need a grant right now.")).toBeInTheDocument();
      expect(screen.queryAllByRole("switch")).toHaveLength(0);
    });

    it("an empty grants array renders sensibly - no crash, no phantom rows", async () => {
      const { user, push, pushPlugins } = setup();
      await goToPlugins(user, push);
      pushGrants(pushPlugins, []);

      expect(screen.getByText("No discovered plugins need a grant right now.")).toBeInTheDocument();
      expect(screen.queryAllByRole("switch")).toHaveLength(0);
    });

    it("renders one row per grants entry with its name, declared scopes, and current granted state", async () => {
      const { user, push, pushPlugins } = setup();
      await goToPlugins(user, push);
      pushGrants(pushPlugins, [helloGrant, counterGrant]);

      expect(screen.getByText("Hello Node")).toBeInTheDocument();
      expect(screen.getByText("graph.mutate")).toBeInTheDocument();
      expect(screen.getByText("Counter Node")).toBeInTheDocument();
      expect(screen.getByText("graph.mutate, graph.read")).toBeInTheDocument();

      expect(screen.getByRole("switch", { name: "Granted: Hello Node" })).not.toBeChecked();
      expect(screen.getByRole("switch", { name: "Granted: Counter Node" })).toBeChecked();
    });

    it("a plugin with no declared scopes shows a 'No declared scopes' placeholder, not an empty string", async () => {
      const { user, push, pushPlugins } = setup();
      await goToPlugins(user, push);
      pushGrants(pushPlugins, [{ pluginId: "bare_plugin", name: "Bare Plugin", scopes: [], granted: false }]);

      expect(screen.getByText("No declared scopes")).toBeInTheDocument();
    });

    it("checking an ungranted plugin's checkbox fires setPluginGrant with its pluginId and true", async () => {
      const { user, push, pushPlugins, intents } = setup();
      await goToPlugins(user, push);
      pushGrants(pushPlugins, [helloGrant]);

      await user.click(screen.getByRole("switch", { name: "Granted: Hello Node" }));

      expect(intents).toContainEqual(["app-plugins", "setPluginGrant", ["hello_node", true]]);
    });

    it("unchecking an already-granted plugin's checkbox fires setPluginGrant with its pluginId and false", async () => {
      const { user, push, pushPlugins, intents } = setup();
      await goToPlugins(user, push);
      pushGrants(pushPlugins, [counterGrant]);

      await user.click(screen.getByRole("switch", { name: "Granted: Counter Node" }));

      expect(intents).toContainEqual(["app-plugins", "setPluginGrant", ["counter_node", false]]);
    });
  });
});


describe("Fal.ai settings page", () => {
  async function goToFal() {
    const fixture = setup();
    await fixture.user.click(screen.getByText("open settings"));
    await fixture.user.click(screen.getByRole("button", { name: "Fal.ai" }));
    act(() => fixture.push({ ...snapshot, activeSection: "fal.ai" }));
    return fixture;
  }

  it("uses a keyboard-operable kit file picker with an accessible hidden input and filename", async () => {
    const { user } = await goToFal();
    const picker = screen.getByLabelText("Attach local file as data URI (up to 8 MiB)");
    expect(picker).toHaveClass("fal-local-file-input");
    expect(screen.getByText("No file selected")).toBeInTheDocument();
    const click = vi.spyOn(picker, "click").mockImplementation(() => {});
    await user.click(screen.getByRole("button", { name: "Choose file…" }));
    expect(click).toHaveBeenCalledOnce();
    click.mockRestore();
    await user.upload(picker, new File(["image"], "chart.png", { type: "image/png" }));
    expect(screen.getByText("chart.png")).toBeInTheDocument();
  });

  it("searches current model metadata, selects an endpoint and inspects pricing without submitting it", async () => {
    const { user, intents, push } = await goToFal();
    await user.type(screen.getByPlaceholderText("e.g. text to video, music, image editing"), "text to video");
    await user.click(screen.getByRole("button", { name: "Search catalog" }));
    expect(intents).toContainEqual(["app-settings", "searchFalModels", ["text to video", "", 20, ""]]);

    act(() => push({
      ...snapshot,
      activeSection: "fal.ai",
      falDiscoveryJson: JSON.stringify({
        kind: "models",
        data: {
          models: [{ endpoint_id: "minimax/h3-max/text-to-video",
            metadata: { display_name: "H3 Max", category: "text-to-video" } }],
          next_cursor: "Mg==",
          has_more: true,
        },
      }),
    }));
    expect(screen.getByText("H3 Max")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Use this model" }));
    expect(screen.getByPlaceholderText("fal-ai/flux/schnell")).toHaveValue("minimax/h3-max/text-to-video");
    await user.click(screen.getByRole("button", { name: "Inspect selected model / schema" }));
    await user.click(screen.getByRole("button", { name: "Check current pricing" }));
    await user.click(screen.getByRole("button", { name: "Estimate cost" }));
    expect(intents).toContainEqual(["app-settings", "inspectFalModel", ["minimax/h3-max/text-to-video"]]);
    expect(intents).toContainEqual(["app-settings", "getFalModelPricing", ["minimax/h3-max/text-to-video"]]);
    expect(intents).toContainEqual([
      "app-settings", "estimateFalModelCost", ["minimax/h3-max/text-to-video", 1, "historical_api_price"],
    ]);
    expect(intents.some((intent) => intent[1] === "runFalSync" || intent[1] === "submitFalJob")).toBe(false);
  });

  it("never displays a secret but permits explicit key replacement and clear", async () => {
    const { user, intents, push } = await goToFal();
    expect(screen.getByText(/No API key configured/)).toBeInTheDocument();
    await user.type(screen.getByPlaceholderText("Paste key (never returned to the browser)"), "private-key");
    await user.click(screen.getByRole("button", { name: "Save API key" }));
    expect(intents).toContainEqual(["app-settings", "setFalApiKey", ["private-key"]]);
    act(() => push({ ...snapshot, activeSection: "fal.ai", falApiKeySource: "stored" }));
    expect(screen.getByText(/An API key is saved/)).toBeInTheDocument();
    expect(screen.queryByText("private-key")).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: "Clear stored key" }));
    expect(intents).toContainEqual(["app-settings", "clearFalApiKey", []]);
  });

  it("submits arbitrary model JSON through its dedicated billed queue intent", async () => {
    const { user, intents } = await goToFal();
    await user.click(screen.getByRole("button", { name: "Submit to queue" }));
    expect(await screen.findByRole("dialog", { name: "Submit billable queue request?" })).toBeVisible();
    expect(intents.some(([, intent]) => intent === "submitFalJob")).toBe(false);
    await user.click(screen.getByRole("button", { name: "Submit request" }));
    expect(intents).toContainEqual([
      "app-settings", "submitFalJob", [
        "fal-ai/flux/schnell",
        '{"prompt": "A cinematic mountain landscape at sunrise"}',
        '{"priority": "normal", "store_io": false}',
      ],
    ]);
  });

  it("rejects malformed model input before any billable request", async () => {
    const { user, intents } = await goToFal();
    const argsEditor = screen.getByRole("textbox", { name: "Fal model arguments JSON" });
    await user.clear(argsEditor);
    await user.type(argsEditor, "not valid json");
    await user.click(screen.getByRole("button", { name: "Submit to queue" }));
    expect(screen.getByText(/must both be valid JSON objects/)).toBeInTheDocument();
    expect(intents.some((entry) => entry[1] === "submitFalJob")).toBe(false);
  });

  it("can inspect output assets and refresh a saved job", async () => {
    const { user, intents, push } = await goToFal();
    act(() => push({
      ...snapshot,
      activeSection: "fal.ai",
      falJobsJson: JSON.stringify([{
        modelId: "fal-ai/flux/schnell", requestId: "764cabcf-b745-4b3e-ae38-1200304cf45b",
        status: "COMPLETED", resultJson: '{"images":[]}',
        mediaUrls: ["https://v3.fal.media/files/output.png"],
      }]),
    }));
    await user.click(screen.getByText(/fal-ai\/flux\/schnell/));
    expect(screen.getByText(/Open generated asset/)).toHaveAttribute("href", "https://v3.fal.media/files/output.png");
    await user.click(screen.getByRole("button", { name: "Refresh / fetch result" }));
    expect(intents).toContainEqual([
      "app-settings", "refreshFalJob",
      ["fal-ai/flux/schnell", "764cabcf-b745-4b3e-ae38-1200304cf45b", true],
    ]);
  });
});

describe("parseEnvLines (MCP server env field)", () => {
  it("parses KEY=value lines into a record", () => {
    expect(parseEnvLines("GITHUB_TOKEN=ghp_abc\nBRAVE_API_KEY=brv")).toEqual({
      GITHUB_TOKEN: "ghp_abc",
      BRAVE_API_KEY: "brv",
    });
  });

  it("splits on the FIRST '=' only, so a value can itself contain '=' (base64 tokens do)", () => {
    expect(parseEnvLines("TOKEN=abc==")).toEqual({ TOKEN: "abc==" });
  });

  it("skips blank lines, lines without '=', and lines with an empty key", () => {
    expect(parseEnvLines("\n\nnot-a-pair\n=orphan-value\n  \nOK=1\r\n")).toEqual({ OK: "1" });
  });

  it("trims whitespace around keys and values and tolerates CRLF", () => {
    expect(parseEnvLines("  A = 1 \r\n B=2\r\n")).toEqual({ A: "1", B: "2" });
  });
});

function ollamaInventoryRow(name: string, capabilities: string[] = []) {
  return {
    name, sizeBytes: null, family: "llama", parameterSize: "7B",
    quantization: "Q4_K_M", capabilities, trainedContextLength: 32768,
    loaded: false, memoryBytes: null, vramBytes: null, source: "server",
  };
}

describe("Settings > Knowledge embedding source", () => {
  async function openKnowledge(
    overrides: Record<string, unknown> = {},
  ) {
    const fixture = setup();
    await fixture.user.click(screen.getByText("open settings"));
    await fixture.user.click(screen.getByRole("button", { name: "Knowledge" }));
    act(() => fixture.push({ ...snapshot, ...overrides, activeSection: "knowledge" }));
    return fixture;
  }

  it("defaults to keyword-only Off and sends no Ollama scan request", async () => {
    const { user, intents } = await openKnowledge();
    expect(screen.getByRole("button", { name: "Embedding source" })).toHaveTextContent("Off (keyword search)");
    expect(screen.getByText(/No document embeddings are generated/)).toBeInTheDocument();
    expect(intents).not.toContainEqual(["app-settings", "scanOllamaSystem", []]);
    await user.click(screen.getByRole("button", { name: "Save choice" }));
    expect(intents).toContainEqual(["app-settings", "setKnowledgeEmbedding", ["off", "", "", false]]);
  });

  it("sorts installed embedding models first and recommends installed nomic-embed-text", async () => {
    const { user, push, intents, requests } = await openKnowledge({
      ollamaInventory: [
        ollamaInventoryRow("llama3:latest", ["chat"]),
        ollamaInventoryRow("mxbai-embed-large:latest", ["embeddings"]),
        ollamaInventoryRow("nomic-embed-text:latest", ["embeddings"]),
      ],
    });
    await user.click(screen.getByRole("button", { name: "Embedding source" }));
    await user.click(await screen.findByRole("option", { name: /^Ollama \(local\)/ }));
    expect(intents).toContainEqual(["app-settings", "scanOllamaSystem", []]);
    await user.click(screen.getByRole("button", { name: "Installed Ollama embedding model" }));
    const models = await screen.findByRole("listbox", { name: "Installed Ollama embedding model" });
    const options = within(models).getAllByRole("option");
    expect(options.map((option) => option.textContent?.split("Recommended")[0]?.split("Embeddings")[0]?.split("Does not")[0]?.trim())).toEqual([
      "nomic-embed-text:latest", "mxbai-embed-large:latest", "llama3:latest",
    ]);
    expect(options[2]).toBeDisabled();
    await user.click(screen.getByRole("button", { name: "Test" }));
    expect(intents).toContainEqual([
      "app-settings", "testKnowledgeEmbedding", ["ollama", "nomic-embed-text:latest", "", false],
    ]);
    expect(requests).toContainEqual([
      "app-settings", "testKnowledgeEmbedding", ["ollama", "nomic-embed-text:latest", "", false], 300_000,
    ]);
    act(() => push({
      ...snapshot, activeSection: "knowledge",
      ollamaInventory: [
        ollamaInventoryRow("llama3:latest", ["chat"]),
        ollamaInventoryRow("mxbai-embed-large:latest", ["embeddings"]),
        ollamaInventoryRow("nomic-embed-text:latest", ["embeddings"]),
      ],
      knowledgeTestStatus: "done", knowledgeNotice: "Embedding test succeeded (768 dimensions).",
    }));
    expect(screen.getByRole("status")).toHaveTextContent("Embedding test succeeded");
  });

  it("keeps testing during a cold load and never shows a stale timeout after a late success", async () => {
    const models = {
      ollamaInventory: [ollamaInventoryRow("nomic-embed-text:latest", ["embeddings"])],
    };
    const { user, push, transport, intents, requests } = await openKnowledge(models);
    await user.click(screen.getByRole("button", { name: "Embedding source" }));
    await user.click(await screen.findByRole("option", { name: /^Ollama \(local\)/ }));

    // Let the transport deadline expire while the backend's worker still runs.
    // Its later done publish, not the timed-out reply, is the test result.
    let rejectReply!: (reason?: unknown) => void;
    vi.spyOn(transport, "request").mockImplementation((topic, intent, args, timeoutMs) => {
      requests.push([topic, intent, args ?? [], timeoutMs]);
      return new Promise<unknown>((_resolve, reject) => { rejectReply = reject; });
    });
    await user.click(screen.getByRole("button", { name: "Test" }));
    expect(requests).toContainEqual([
      "app-settings", "testKnowledgeEmbedding", ["ollama", "nomic-embed-text:latest", "", false], 300_000,
    ]);

    act(() => push({
      ...snapshot, ...models, activeSection: "knowledge",
      knowledgeTestStatus: "running", knowledgeNotice: "",
    }));
    expect(screen.getByRole("button", { name: "Testing…" })).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent(/may take several minutes to load/i);

    await act(async () => {
      rejectReply(new WsTimeoutError("request timed out: app-settings/testKnowledgeEmbedding"));
      await Promise.resolve();
    });
    expect(screen.getByRole("button", { name: "Testing…" })).toBeDisabled();
    expect(screen.getByRole("status")).toHaveTextContent(/may take several minutes to load/i);

    act(() => push({
      ...snapshot, ...models, activeSection: "knowledge",
      knowledgeTestStatus: "done", knowledgeNotice: "Embedding test succeeded (768 dimensions).",
    }));
    expect(screen.getByRole("button", { name: "Test" })).toBeEnabled();
    expect(screen.getByRole("status")).toHaveTextContent("Embedding test succeeded (768 dimensions).");
    expect(screen.queryByText(/request timed out: app-settings\/testKnowledgeEmbedding/)).not.toBeInTheDocument();
    expect(intents).not.toContainEqual([
      "notification", "showError", ["request timed out: app-settings/testKnowledgeEmbedding"],
    ]);
  });

  it("requires explicit consent before a cloud Test or Save", async () => {
    const { user, intents } = await openKnowledge();
    await user.click(screen.getByRole("button", { name: "Embedding source" }));
    await user.click(await screen.findByRole("option", { name: /^Cloud \(OpenAI-compatible\)/ }));
    expect(screen.getByText(/full text chunks from indexed files and saved graphs/)).toBeInTheDocument();
    expect(screen.getByText(/including chat messages, code, prompts, and notes/)).toBeInTheDocument();
    expect(screen.getByText(/remote endpoints require HTTPS/i)).toBeInTheDocument();
    expect(screen.getByText(/changing its URL requires/i)).toBeInTheDocument();
    expect(screen.getByText(/cited passages may.*sent to that provider/i)).toBeInTheDocument();
    expect(screen.getByText(/turning this off stops future requests/i)).toBeInTheDocument();
    await user.type(screen.getByRole("textbox", { name: "Cloud embedding model ID" }), "text-embedding-3-small");
    expect(screen.getByRole("button", { name: "Test" })).toBeDisabled();
    expect(screen.getByRole("button", { name: "Save choice" })).toBeDisabled();
    const consent = screen.getByRole("switch", { name: /I consent to sending indexed content and search queries/i });
    await user.click(consent);
    await user.click(screen.getByRole("button", { name: "Test" }));
    await user.click(screen.getByRole("button", { name: "Save choice" }));
    expect(intents).toContainEqual([
      "app-settings", "testKnowledgeEmbedding", ["cloud", "text-embedding-3-small", "OpenAI-Compatible", true],
    ]);
    expect(intents).toContainEqual([
      "app-settings", "setKnowledgeEmbedding", ["cloud", "text-embedding-3-small", "OpenAI-Compatible", true],
    ]);
    await user.click(consent);
    expect(screen.getByRole("button", { name: "Save choice" })).toBeDisabled();
  });
});
