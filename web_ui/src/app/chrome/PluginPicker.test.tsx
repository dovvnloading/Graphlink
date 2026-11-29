import { act, fireEvent, render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { PluginPicker } from "./PluginPicker";
import { OverlayProvider, useOverlays } from "../overlays/overlays";
import { SceneStore } from "../canvas/sceneStore";
import type { WsTransport } from "../../lib/ws/transport";

const snapshot = {
  schemaVersion: 1,
  minCompatibleSchemaVersion: 1,
  revision: 1,
  categories: [
    {
      name: "Branch Foundations",
      description: "Core branch scaffolding.",
      plugins: [
        { name: "System Prompt", description: "Adds a system-prompt node." },
        { name: "Conversation Node", description: "Adds a linear chat node." },
      ],
    },
    {
      name: "Build & Execution",
      description: "Code generation and execution.",
      plugins: [{ name: "Virtual Environment Runner", description: "Python workspace." }],
    },
  ],
  // ADR-014 stage 14.4: now a required field on the "app-plugins" contract
  // (one row per distinct non-built-in plugin_id) - PluginPicker.tsx itself
  // doesn't read it, but a snapshot missing it fails TOPIC_VALIDATORS
  // validation and silently never updates state, matching every other
  // required field already listed here.
  grants: [],
};

function makeTransport() {
  const intents: unknown[][] = [];
  const request = vi.fn<WsTransport["request"]>();
  let listener: ((payload: Record<string, unknown>) => void) | null = null;
  const transport = {
    request,
    subscribe: (_topic: string, l: (payload: Record<string, unknown>) => void) => {
      listener = l;
      return () => {
        listener = null;
      };
    },
    intent: (topic: string, intent: string, args: unknown[]) => {
      intents.push([topic, intent, args]);
    },
    // ADR-003 stage 3.1: PluginPicker's own executePlugin call site now goes
    // through fireIntent, not the bare intent() above.
    fireIntent: (topic: string, intent: string, args: unknown[] = []) => {
      intents.push([topic, intent, args]);
    },
  } as unknown as WsTransport;
  return {
    transport,
    request,
    intents,
    push: (payload: Record<string, unknown>) => listener?.(payload),
  };
}

function OpenPluginsButton() {
  const overlays = useOverlays();
  return (
    <>
      <button type="button" onClick={() => overlays.toggle("plugins", "popover")}>
        open plugins
      </button>
      {overlays.isOpen("scientific-workbench/n-17/describe") && <p>Selected scientific operation</p>}
      {overlays.isOpen("settings") && <p>Settings opened</p>}
      {overlays.isOpen("graph-runner") && <p>Runner opened</p>}
    </>
  );
}

function setup(store: SceneStore = new SceneStore({ subscribe: vi.fn(), intent: vi.fn(), fireIntent: vi.fn() } as unknown as WsTransport)) {
  const user = userEvent.setup();
  const fake = makeTransport();
  render(
    <OverlayProvider>
      <OpenPluginsButton />
      <PluginPicker transport={fake.transport} store={store} />
    </OverlayProvider>,
  );
  act(() => fake.push(snapshot));
  return { user, store, ...fake };
}

describe("PluginPicker", () => {
  it("opens the requested operation only after one acknowledged pack launch at the selected parent and spawn", async () => {
    const { user, request, push, store } = setup();
    store.setSelectedNodeId("parent");
    store.setViewportCenterProvider(() => ({ x: 75, y: 20 }));
    act(() => push({ ...snapshot, categories: [{
      name: "Scientific Workbench", description: "", plugins: [{ name: "Statistics", description: "Measure a sample.",
        scienceOperations: [{ id: "describe", title: "Describe samples", description: "Estimate the spread of paired measurements.",
          inputKinds: ["vector", "vector", "number"] }] }],
    }] }));
    let finish!: (id: string) => void;
    request.mockImplementationOnce(() => new Promise(resolve => { finish = resolve; }));
    await user.click(screen.getByText("open plugins"));
    await user.type(screen.getByRole("searchbox"), "spread vectors");
    const row = screen.getByRole("button", { name: /Describe samples/ });
    expect(row).toHaveTextContent("Estimate the spread of paired measurements.");
    expect(row).toHaveTextContent("Requires 2 vectors · 1 number");
    expect(row).toHaveTextContent("Statistics · Scientific Workbench");
    await user.keyboard("{Enter}{Enter}");
    expect(request).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenCalledWith("app-plugins", "executePlugin", ["Statistics", "parent", 75, 20]);
    expect(screen.getByRole("status")).toHaveTextContent("Opening");
    await act(async () => finish("n-17"));
    expect(screen.getByText("Selected scientific operation")).toBeVisible();
  });

  it("offers settings for a disabled scientific pack without creating a node or granting it", async () => {
    const { user, push, request, store } = setup();
    const settings = vi.spyOn(store, "openModelTaskSettings").mockImplementation(() => {});
    act(() => push({ ...snapshot, grants: [{ pluginId: "science_statistics", name: "Statistics", scopes: [], granted: false }] }));
    await user.click(screen.getByText("open plugins"));
    await user.type(screen.getByRole("searchbox"), "statistics");
    await user.click(screen.getByRole("button", { name: /Statistics · Disabled/ }));
    expect(settings).toHaveBeenCalledWith("plugins");
    expect(screen.getByText("Settings opened")).toBeVisible();
    expect(request).not.toHaveBeenCalled();
  });

  it("opens Graph Runner only after the registered action returns its panel", async () => {
    const { user, request, push } = setup();
    act(() => push({ ...snapshot, categories: [{
      name: "Workflows", description: "Graph tools",
      plugins: [{ name: "Graph Runner", description: "Run connected outputs." }],
    }] }));
    request.mockResolvedValueOnce(null).mockResolvedValueOnce({ open_panel: "graph-runner" });
    await user.click(screen.getByRole("button", { name: "open plugins" }));
    const entry = screen.getByRole("button", { name: /Graph Runner/ });
    await user.click(entry);
    expect(await screen.findByRole("alert")).toHaveTextContent("Graph Runner could not open");
    await user.click(entry);
    expect(request).toHaveBeenLastCalledWith("app-plugins", "executePlugin", ["Graph Runner", null, 0, 0]);
    expect(await screen.findByText("Runner opened")).toBeVisible();
  });

  it("renders backend categories and plugins once the popover opens", async () => {
    const { user } = setup();
    expect(screen.queryByText("Categories")).toBeNull();

    await user.click(screen.getByText("open plugins"));
    // The active category's name appears twice by design: rail button + pane title.
    expect(screen.getByRole("button", { name: "Branch Foundations" })).toBeInTheDocument();
    expect(screen.getByText("System Prompt")).toBeInTheDocument();
    expect(screen.getByText("System Prompt").closest("button")?.querySelector(".plugin-picker-row-chevron .gl-icon"))
      .toHaveAttribute("aria-hidden", "true");

    await user.click(screen.getByRole("button", { name: /Build & Execution/ }));
    expect(screen.getByText("Virtual Environment Runner")).toBeInTheDocument();
  });

  it("selecting a plugin fires executePlugin with [name, null] when nothing is selected, and closes the popover", async () => {
    const { user, intents } = setup();
    await user.click(screen.getByText("open plugins"));

    await user.click(screen.getByText("System Prompt"));
    // Spawn point rides along on every call: it is where a plugin that does
    // not require a parent lands when nothing is selected. 0,0 here because
    // no canvas has registered a viewport-center provider in this test.
    expect(intents).toContainEqual(["app-plugins", "executePlugin", ["System Prompt", null, 0, 0]]);
    // Close-on-select: the popover dismisses so the resulting notification
    // banner is seen unobstructed (matching the legacy popup's behavior).
    expect(screen.queryByText("Categories")).toBeNull();
  });

  it("selecting a plugin fires executePlugin with the currently-selected node id", async () => {
    const store = new SceneStore({ subscribe: vi.fn(), intent: vi.fn(), fireIntent: vi.fn() } as unknown as WsTransport);
    store.setSelectedNodeId("node-42");
    const { user, intents } = setup(store);
    await user.click(screen.getByText("open plugins"));

    await user.click(screen.getByText("System Prompt"));
    expect(intents).toContainEqual(["app-plugins", "executePlugin", ["System Prompt", "node-42", 0, 0]]);
  });

  it("every plugin's click sends the selected node id, not just Web Research's", async () => {
    const store = new SceneStore({ subscribe: vi.fn(), intent: vi.fn(), fireIntent: vi.fn() } as unknown as WsTransport);
    store.setSelectedNodeId("node-7");
    const { user, intents } = setup(store);
    await user.click(screen.getByText("open plugins"));
    await user.click(screen.getByRole("button", { name: /Build & Execution/ }));

    await user.click(screen.getByText("Virtual Environment Runner"));
    expect(intents).toContainEqual(["app-plugins", "executePlugin", ["Virtual Environment Runner", "node-7", 0, 0]]);
  });

  it("sends the canvas viewport's center as the spawn point when a provider is registered", async () => {
    const store = new SceneStore({ subscribe: vi.fn(), intent: vi.fn(), fireIntent: vi.fn() } as unknown as WsTransport);
    // SceneCanvas registers this; it owns the React Flow transform, so
    // nothing outside the provider tree can convert screen to scene coords.
    store.setViewportCenterProvider(() => ({ x: 320, y: -75 }));
    const { user, intents } = setup(store);
    await user.click(screen.getByText("open plugins"));

    await user.click(screen.getByText("System Prompt"));
    expect(intents).toContainEqual([
      "app-plugins",
      "executePlugin",
      ["System Prompt", null, 320, -75],
    ]);
  });

  it("asks the provider at click time, so a pan since the last render is reflected", async () => {
    const store = new SceneStore({ subscribe: vi.fn(), intent: vi.fn(), fireIntent: vi.fn() } as unknown as WsTransport);
    let center = { x: 0, y: 0 };
    store.setViewportCenterProvider(() => center);
    const { user, intents } = setup(store);
    await user.click(screen.getByText("open plugins"));
    center = { x: 900, y: 900 };

    await user.click(screen.getByText("System Prompt"));
    expect(intents).toContainEqual(["app-plugins", "executePlugin", ["System Prompt", null, 900, 900]]);
  });

  it("searches all categories regardless of the previously selected category and preserves execution args", async () => {
    const { user, intents } = setup();
    await user.click(screen.getByText("open plugins"));
    await user.click(screen.getByRole("button", { name: "Build & Execution" }));

    await user.type(screen.getByRole("searchbox", { name: "Search plugins" }), "conversation");
    expect(screen.getByText("Conversation Node")).toBeInTheDocument();
    expect(screen.getByText("Branch Foundations")).toBeInTheDocument();
    expect(screen.queryByText("Virtual Environment Runner")).toBeNull();

    await user.click(screen.getByText("Conversation Node"));
    expect(intents).toContainEqual([
      "app-plugins", "executePlugin", ["Conversation Node", null, 0, 0],
    ]);
  });

  it("finds plugins by task description and restores the previous category on clearing", async () => {
    const { user } = setup();
    await user.click(screen.getByText("open plugins"));
    const input = screen.getByRole("searchbox", { name: "Search plugins" });

    await user.type(input, "python");
    expect(screen.getByText("Virtual Environment Runner")).toBeInTheDocument();
    expect(screen.queryByText("System Prompt")).toBeNull();
    await user.click(screen.getByRole("button", { name: "Clear" }));
    expect(input).toHaveFocus();
    expect(screen.getByText("System Prompt")).toBeInTheDocument();
    expect(screen.getByRole("button", { name: "Branch Foundations" })).toBeInTheDocument();
  });

  it("focuses search when opened; arrow navigation uses native buttons, Enter activates once", async () => {
    const { user, intents } = setup();
    await user.click(screen.getByText("open plugins"));
    const input = screen.getByRole("searchbox", { name: "Search plugins" });
    expect(input).toHaveFocus();
    expect(screen.queryByRole("listbox")).toBeNull();
    expect(screen.getByRole("list", { name: "Branch Foundations plugins" })).toBeInTheDocument();

    const first = screen.getByRole("button", { name: /System Prompt/ });
    const second = screen.getByRole("button", { name: /Conversation Node/ });
    await user.keyboard("{ArrowDown}");
    expect(first).toHaveFocus();
    await user.keyboard("{ArrowDown}");
    expect(second).toHaveFocus();
    await user.keyboard("{ArrowUp}");
    expect(first).toHaveFocus();
    await user.keyboard("{ArrowUp}");
    expect(input).toHaveFocus();
    await user.keyboard("{ArrowDown}{Enter}");
    expect(intents).toHaveLength(1);
    expect(intents[0]).toEqual(["app-plugins", "executePlugin", ["System Prompt", null, 0, 0]]);
    expect(screen.queryByRole("searchbox", { name: "Search plugins" })).toBeNull();
  });

  it("leaves composing search keys to the IME before a deliberate plugin launch", async () => {
    const { user, intents, request } = setup();
    await user.click(screen.getByText("open plugins"));
    const input = screen.getByRole("searchbox", { name: "Search plugins" });
    await user.type(input, "conversation");
    fireEvent.keyDown(input, { key: "ArrowDown", isComposing: true });
    fireEvent.keyDown(input, { key: "ArrowUp", isComposing: true });
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
    expect(input).toHaveFocus();
    expect(intents).toHaveLength(0);
    expect(request).not.toHaveBeenCalled();
    await user.keyboard("{Enter}");
    expect(intents).toEqual([["app-plugins", "executePlugin", ["Conversation Node", null, 0, 0]]]);
    expect(screen.queryByRole("searchbox")).toBeNull();
  });

  it.each(["Graph Runner", "Statistics"])("does not request %s during IME confirmation", async (name) => {
    const { user, push, request, intents } = setup();
    act(() => push({ ...snapshot, categories: [{
      name: "Tools", description: "", plugins: [{
        name, description: "Test tool",
        ...(name === "Statistics" ? { scienceOperations: [{
          id: "describe", title: "Describe samples", description: "Sample statistics", inputKinds: [],
        }] } : {}),
      }],
    }] }));
    request.mockResolvedValueOnce(name === "Graph Runner" ? { open_panel: "graph-runner" } : "n-17");
    await user.click(screen.getByText("open plugins"));
    const input = screen.getByRole("searchbox");
    await user.type(input, name);
    fireEvent.keyDown(input, { key: "Enter", isComposing: true });
    fireEvent.keyDown(input, { key: "Enter", keyCode: 229 });
    expect(request).not.toHaveBeenCalled();
    expect(intents).toHaveLength(0);
    expect(input).toHaveFocus();
    await user.keyboard("{Enter}");
    expect(request).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenCalledWith("app-plugins", "executePlugin", [name, null, 0, 0]);
    expect(screen.queryByRole("searchbox")).toBeNull();
  });

  it("Enter from a nonempty search activates its highest-ranked match", async () => {
    const { user, intents } = setup();
    await user.click(screen.getByText("open plugins"));
    await user.type(screen.getByRole("searchbox", { name: "Search plugins" }), "node{Enter}");
    expect(intents).toHaveLength(1);
    expect(intents[0]).toEqual(["app-plugins", "executePlugin", ["Conversation Node", null, 0, 0]]);
  });

  it("shows no-match feedback and does not execute a plugin from an empty result set", async () => {
    const { user, intents } = setup();
    await user.click(screen.getByText("open plugins"));
    await user.type(screen.getByRole("searchbox", { name: "Search plugins" }), "doesnotexist{Enter}");
    expect(screen.getByText("No plugins match this search.")).toBeInTheDocument();
    expect(intents).toHaveLength(0);
  });

  it("resets the query after reopening and restores focus to the opener when closed", async () => {
    const { user } = setup();
    const opener = screen.getByRole("button", { name: "open plugins" });
    await user.click(opener);
    await user.type(screen.getByRole("searchbox", { name: "Search plugins" }), "python");
    await user.keyboard("{Escape}");
    expect(screen.queryByRole("searchbox", { name: "Search plugins" })).toBeNull();
    expect(opener).toHaveFocus();

    await user.click(opener);
    expect(screen.getByRole("searchbox", { name: "Search plugins" })).toHaveValue("");
    expect(screen.getByText("System Prompt")).toBeInTheDocument();
  });

});
