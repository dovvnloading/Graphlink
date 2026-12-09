import type { Element, Root } from "hast";
import { all } from "lowlight";
import { unified } from "unified";
import { describe, expect, it } from "vitest";
import { visit } from "unist-util-visit";
import { rehypeHighlightSearchMatches } from "./documentViewSearchHighlight";
import {
  languageFromClassName,
  MAX_SYNTAX_BLOCK_CHARS,
  MAX_SYNTAX_BLOCKS,
  MAX_SYNTAX_DOCUMENT_CHARS,
  MAX_SYNTAX_LINE_CHARS,
  rehypeSyntaxHighlight,
} from "./syntaxHighlight";

function codeBlock(language: string, source: string, extraClasses: string[] = []): Element {
  return {
    type: "element",
    tagName: "code",
    properties: { className: [...(language ? ["language-" + language] : []), ...extraClasses] },
    children: [{ type: "text", value: source }],
  };
}

function documentWith(...blocks: Element[]): Root {
  return {
    type: "root",
    children: blocks.map((block) => ({
      type: "element", tagName: "pre", properties: {}, children: [block],
    })),
  };
}

function highlight(tree: Root) {
  unified().use(rehypeSyntaxHighlight).runSync(tree);
}

function textOf(node: Root | Element): string {
  let text = "";
  visit(node, "text", (child) => { text += child.value; });
  return text;
}

function isHighlighted(block: Element): boolean {
  return Array.isArray(block.properties.className) && block.properties.className.includes("hljs");
}

function tokenSpans(block: Element): Element[] {
  const spans: Element[] = [];
  visit(block, "element", (node) => {
    if (node.tagName === "span") spans.push(node);
  });
  return spans;
}

function hasClass(node: Element, name: string): boolean {
  return Array.isArray(node.properties.className) && node.properties.className.includes(name);
}

describe("Graphlink syntax highlighting", () => {
  it("ships the full bundled grammar registry, not just the common subset", () => {
    expect(Object.keys(all).length).toBeGreaterThanOrEqual(180);
  });

  it.each([
    ["python", 'def greet(name):\n    return f"Hi {name}"\n'],
    ["PYTHON3", 'print("hello")\n'],
    ["TSX", 'const App = () => <div className="hi">Hello</div>;\n'],
    ["JSX", 'const App = () => <div>Hello</div>;\n'],
    ["c++", 'template<typename T> T twice(T x) { return x + x; }\n'],
    ["c#", 'public class Item { public int Value { get; set; } }\n'],
    ["f#", 'let square x = x * x\n'],
    ["objective-c", '@interface Person : NSObject\n@end\n'],
    ["Objective-C++", '@implementation Item\n@end\n'],
    ["objc++", '@interface Item : NSObject\n@end\n'],
    ["rust", 'fn main() { let n: u32 = 42; }\n'],
    ["go", 'package main\nfunc main() { println("hi") }\n'],
    ["haskell", 'module Main where\nmain = putStrLn "hi"\n'],
    ["elixir", 'defmodule Demo do\n  def hello, do: :world\nend\n'],
    ["julia", 'function square(x)\n    return x^2\nend\n'],
    ["clojure", '(defn square [x] (* x x))\n'],
    ["fortran", 'program hello\n  print *, "hello"\nend program hello\n'],
    ["matlab", 'function y = square(x)\n  y = x.^2;\nend\n'],
    ["protobuf", 'syntax = "proto3";\nmessage User { string name = 1; }\n'],
    ["dockerfile", 'FROM alpine:3\nRUN echo hello\n'],
    ["nginx", 'server { listen 80; location / { root /var/www; } }\n'],
    ["pwsh", '$name = "Graphlink"\nWrite-Host $name\n'],
    ["yml", 'jobs:\n  build:\n    enabled: true\n'],
    ["sql", 'SELECT id FROM users WHERE active = TRUE;\n'],
    ["diff", '-old value\n+new value\n'],
    ["html", '<script>const count = 42;</script><div data-id="1">Hi</div>\n'],
    ["python-repl", '>>> print("hello")\nhello\n'],
  ])("tokenizes %s without changing source", (language, source) => {
    const block = codeBlock(language, source);
    highlight(documentWith(block));
    expect(isHighlighted(block)).toBe(true);
    expect(tokenSpans(block).length).toBeGreaterThan(0);
    expect(textOf(block)).toBe(source);
    expect(block.properties.className).toContain("language-" + language);
    for (const span of tokenSpans(block)) {
      expect(Object.keys(span.properties)).toEqual(["className"]);
    }
  });

  it("distinguishes an actual keyword from a string and a comment", () => {
    const source = 'def greet():\n    # comment\n    return "hello"\n';
    const block = codeBlock("python", source);
    highlight(documentWith(block));
    const spans = tokenSpans(block);
    expect(spans.some((span) => hasClass(span, "hljs-keyword") && textOf(span) === "def")).toBe(true);
    expect(spans.some((span) => hasClass(span, "hljs-string") && textOf(span) === '"hello"')).toBe(true);
    expect(spans.some((span) => hasClass(span, "hljs-comment") && textOf(span).includes("# comment"))).toBe(true);
  });

  it("keeps embedded language tokens and diff roles available for the theme", () => {
    const html = codeBlock("html", '<script>const count = 42;</script><div data-id="1">Hi</div>\n');
    const diff = codeBlock("diff", "-old value\n+new value\n");
    highlight(documentWith(html, diff));
    expect(tokenSpans(html).some((span) => hasClass(span, "hljs-keyword") && textOf(span) === "const")).toBe(true);
    expect(tokenSpans(html).some((span) => hasClass(span, "hljs-number") && textOf(span) === "42")).toBe(true);
    expect(tokenSpans(diff).some((span) => hasClass(span, "hljs-addition") && textOf(span).startsWith("+"))).toBe(true);
    expect(tokenSpans(diff).some((span) => hasClass(span, "hljs-deletion") && textOf(span).startsWith("-"))).toBe(true);
    expect(textOf(html)).toContain("<script>const count = 42;</script>");
    expect(textOf(diff)).toBe("-old value\n+new value\n");
  });

  it("preserves partial streams, indentation, Unicode, entities and HTML-like text", () => {
    const source = '  const π = "😀 <script>&amp;</script>";\n\t// unfinished\n  const x = "';
    const block = codeBlock("javascript", source);
    highlight(documentWith(block));
    expect(textOf(block)).toBe(source);
    expect(isHighlighted(block)).toBe(true);
    const tags: string[] = [];
    visit(block, "element", (node) => { tags.push(node.tagName); });
    expect(tags.every((tag) => tag === "code" || tag === "span")).toBe(true);
  });

  it.each(["", "text", "plaintext", "nohighlight", "none", "unsupported-grammar-xyz", "__proto__", "constructor"])(
    "keeps %s as exact plain text rather than guessing", (label) => {
      const source = "def greet():\n  return 1\n";
      const block = codeBlock(label, source);
      highlight(documentWith(block));
      expect(isHighlighted(block)).toBe(false);
      expect(block.children).toEqual([{ type: "text", value: source }]);
    },
  );

  it("respects explicit opt-outs and leaves inline code untouched", () => {
    const optedOut = codeBlock("python", "print(1)", ["no-highlight"]);
    const inline = codeBlock("python", "print(2)");
    const tree = documentWith(optedOut);
    tree.children.push({ type: "element", tagName: "p", properties: {}, children: [inline] });
    highlight(tree);
    expect(isHighlighted(optedOut)).toBe(false);
    expect(isHighlighted(inline)).toBe(false);
  });

  it("bounds large blocks and long lines without truncating or starving later snippets", () => {
    const huge = codeBlock("python", "# a\n".repeat(Math.ceil(MAX_SYNTAX_BLOCK_CHARS / 4) + 1));
    const longLine = codeBlock("javascript", "x".repeat(MAX_SYNTAX_LINE_CHARS + 1));
    const small = codeBlock("python", "return 1\n");
    const source = textOf(huge);
    highlight(documentWith(huge, longLine, small));
    expect(isHighlighted(huge)).toBe(false);
    expect(isHighlighted(longLine)).toBe(false);
    expect(textOf(huge)).toBe(source);
    expect(textOf(longLine)).toHaveLength(MAX_SYNTAX_LINE_CHARS + 1);
    expect(isHighlighted(small)).toBe(true);
  });

  it("bounds the cumulative source and block count for a single document", () => {
    const source = ("# " + "x".repeat(2_900) + "\n").repeat(7);
    const count = Math.floor(MAX_SYNTAX_DOCUMENT_CHARS / source.length);
    const largeBlocks = Array.from({ length: count + 1 }, () => codeBlock("python", source));
    highlight(documentWith(...largeBlocks));
    expect(largeBlocks.slice(0, count).every(isHighlighted)).toBe(true);
    expect(isHighlighted(largeBlocks[count])).toBe(false);
    expect(textOf(largeBlocks[count])).toBe(source);

    const smallBlocks = Array.from({ length: MAX_SYNTAX_BLOCKS + 1 }, () => codeBlock("python", "return 1\n"));
    highlight(documentWith(...smallBlocks));
    expect(smallBlocks.filter(isHighlighted)).toHaveLength(MAX_SYNTAX_BLOCKS);
  });

  it("does not leak search marks or mutations between identical cached blocks", () => {
    const source = 'const value = "hello";\n';
    const first = codeBlock("javascript", source);
    const second = codeBlock("JS", source);
    const tree = documentWith(first);
    highlight(tree);
    rehypeHighlightSearchMatches("const value")(tree);
    const marks: Element[] = [];
    visit(first, "element", (node) => { if (node.tagName === "mark") marks.push(node); });
    expect(marks.length).toBeGreaterThan(1);
    expect(new Set(marks.map((mark) => mark.properties.dataSearchMatchIndex)).size).toBe(1);
    expect(textOf(first)).toBe(source);
    highlight(documentWith(second));
    visit(second, "element", (node) => { expect(node.tagName).not.toBe("mark"); });
    expect(textOf(second)).toBe(source);
    expect(isHighlighted(second)).toBe(true);
  });
});

describe("language labels", () => {
  it.each(["c++", "C#", "f#", "objective-c", "python-repl", "html.hbs", "TSX"])(
    "retains %s completely", (label) => {
      expect(languageFromClassName("hljs language-" + label)).toBe(label);
      expect(languageFromClassName(["language-" + label, "hljs"])).toBe(label);
    },
  );
  it("handles absent or unrelated classes", () => {
    expect(languageFromClassName(undefined)).toBe("");
    expect(languageFromClassName("not-language-python")).toBe("");
  });
});
