import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { describe, expect, it, vi } from "vitest";
import { OverlayProvider, useOverlays } from "../overlays/overlays";
import { EmptyGraph } from "./EmptyGraph";
import type { SceneStore } from "./sceneStore";

function OpenProbe() {
  const overlays = useOverlays();
  return <><span data-testid="switcher-open">{String(overlays.isOpen("quick-switcher"))}</span>
    <span data-testid="investigation-open">{String(overlays.isOpen("investigation"))}</span></>;
}

function renderEmpty(question?: string) {
  const store = {
    getSpawnPoint: () => ({ x: 0, y: 0 }), addNote: vi.fn(), addTable: vi.fn(),
    loadSampleWorkspace: vi.fn(), openModelTaskSettings: vi.fn(),
  } as unknown as SceneStore;
  render(<OverlayProvider><EmptyGraph store={store} question={question} /><OpenProbe /></OverlayProvider>);
  return store;
}

describe("EmptyGraph", () => {
  it("starts with a question and opens the investigation without a model", async () => {
    const user = userEvent.setup();
    renderEmpty();
    expect(screen.getByRole("heading", { name: "What do you want to figure out?" })).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Start an investigation" }));
    expect(screen.getByTestId("investigation-open")).toHaveTextContent("true");
  });

  it("lists real keyboard shortcuts discovered from the shortcut resolver", () => {
    renderEmpty();
    const hints = screen.getByRole("list", { name: "Keyboard shortcuts" });
    expect(hints).toHaveTextContent("Command palette");
    expect(hints).toHaveTextContent("Recent chats");
    expect(hints).toHaveTextContent("Chat library");
    expect(screen.getByRole("group", { name: "Ctrl+K" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Ctrl+P" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Ctrl+L" })).toBeInTheDocument();
  });

  it("resumes a question-only investigation instead of offering a new one", async () => {
    const user = userEvent.setup();
    renderEmpty("Which database fits?");
    expect(screen.getByText("Which database fits?")).toBeVisible();
    await user.click(screen.getByRole("button", { name: "Continue investigation" }));
    expect(screen.getByTestId("investigation-open")).toHaveTextContent("true");
  });

  it("opens the quick switcher's recent chats from the empty canvas", async () => {
    const user = userEvent.setup();
    renderEmpty();
    expect(screen.getByTestId("switcher-open")).toHaveTextContent("false");
    await user.click(screen.getByRole("button", { name: "Open a recent chat…" }));
    expect(screen.getByTestId("switcher-open")).toHaveTextContent("true");
  });

  it("still offers the sample workspace", async () => {
    const user = userEvent.setup();
    const store = renderEmpty();
    await user.click(screen.getByRole("button", { name: "Open sample workspace" }));
    expect(store.loadSampleWorkspace).toHaveBeenCalledOnce();
  });
});
