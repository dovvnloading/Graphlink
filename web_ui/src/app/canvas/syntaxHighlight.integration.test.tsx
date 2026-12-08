import { render } from "@testing-library/react";
import { describe, expect, it } from "vitest";
import { DocumentViewMarkdown } from "./DocumentViewMarkdown";
import { NodeMarkdown } from "./NodeMarkdown";
import { fenceCode } from "./codeFence";

describe.each([
  { name: "canvas nodes", Renderer: NodeMarkdown },
  { name: "Document View", Renderer: DocumentViewMarkdown },
])("syntax highlighting in $name", ({ Renderer }) => {
  it.each(["c++", "C#", "objective-c", "python-repl", "dockerfile"])(
    "renders the full %s language label", (language) => {
      const { container } = render(<Renderer content={fenceCode("example", language)} />);
      const label = container.querySelector(".node-md-code-block-language, .document-view-code-block-language");
      expect(label?.textContent).toBe(language);
    },
  );

  it("renders a grammar outside the previous default set and preserves source", () => {
    const source = 'FROM alpine:3\nRUN echo "hello"\n';
    const { container } = render(<Renderer content={fenceCode(source, "dockerfile")} />);
    const code = container.querySelector("pre > code");
    expect(code).toHaveClass("hljs");
    expect(code?.querySelector("span")).not.toBeNull();
    expect(code?.textContent).toBe(source);
  });

  it("keeps nested fences, links and markup inert in raw source previews", () => {
    const source = [
      'print("😀")',
      String.fromCharCode(96).repeat(3),
      "[link](https://example.com)",
      "<img src=x onerror=alert(1)>",
      String.fromCharCode(96).repeat(7),
      "",
    ].join("\n");
    const { container } = render(<Renderer content={fenceCode(source, "python")} />);
    expect(container.querySelectorAll("pre > code")).toHaveLength(1);
    expect(container.querySelector("pre > code")?.textContent).toBe(source);
    expect(container.querySelector("a, img, script")).toBeNull();
  });

  it("rejects a language label containing a Markdown injection", () => {
    const source = "print(1)\n";
    const malicious = "python\n" + String.fromCharCode(96).repeat(3) + "\n[link](https://example.com)";
    const { container } = render(<Renderer content={fenceCode(source, malicious)} />);
    expect(container.querySelectorAll("pre > code")).toHaveLength(1);
    expect(container.querySelector("pre > code")?.textContent).toBe(source);
    expect(container.querySelector("a")).toBeNull();
  });

  it("does not add a second trailing newline to a raw preview", () => {
    const { container } = render(<Renderer content={fenceCode("print(1)\n", "python")} />);
    expect(container.querySelector("pre > code")?.textContent).toBe("print(1)\n");
  });
});

it("Document View keeps a single logical search match across grammar token boundaries", () => {
  const { container } = render(
    <DocumentViewMarkdown content={fenceCode("const value = 42;\n", "typescript")} searchQuery="const value" />,
  );
  const code = container.querySelector("pre > code");
  const marks = code?.querySelectorAll("mark.document-view-search-match");
  expect(code).toHaveClass("hljs");
  expect(marks?.length).toBeGreaterThan(1);
  expect(new Set(Array.from(marks ?? [], (mark) => mark.getAttribute("data-search-match-index"))).size).toBe(1);
  expect(code?.textContent).toBe("const value = 42;\n");
});
