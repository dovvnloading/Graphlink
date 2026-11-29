import { ReactFlowProvider, type NodeProps } from "@xyflow/react";
import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, describe, expect, it, vi } from "vitest";

import { FalMediaNodeView, type FalMediaFlowNode } from "./FalMediaNodeView";
import { OverlayProvider } from "../overlays/overlays";
import { ConfirmDialog } from "../ui/ConfirmDialog";

const catalog = {
  status: "ready", mode: "image", operation: "text-to-image", query: "",
  favorites: ["fal-ai/model-economy"],
  models: [
    { id: "fal-ai/model-premium", name: "Premium Model", category: "text-to-image",
      price: .3, unit: "image", currency: "USD", description: "Most detailed", thumbnailUrl: "", tags: [] },
    { id: "fal-ai/model-economy", name: "Economy Model", category: "text-to-image",
      price: .01, unit: "image", currency: "USD", description: "Fast results", thumbnailUrl: "", tags: [] },
    { id: "fal-ai/model-mp", name: "Megapixel Model", category: "text-to-image",
      price: .005, unit: "megapixel", currency: "USD", description: "", thumbnailUrl: "", tags: [] },
    { id: "fal-ai/model-unpriced", name: "Undisclosed Model", category: "text-to-image",
      price: null, unit: "", currency: "", description: "", thumbnailUrl: "", tags: [] },
  ], hasMore: false, nextCursor: "", pricingWarning: "", error: "",
};
const media = {
  mode: "image", operation: "text-to-image",
  modelId: "", modelName: "", prompt: "", argumentsJson: "{}",
  status: "idle", requestId: "", queuePosition: 0,
  error: "", history: [], quote: null,
};
const callbacks = () => ({
  onSaveDraft: vi.fn(), onSearch: vi.fn(), onInspect: vi.fn(), onFavorite: vi.fn(),
  onPrepare: vi.fn(), onGenerate: vi.fn(), onRefresh: vi.fn(),
  onCancel: vi.fn(), onAcknowledge: vi.fn(), onDelete: vi.fn(),
});
function setup({
  mediaOverride = {}, catalogOverride = {}, schemaOverride = {},
}: {
  mediaOverride?: Record<string, unknown>;
  catalogOverride?: Record<string, unknown>;
  schemaOverride?: Record<string, unknown>;
} = {}) {
  const funcs = callbacks();
  const props = {
    id: "n7", selected: false,
    data: {
      mediaJson: JSON.stringify({ ...media, ...mediaOverride }),
      catalogJson: JSON.stringify({ ...catalog, ...catalogOverride }),
      schemaJson: JSON.stringify({status: "idle", modelId: "", fields: [], warning: "", ...schemaOverride}),
      ...funcs,
    },
  } as unknown as NodeProps<FalMediaFlowNode>;
  const user = userEvent.setup();
  const rendered = render(
    <OverlayProvider>
      <ConfirmDialog />
      <ReactFlowProvider><FalMediaNodeView {...props}/></ReactFlowProvider>
    </OverlayProvider>,
  );
  return { ...rendered, props, funcs, user };
}

afterEach(() => { vi.restoreAllMocks(); });

describe("Fal Media Studio node", () => {
  it("renders the studio with image, video and audio tabs", () => {
    setup();
    expect(screen.getByRole("heading", { name: "Fal Media Studio" })).toBeInTheDocument();
    expect(screen.getByRole("group", { name: "Media generation type" })).toBeInTheDocument();
    expect(within(screen.getByRole("group", { name: "Media generation type" })).getByRole("button", { name: /Image/ })).toHaveAttribute("aria-pressed", "true");
    expect(within(screen.getByRole("group", { name: "Media generation type" })).getByRole("button", { name: /Video/ })).toBeEnabled();
    expect(within(screen.getByRole("group", { name: "Media generation type" })).getByRole("button", { name: /Audio/ })).toBeEnabled();
    expect(screen.getByRole("region", { name: "Available Fal models" })).toBeInTheDocument();
  });

  it("orders economy image pricing before premium, with separate megapixel billing", () => {
    setup();
    const list = screen.getByRole("region", { name: "Available Fal models" });
    const rows = within(list).getAllByRole("button", { name: /^Select / });
    expect(rows.map((x) => x.getAttribute("aria-label"))).toEqual([
      "Select Economy Model", "Select Premium Model",
      "Select Megapixel Model", "Select Undisclosed Model",
    ]);
    expect(within(list).getByText("Billed in USD / image")).toBeInTheDocument();
    expect(within(list).getByText("Billed in USD / megapixel")).toBeInTheDocument();
    expect(within(list).getAllByText("Price unavailable").length).toBeGreaterThanOrEqual(1);
  });

  it("favorites are controlled, reversible and do not trigger a paid request", async () => {
    const { user, funcs } = setup();
    await user.click(screen.getByRole("button", { name: "Favorite Premium Model" }));
    expect(funcs.onFavorite).toHaveBeenCalledWith("fal-ai/model-premium", true);
    await user.click(screen.getByRole("button", { name: "Remove Economy Model from favorites" }));
    expect(funcs.onFavorite).toHaveBeenCalledWith("fal-ai/model-economy", false);
    await user.click(screen.getByRole("button", { name: /Favorites/ }));
    expect(screen.getByRole("button", { name: "Select Economy Model" })).toBeInTheDocument();
    expect(screen.queryByRole("button", { name: "Select Premium Model" })).not.toBeInTheDocument();
    expect(funcs.onPrepare).not.toHaveBeenCalled();
    expect(funcs.onGenerate).not.toHaveBeenCalled();
  });

  it("switches modality without submitting or accidentally selecting a model", async () => {
    const { user, funcs } = setup();
    await user.click(screen.getByRole("button", { name: /Video/ }));
    expect(screen.getByRole("button", { name: "Animate image" })).toBeInTheDocument();
    await waitFor(() => expect(funcs.onSearch).toHaveBeenCalledWith("video", "text-to-video", ""));
    expect(funcs.onGenerate).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: /Audio/ }));
    expect(screen.getByRole("button", { name: "Music & sound" })).toBeInTheDocument();
    await waitFor(() => expect(funcs.onSearch).toHaveBeenCalledWith("audio", "text-to-audio", ""));
  });

  it("searches all categories and uses exact model inputs for a transcription", async () => {
    const { user, funcs } = setup({
      mediaOverride: {mode: "all", operation: "all", modelId: "fal-ai/whisper", modelName: "Whisper"},
      schemaOverride: {status: "ready", modelId: "fal-ai/whisper",
        fields: [{name: "audio_url", type: "string", format: "uri", required: true}]},
    });
    await waitFor(() => expect(funcs.onSearch).toHaveBeenCalledWith("all", "all", ""));
    expect(screen.queryByLabelText("Media generation prompt")).not.toBeInTheDocument();
    fireEvent.change(screen.getByRole("textbox", {name: /audio url/i}), {
      target: {value: "https://v3.fal.media/sample.wav"},
    });
    await user.click(screen.getByRole("button", {name: /Review cost & generate/}));
    const [draft] = funcs.onPrepare.mock.calls[0];
    expect(draft.prompt).toBe("");
    expect(JSON.parse(draft.argumentsJson)).toEqual({audio_url: "https://v3.fal.media/sample.wav"});
    expect(funcs.onGenerate).not.toHaveBeenCalled();
  });

  it("shows text and JSON responses and links to 3D files without loading them", () => {
    const {container} = setup({mediaOverride: {history: [{
      mode: "all", modelId: "example/model", outputs: [],
      resultPreview: '{"text":"Hello from a transcript"}',
    }, {
      mode: "all", modelId: "example/mesh",
      outputs: [{kind:"3d", url:"https://v3.fal.media/model.glb"}],
    }]}});
    expect(screen.getByText(/Hello from a transcript/)).toBeVisible();
    expect(screen.getByRole("link", {name: /Open generated 3d/i})).toHaveAttribute(
      "href", "https://v3.fal.media/model.glb");
    expect(container.querySelector(".fal-studio-asset img, .fal-studio-asset video, .fal-studio-asset audio")).toBeNull();
  });

  it("selecting a model persists its ID and triggers model schema retrieval", async () => {
    const { user, funcs } = setup();
    await user.click(screen.getByRole("button", { name: "Select Economy Model" }));
    expect(funcs.onSaveDraft).toHaveBeenCalledWith(expect.objectContaining({
      modelId: "fal-ai/model-economy", modelName: "Economy Model", mode: "image",
    }));
    expect(funcs.onInspect).toHaveBeenCalledWith("fal-ai/model-economy");
    expect(screen.getByText("Selected model")).toBeInTheDocument();
    expect(funcs.onGenerate).not.toHaveBeenCalled();
  });

  it("cost review is a required separate step and generates only after a server-issued token", async () => {
    const { user, funcs } = setup({
      mediaOverride: {
        modelId: "fal-ai/model-economy", modelName: "Economy Model",
        prompt: "A vivid orange moon",
        quote: {status:"ready", id: "server-approved-nonce", modelId: "fal-ai/model-economy",
          expiresAt: Math.floor(Date.now() / 1000) + 200,
          price: .01, unit: "image", currency: "USD", estimate: .02},
      },
    });
    expect(screen.getByText("Historical one-call estimate")).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Confirm & generate/ }));
    const billingDialog = await screen.findByRole("dialog", { name: "Generate media?" });
    expect(within(billingDialog).getByText(/This request is billable on Fal.ai/)).toBeVisible();
    expect(within(billingDialog).getByText("Estimated cost: $0.02")).toBeVisible();
    expect(funcs.onGenerate).not.toHaveBeenCalled();
    await user.click(within(billingDialog).getByRole("button", { name: "Generate media" }));
    await waitFor(() => expect(funcs.onGenerate).toHaveBeenCalledOnce());
    expect(funcs.onGenerate).toHaveBeenCalledWith("server-approved-nonce");
    expect(funcs.onPrepare).not.toHaveBeenCalled();
  });

  it("never submits a quote that has expired", async () => {
    const { user, funcs } = setup({
      mediaOverride: {
        modelId: "fal-ai/model-economy", modelName: "Economy Model", prompt: "Meadow",
        quote: { status: "ready", id: "expired", modelId: "fal-ai/model-economy",
          expiresAt: 5, price: .01, unit: "image" },
      },
    });
    expect(screen.getByText(/Pricing review expired/)).toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /Review cost & generate/ }));
    expect(funcs.onPrepare).toHaveBeenCalledOnce();
    expect(funcs.onGenerate).not.toHaveBeenCalled();
  });

  it("invalid advanced JSON blocks cost review", async () => {
    const { user, funcs } = setup({
      mediaOverride: {modelId: "fal-ai/model-economy", modelName: "Economy Model", prompt: "Sunrise"},
    });
    const advanced = screen.getByText("Advanced model JSON");
    fireEvent.click(advanced);
    const input = screen.getByRole("textbox", { name: "Advanced Fal model JSON" });
    await user.clear(input);
    await user.type(input, "broken json");
    await user.click(screen.getByRole("button", { name: /Review cost & generate/ }));
    expect(screen.getAllByRole("alert").some((item) => item.textContent?.includes("Fix the advanced JSON"))).toBe(true);
    expect(funcs.onPrepare).not.toHaveBeenCalled();
  });

  it("queues status refreshes but never automatically resubmits a paid generation", async () => {
    const { funcs } = setup({
      mediaOverride: { status: "queued", modelId: "fal-ai/model-economy", modelName: "Economy Model",
        requestId: "764cabcf-b745-4b3e-ae38-1200304cf45b" },
    });
    await waitFor(() => expect(funcs.onRefresh).toHaveBeenCalledOnce());
    expect(screen.getAllByText(/In the Fal queue/).length).toBeGreaterThanOrEqual(1);
    expect(funcs.onGenerate).not.toHaveBeenCalled();
  });

  it("checks a stranded submitting state without automatically rebilling", async () => {
    const { funcs } = setup({ mediaOverride: {
      status: "submitting", modelId: "fal-ai/model-economy", requestId: "",
    } });
    await waitFor(() => expect(funcs.onRefresh).toHaveBeenCalledOnce());
    expect(screen.getAllByText(/Submitting to Fal/).length).toBeGreaterThan(0);
    expect(funcs.onGenerate).not.toHaveBeenCalled();
  });

  it("protects against ambiguous paid resubmission until dashboard acknowledgement", async () => {
    const { user, funcs } = setup({ mediaOverride: {
      status: "unconfirmed",
      error: "The job may have been accepted by Fal without a returned ID.",
      modelId: "fal-ai/model-economy",
    } });
    expect(screen.getByText("Submission outcome unknown")).toBeInTheDocument();
    expect(screen.getByRole("link", { name: /Open Fal dashboard/ })).toHaveAttribute("href", "https://fal.ai/dashboard");
    expect(screen.queryByRole("button", { name: /Review cost & generate/ })).not.toBeInTheDocument();
    await user.click(screen.getByRole("button", { name: /I've checked/ }));
    let dialog = await screen.findByRole("dialog", { name: "Unlock studio?" });
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(funcs.onAcknowledge).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: /I've checked/ }));
    dialog = await screen.findByRole("dialog", { name: "Unlock studio?" });
    await user.click(within(dialog).getByRole("button", { name: "Unlock studio" }));
    await waitFor(() => expect(funcs.onAcknowledge).toHaveBeenCalledOnce());
    expect(funcs.onGenerate).not.toHaveBeenCalled();
  });

  it("renders image, video and audio with a same-origin image proxy and media playback", () => {
    const outputs = [
      {url: "https://v3.fal.media/files/image.png", kind: "image"},
      {url: "https://v3.fal.media/files/clip.mp4", kind: "video"},
      {url: "https://v3.fal.media/files/audio.mp3", kind: "audio"},
    ];
    const { container } = setup({
      mediaOverride: { status: "completed", prompt: "Superseded draft", history: [{
        modelId: "fal-ai/mixed", modelName: "Mixed Media", mode: "video",
        prompt: "Singing planet", requestId: "job-1", createdAt: "2026-11-13T00:00:00Z", outputs,
      }] },
    });
    const image = container.querySelector(".fal-studio-asset img");
    expect(image).toHaveAttribute("src", "/api/fal-media/preview/n7/job/0?request_id=job-1&created_at=2026-11-13T00%3A00%3A00Z");
    expect(container.querySelector("video")).toHaveAttribute("src", outputs[1].url);
    expect(container.querySelector("audio")).toHaveAttribute("src", outputs[2].url);
    expect(screen.getAllByRole("link", { name: /Open generated/ })).toHaveLength(3);
    const gallery = within(screen.getByRole("region", { name: "Generated media library" }));
    expect(gallery.getByText("Singing planet")).toBeInTheDocument();
    expect(gallery.queryByText("Superseded draft")).not.toBeInTheDocument();
    expect(image).toHaveAttribute("alt", "Singing planet");
    expect(container.querySelector("video")).toHaveAttribute("aria-label", "Singing planet");
    expect(container.querySelector("audio")).toHaveAttribute("aria-label", "Singing planet");
  });

  it("keeps prior image URLs stable when newer completions shift the gallery", async () => {
    const job = (name: string, requestId: string, createdAt: string) => ({
      modelId: "fal-ai/example", modelName: "Example", mode: "image", prompt: name,
      requestId, createdAt, outputs: [{url: "https://v3.fal.media/" + name + ".png", kind: "image"}],
    });
    const a = job("red", "same-request", "2026-11-13T00:00:00Z");
    const b = job("blue", "same-request", "2026-11-13T00:01:00Z");
    const c = job("green", "", "2026-11-13T00:02:00Z");
    const { props, rerender, user } = setup({mediaOverride: {history: [a]}});
    const redSrc = screen.getByRole("img", {name: "red"}).getAttribute("src");
    const update = (history: typeof a[]) => rerender(
      <OverlayProvider>
        <ConfirmDialog />
        <ReactFlowProvider><FalMediaNodeView {...props} data={{
          ...props.data, mediaJson: JSON.stringify({...media, history}),
        }} /></ReactFlowProvider>
      </OverlayProvider>,
    );
    update([b, a]);
    const blue = screen.getByRole("img", {name: "blue"});
    expect(blue.getAttribute("src")).not.toBe(redSrc);
    expect(screen.getByRole("img", {name: "red"})).toHaveAttribute("src", redSrc);
    const blueSrc = blue.getAttribute("src");
    update([c, b, a]);
    await user.click(screen.getByRole("button", {name: /Previous outputs/}));
    expect(screen.getByRole("img", {name: "green"}).getAttribute("src")).not.toBe(blueSrc);
    expect(screen.getByRole("img", {name: "blue"})).toHaveAttribute("src", blueSrc);
    expect(screen.getByRole("img", {name: "red"})).toHaveAttribute("src", redSrc);
  });

  it("offers the source link instead of a positional image for an unidentified legacy job", () => {
    setup({mediaOverride: {history: [{
      mode: "image", modelId: "example/model",
      outputs: [{kind: "image", url: "https://v3.fal.media/legacy.png"}],
    }]}});
    expect(screen.queryByRole("img", {name: "Generated image"})).not.toBeInTheDocument();
    expect(screen.getByRole("link", {name: /Open generated image/i})).toHaveAttribute(
      "href", "https://v3.fal.media/legacy.png");
  });

  it("omits an unavailable caption and uses generic accessible media labels", () => {
    const { container } = setup({
      mediaOverride: { status: "completed", prompt: "Unused draft", history: [{
        modelId: "fal-ai/mixed", modelName: "Mixed Media", mode: "all",
        prompt: "", requestId: "job-2", createdAt: "2026-11-13T00:00:00Z",
        outputs: [
          {url: "https://v3.fal.media/files/image.png", kind: "image"},
          {url: "https://v3.fal.media/files/clip.mp4", kind: "video"},
          {url: "https://v3.fal.media/files/audio.mp3", kind: "audio"},
        ],
      }] },
    });
    const gallery = within(screen.getByRole("region", { name: "Generated media library" }));
    expect(gallery.queryByText("Unused draft")).not.toBeInTheDocument();
    expect(container.querySelector(".fal-studio-job-prompt")).not.toBeInTheDocument();
    expect(gallery.getByRole("img", { name: "Generated image" })).toBeInTheDocument();
    expect(container.querySelector("video")).toHaveAttribute("aria-label", "Generated video");
    expect(container.querySelector("audio")).toHaveAttribute("aria-label", "Generated audio");
  });

  it("requires an explicit confirmation before cancelling a running paid request", async () => {
    const { user, funcs } = setup({ mediaOverride: {
      status: "running", requestId: "running-job",
    } });
    await user.click(screen.getByRole("button", { name: "Cancel request" }));
    let dialog = await screen.findByRole("dialog", { name: "Cancel Fal request?" });
    expect(within(dialog).getByRole("button", { name: "Cancel request" })).toHaveAttribute("data-destructive", "true");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(funcs.onCancel).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Cancel request" }));
    dialog = await screen.findByRole("dialog", { name: "Cancel Fal request?" });
    await user.click(within(dialog).getByRole("button", { name: "Cancel request" }));
    await waitFor(() => expect(funcs.onCancel).toHaveBeenCalledOnce());
  });

  it("does not generate a paid request if billing confirmation is declined", async () => {
    const { user, funcs } = setup({ mediaOverride: {
      modelId: "fal-ai/model-economy", modelName: "Economy Model", prompt: "Moonrise",
      quote: {status: "ready", id: "one-use-token", modelId: "fal-ai/model-economy",
        expiresAt: Math.floor(Date.now() / 1000) + 200, estimate: .02, currency: "USD"},
    } });
    await user.click(screen.getByRole("button", { name: "Confirm & generate" }));
    const dialog = await screen.findByRole("dialog", { name: "Generate media?" });
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(funcs.onGenerate).not.toHaveBeenCalled();
    expect(funcs.onPrepare).not.toHaveBeenCalled();
  });

  it("safe delete requires confirmation when remote work is running", async () => {
    const { user, funcs } = setup({mediaOverride: {
      status: "running", requestId: "764cabcf-b745-4b3e-ae38-1200304cf45b",
    }});
    await user.click(screen.getByRole("button", { name: "Delete Fal Media Studio node" }));
    let dialog = await screen.findByRole("dialog", { name: "Delete Fal Media Studio node?" });
    expect(within(dialog).getByRole("button", { name: "Delete node" })).toHaveAttribute("data-destructive", "true");
    await user.click(within(dialog).getByRole("button", { name: "Cancel" }));
    expect(funcs.onDelete).not.toHaveBeenCalled();
    await user.click(screen.getByRole("button", { name: "Delete Fal Media Studio node" }));
    dialog = await screen.findByRole("dialog", { name: "Delete Fal Media Studio node?" });
    await user.click(within(dialog).getByRole("button", { name: "Delete node" }));
    await waitFor(() => expect(funcs.onDelete).toHaveBeenCalledOnce());
  });
});
