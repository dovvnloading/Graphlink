import type { Element, ElementContent, Root, RootContent, Text } from "hast";
import { all, createLowlight } from "lowlight";
import type { Plugin } from "unified";
import { visit } from "unist-util-visit";

/** Resource budgets apply to highlighting, never to the displayed/copied source.
 * Tokenization is synchronous (ReactMarkdown's pipeline); do not auto-detect
 * arbitrary prose or feed unbounded generated/streaming text into a grammar.
 */
export const MAX_SYNTAX_BLOCK_CHARS = 24_000;
export const MAX_SYNTAX_LINE_CHARS = 4_000;
export const MAX_SYNTAX_DOCUMENT_CHARS = 72_000;
export const MAX_SYNTAX_BLOCKS = 40;
const MAX_TOKEN_NODES = 8_000;
const MAX_TOKEN_DEPTH = 64;
const MAX_DOCUMENT_TOKEN_NODES = 16_000;
const MAX_CACHE_ENTRIES = 128;
const MAX_CACHE_CHARS = 200_000;
const MAX_CACHE_NODES = 24_000;

// Explicit aliases common in generated Markdown; other aliases are resolved
// by the installed grammar registry. No guessing for unknown/unlabelled code.
const ALIASES = new Map([
  ["c++", "cpp"], ["c#", "csharp"], ["f#", "fsharp"],
  ["objective-c", "objectivec"], ["objective-c++", "objectivec"], ["objc++", "objectivec"],
  ["js", "javascript"], ["jsx", "javascript"], ["mjs", "javascript"], ["cjs", "javascript"],
  ["ts", "typescript"], ["tsx", "typescript"], ["mts", "typescript"], ["cts", "typescript"],
  ["py", "python"], ["python3", "python"], ["py3", "python"],
  ["sh", "bash"], ["zsh", "bash"], ["shellscript", "bash"],
  ["ps1", "powershell"], ["pwsh", "powershell"],
  ["yml", "yaml"], ["html", "xml"], ["svg", "xml"],
  ["md", "markdown"], ["rs", "rust"], ["golang", "go"], ["rb", "ruby"],
]);
const PLAIN = new Set(["text", "txt", "plain", "plaintext", "none", "nohighlight", "no-highlight"]);

/** Read the complete fence label (C++, C#, objective-c, python-repl, etc.).
 * Preserve the original spelling for the badge; normalize only for lookup.
 */
export function languageFromClassName(className: unknown): string {
  const classes = Array.isArray(className) ? className : typeof className === "string" ? className.split(/\s+/) : [];
  for (const value of classes) {
    if (typeof value !== "string") continue;
    const match = /^(?:language|lang)-(.+)$/.exec(value);
    if (match) return match[1];
  }
  return "";
}

function normalizeLanguage(label: string): string | null {
  const name = label.trim().toLowerCase();
  if (!/^[a-z0-9_+.#/-]{1,64}$/.test(name) || PLAIN.has(name)) return null;
  return ALIASES.get(name) ?? name;
}

// One registry per page, created only on the first eligible code block.
// Register every bundled grammar once, not once per Markdown render.
let highlighter: ReturnType<typeof createLowlight> | undefined;
function engine() {
  return highlighter ??= createLowlight(all);
}

type SyntaxNode = Text | (Element & { properties: { className: string[] }; children: SyntaxNode[] });
interface Tokenized {
  children: SyntaxNode[];
  count: number;
}
interface CacheEntry {
  sourceLength: number;
  result: Tokenized | null;
}
const cache = new Map<string, CacheEntry>();
let cacheChars = 0;
let cacheNodes = 0;

/** Validate the token tree and exact text round trip before publishing it.
 * Only text and span/className are admitted; no HTML serialization, links,
 * style attributes, or other grammar output can become executable markup.
 */
function checkedTokens(children: RootContent[], source: string): Tokenized | null {
  let count = 0;
  let offset = 0;
  function walk(nodes: RootContent[] | ElementContent[], depth: number): SyntaxNode[] | null {
    if (depth > MAX_TOKEN_DEPTH) return null;
    const result: SyntaxNode[] = [];
    for (const node of nodes) {
      if (++count > MAX_TOKEN_NODES) return null;
      if (node.type === "text") {
        if (!source.startsWith(node.value, offset)) return null;
        offset += node.value.length;
        result.push({ type: "text", value: node.value });
      } else if (node.type === "element" && node.tagName === "span") {
        const classes = node.properties.className;
        if (!Array.isArray(classes) || !classes.every((name) => typeof name === "string")) return null;
        const nested = walk(node.children, depth + 1);
        if (!nested) return null;
        result.push({ type: "element", tagName: "span", properties: { className: [...classes] }, children: nested });
      } else {
        return null;
      }
    }
    return result;
  }
  const checked = walk(children, 0);
  return checked && offset === source.length ? { children: checked, count } : null;
}

function cloneTokens(nodes: SyntaxNode[]): SyntaxNode[] {
  return nodes.map((node) => node.type === "text"
    ? { ...node }
    : { ...node, properties: { className: [...node.properties.className] }, children: cloneTokens(node.children) });
}

function remember(key: string, entry: CacheEntry) {
  cache.set(key, entry);
  cacheChars += entry.sourceLength;
  cacheNodes += entry.result?.count ?? 0;
  while (cache.size > MAX_CACHE_ENTRIES || cacheChars > MAX_CACHE_CHARS || cacheNodes > MAX_CACHE_NODES) {
    const oldest = cache.keys().next().value;
    if (oldest === undefined) break;
    const removed = cache.get(oldest)!;
    cache.delete(oldest);
    cacheChars -= removed.sourceLength;
    cacheNodes -= removed.result?.count ?? 0;
  }
}

function tokenize(language: string, source: string): Tokenized | null {
  const key = language + "\0" + source;
  const hit = cache.get(key);
  if (hit) {
    cache.delete(key);
    cache.set(key, hit);
    return hit.result;
  }
  let result: Tokenized | null = null;
  try {
    const grammar = engine();
    if (grammar.registered(language)) {
      result = checkedTokens(grammar.highlight(language, source).children, source);
    }
  } catch {
    // A partial stream or failing grammar must never blank the whole node.
    // Cache this exact failure too, so unrelated rerenders do not retry it.
  }
  remember(key, { sourceLength: source.length, result });
  return result;
}

function withinLineBudget(source: string): boolean {
  let length = 0;
  for (let i = 0; i < source.length; i++) {
    if (source[i] === "\n" || source[i] === "\r") length = 0;
    else if (++length > MAX_SYNTAX_LINE_CHARS) return false;
  }
  return true;
}

/** Shared HAST transform for both Markdown renderers. Run before search and
 * citations. A new tree is cloned from the cache on every render because
 * downstream search transforms mutate text leaves in place.
 */
export const rehypeSyntaxHighlight: Plugin<[], Root> = () => (tree) => {
  let remainingChars = MAX_SYNTAX_DOCUMENT_CHARS;
  let remainingNodes = MAX_DOCUMENT_TOKEN_NODES;
  let blocks = 0;
  visit(tree, "element", (node, _index, parent) => {
    if (node.tagName !== "code" || parent?.type !== "element" || parent.tagName !== "pre") return;
    const classes = node.properties.className;
    if (Array.isArray(classes) && classes.some((name) => name === "no-highlight" || name === "nohighlight" || name === "hljs")) return;
    const language = normalizeLanguage(languageFromClassName(classes));
    if (!language || blocks >= MAX_SYNTAX_BLOCKS || remainingNodes <= 0) return;
    // Only process raw code text, not an already-transformed tree.
    if (!node.children.every((child): child is Text => child.type === "text")) return;
    const source = node.children.map((child) => child.value).join("");
    if (!source || source.length > MAX_SYNTAX_BLOCK_CHARS || source.length > remainingChars || !withinLineBudget(source)) return;
    remainingChars -= source.length;
    blocks++;
    const result = tokenize(language, source);
    if (!result || result.count > remainingNodes) return;
    remainingNodes -= result.count;
    node.properties.className = [...(Array.isArray(classes) ? classes : []), "hljs"];
    node.children = cloneTokens(result.children);
  });
};
