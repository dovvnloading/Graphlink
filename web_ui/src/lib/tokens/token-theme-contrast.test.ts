/**
 * ADR-012 stage 12.1: gl-vars-dev.css's own drift/contrast guard - the
 * frontend-toolchain replacement for the deleted Qt-era Python drift test
 * (test_gl_vars_dev_css.py, which checked the file against a Python
 * generator that no longer exists). There is no other consumer left for
 * this file to drift AGAINST, so "drift" here means something different
 * and more useful than before: the file's own INTERNAL consistency across
 * its three cascade layers, and real accessibility math against the values
 * actually shipped.
 *
 * Three things checked, matching the three real ways this file could
 * silently break without any of the other CSS/TS tests catching it:
 *
 * 1. TOKEN-NAME PARITY: every --gl-* name defined in the dark block is also
 *    defined in the light block, and vice versa. Without this, a token
 *    added to one theme and forgotten in the other doesn't error - it just
 *    silently falls through the cascade to the OTHER theme's inherited
 *    value (a light-mode component painted with a stray dark-mode color),
 *    which is exactly the kind of bug that only shows up visually, in one
 *    theme, and nowhere in a type system.
 * 2. LIGHT-BLOCK IDENTITY: the light palette is intentionally duplicated
 *    across two blocks (the prefers-color-scheme media query, for a user
 *    who hasn't explicitly chosen, and the [data-theme="light"] attribute
 *    selector, for one who has - see this file's own header for why plain
 *    CSS can't express "either selector, one value list" without a
 *    preprocessor). Duplication this exact is a real drift risk on its own
 *    - this test is the thing that makes editing only one of the two blocks
 *    a hard failure instead of a silent light/dark-preference-dependent bug.
 * 3. WCAG AA CONTRAST: real relative-luminance contrast ratios (not raw RGB
 *    distance, which is not what the eye or the spec measures) for the
 *    surface/text pairs that carry real body copy, in BOTH themes. The
 *    light palette is a systematic per-token derivation from dark (see the
 *    CSS file's own header) - this is what actually PROVES the derivation
 *    stayed legible rather than just plausible-looking.
 */
import { describe, expect, it } from "vitest";
import { readFileSync } from "node:fs";
import { dirname, join } from "node:path";
import { fileURLToPath } from "node:url";

const HERE = dirname(fileURLToPath(import.meta.url));
const CSS_PATH = join(HERE, "gl-vars-dev.css");
// Comments stripped before any selector search: this file's own header
// comment quotes the cascade's selector syntax as documentation prose
// (":root { }", ":root:not(...)", etc.) - a naive indexOf against the raw
// text would match those quotes instead of the real rules below them.
const CSS_COMMENT_RE = /\/\*[\s\S]*?\*\//g;
const css = readFileSync(CSS_PATH, "utf-8").replace(CSS_COMMENT_RE, "");

const TOKEN_RE = /(--gl-[a-z0-9-]+):\s*([^;]+);/g;

function parseTokens(blockText: string): Map<string, string> {
  const tokens = new Map<string, string>();
  for (const match of blockText.matchAll(TOKEN_RE)) {
    tokens.set(match[1], match[2].trim());
  }
  return tokens;
}

// Extracts the FIRST top-level brace-balanced { ... } body following the
// given selector text - simple brace counting is sufficient here (no
// nested {} inside a token declaration), and is what lets this pull the
// media-query's NESTED :root:not(...) block out distinctly from the outer
// @media wrapper.
function extractBlock(source: string, selectorText: string): string {
  const start = source.indexOf(selectorText);
  if (start === -1) {
    throw new Error(`selector not found: ${selectorText}`);
  }
  const braceStart = source.indexOf("{", start);
  let depth = 0;
  let i = braceStart;
  for (; i < source.length; i++) {
    if (source[i] === "{") depth++;
    else if (source[i] === "}") {
      depth--;
      if (depth === 0) break;
    }
  }
  return source.slice(braceStart + 1, i);
}

const darkBlock = extractBlock(css, ":root {");
const mediaOuterBlock = extractBlock(css, "@media (prefers-color-scheme: light)");
const mediaLightBlock = extractBlock(mediaOuterBlock, ':root:not([data-theme="dark"]) {');
const explicitLightBlock = extractBlock(css, ':root[data-theme="light"] {');

const darkTokens = parseTokens(darkBlock);
const mediaLightTokens = parseTokens(mediaLightBlock);
const explicitLightTokens = parseTokens(explicitLightBlock);

describe("gl-vars-dev.css structure sanity", () => {
  it("found a non-trivial number of tokens in each block (sanity-checks the extraction itself)", () => {
    expect(darkTokens.size).toBeGreaterThan(100);
    expect(mediaLightTokens.size).toBeGreaterThan(100);
    expect(explicitLightTokens.size).toBeGreaterThan(100);
  });
});

describe("token-name parity between dark and light", () => {
  it("every dark token has a light counterpart (prefers-color-scheme block)", () => {
    const missing = [...darkTokens.keys()].filter((name) => !mediaLightTokens.has(name));
    expect(missing).toEqual([]);
  });

  it("every light token (prefers-color-scheme block) has a dark counterpart", () => {
    const missing = [...mediaLightTokens.keys()].filter((name) => !darkTokens.has(name));
    expect(missing).toEqual([]);
  });

  it("every dark token has a light counterpart ([data-theme=light] block)", () => {
    const missing = [...darkTokens.keys()].filter((name) => !explicitLightTokens.has(name));
    expect(missing).toEqual([]);
  });
});

describe("the two light blocks stay identical", () => {
  it("prefers-color-scheme and [data-theme=light] define the exact same token set with the exact same values", () => {
    expect(Object.fromEntries(explicitLightTokens)).toEqual(Object.fromEntries(mediaLightTokens));
  });
});

// -- WCAG contrast --------------------------------------------------------

function relativeLuminance(hex: string): number {
  const clean = hex.replace("#", "");
  const r = parseInt(clean.slice(0, 2), 16) / 255;
  const g = parseInt(clean.slice(2, 4), 16) / 255;
  const b = parseInt(clean.slice(4, 6), 16) / 255;
  const lin = (c: number) => (c <= 0.03928 ? c / 12.92 : ((c + 0.055) / 1.055) ** 2.4);
  return 0.2126 * lin(r) + 0.7152 * lin(g) + 0.0722 * lin(b);
}

function contrastRatio(hexA: string, hexB: string): number {
  const lA = relativeLuminance(hexA);
  const lB = relativeLuminance(hexB);
  const lighter = Math.max(lA, lB);
  const darker = Math.min(lA, lB);
  return (lighter + 0.05) / (darker + 0.05);
}

const WCAG_AAA_TEXT = 7.0;
const WCAG_AA_TEXT = 4.5;
const WCAG_NON_TEXT = 3.0;

// Every token carrying text is held to a published WCAG 2.2 tier on ALL
// text-bearing surfaces. The new dark overlay is lighter than the field,
// so the field alone is no longer the worst-case dark surface.
//
//   AAA normal text (7:1)  - the body/heading roles.
//   AA normal text (4.5:1) - the deliberately de-emphasized roles. 4.5:1 is
//                            simultaneously AA for normal text and AAA for
//                            large text, so this is a real published bar,
//                            not a local carve-out.
//
// This replaces an AA-large (3:1) allowance that had applied to
// --gl-surface-text-muted alone. Muted carries more of this app's text than
// any token except --gl-surface-text-primary, and at 3.29:1 against a field
// surface it read as washed out in dark mode; the semantic-status greys were
// worse still (2.89:1 in light). Borders, shadows and dividers are NOT in
// this table - they are deliberately low-contrast in both themes, and
// testing them against a text bar would be testing the wrong thing.
const TEXT_TOKENS: Array<[textVar: string, minRatio: number]> = [
  ["--gl-surface-text-bright", WCAG_AAA_TEXT],
  ["--gl-surface-text-strong", WCAG_AAA_TEXT],
  ["--gl-surface-text-primary", WCAG_AAA_TEXT],
  ["--gl-surface-text-soft", WCAG_AAA_TEXT],
  ["--gl-surface-text-secondary", WCAG_AAA_TEXT],
  ["--gl-surface-text-label", WCAG_AAA_TEXT],
  ["--gl-surface-text-muted", WCAG_AA_TEXT],
  ["--gl-semantic-status-error", WCAG_AA_TEXT],
  ["--gl-semantic-status-warning", WCAG_AA_TEXT],
  ["--gl-semantic-status-success", WCAG_AA_TEXT],
  ["--gl-semantic-status-info", WCAG_AA_TEXT],
  ["--gl-palette-selection", WCAG_AA_TEXT],
  ["--gl-semantic-search-highlight", WCAG_AA_TEXT],
  ["--gl-syntax-addition", WCAG_AA_TEXT],
  ["--gl-syntax-builtin", WCAG_AA_TEXT],
  ["--gl-syntax-comment", WCAG_AA_TEXT],
  ["--gl-syntax-deletion", WCAG_AA_TEXT],
  ["--gl-syntax-function", WCAG_AA_TEXT],
  ["--gl-syntax-keyword", WCAG_AA_TEXT],
  ["--gl-syntax-literal", WCAG_AA_TEXT],
  ["--gl-syntax-meta", WCAG_AA_TEXT],
  ["--gl-syntax-number", WCAG_AA_TEXT],
  ["--gl-syntax-operator", WCAG_AA_TEXT],
  ["--gl-syntax-property", WCAG_AA_TEXT],
  ["--gl-syntax-punctuation", WCAG_AA_TEXT],
  ["--gl-syntax-regexp", WCAG_AA_TEXT],
  ["--gl-syntax-string", WCAG_AA_TEXT],
  ["--gl-syntax-tag", WCAG_AA_TEXT],
  ["--gl-syntax-type", WCAG_AA_TEXT],
  ["--gl-syntax-variable", WCAG_AA_TEXT],
];

// Keep the field in the checked set; it is the lowest-contrast light surface.
const FIELD_SURFACE = "--gl-surface-field";

// The remaining surfaces that carry real body copy, checked for the primary
// body token so a surface can never drift light/dark on its own.
const BODY_SURFACES = [
  "--gl-surface-window",
  "--gl-surface-node-body",
  "--gl-surface-inset",
  "--gl-surface-inset-deep",
  "--gl-surface-canvas",
  "--gl-surface-raised",
  "--gl-surface-overlay",
];
const TEXT_SURFACES = [FIELD_SURFACE, ...BODY_SURFACES];

describe.each([
  ["dark", darkTokens],
  ["light", explicitLightTokens],
] as const)("%s theme: text contrast meets its WCAG bar", (themeName, tokens) => {
  it.each(TEXT_TOKENS)(
    `%s on every text surface (>= %s:1)`,
    (textVar, minRatio) => {
      const textHex = tokens.get(textVar);
      expect(textHex, `${textVar} missing in ${themeName}`).toBeDefined();

      for (const surfaceVar of TEXT_SURFACES) {
        const surface = tokens.get(surfaceVar);
        expect(surface, `${surfaceVar} missing in ${themeName}`).toBeDefined();
        const ratio = contrastRatio(surface!, textHex!);
        expect(
          ratio,
          `${themeName} ${surfaceVar}(${surface}) / ${textVar}(${textHex}) = ${ratio.toFixed(2)}:1, needs >= ${minRatio}:1`,
        ).toBeGreaterThanOrEqual(minRatio);
      }
    },
  );

  it.each(BODY_SURFACES)("--gl-surface-text-primary on %s (>= 7:1)", (surfaceVar) => {
    const surface = tokens.get(surfaceVar);
    const textHex = tokens.get("--gl-surface-text-primary");
    expect(surface, `${surfaceVar} missing in ${themeName}`).toBeDefined();
    expect(textHex).toBeDefined();

    const ratio = contrastRatio(surface!, textHex!);
    expect(
      ratio,
      `${themeName} ${surfaceVar}(${surface}) / primary(${textHex}) = ${ratio.toFixed(2)}:1`,
    ).toBeGreaterThanOrEqual(WCAG_AAA_TEXT);
  });

  it("the composer input's own text clears AAA on its field", () => {
    const surface = tokens.get("--gl-surface-field");
    const textHex = tokens.get("--gl-composer-input-text");
    expect(surface).toBeDefined();
    expect(textHex).toBeDefined();
    expect(contrastRatio(surface!, textHex!)).toBeGreaterThanOrEqual(WCAG_AAA_TEXT);
  });
});

// The code palette is intentionally chromatic in both themes, while the
// application chrome retains its existing independent neutral tokens.
const SYNTAX_ROLES = [
  "addition",
  "builtin",
  "comment",
  "deletion",
  "function",
  "keyword",
  "literal",
  "meta",
  "number",
  "operator",
  "property",
  "punctuation",
  "regexp",
  "string",
  "tag",
  "type",
  "variable",
] as const;
const CODE_CONTRAST_PAIRS = [
  ["addition", "addition-background"],
  ["deletion", "deletion-background"],
  ["match-foreground", "match-background"],
  ["current-match-foreground", "current-match-background"],
] as const;

describe.each([
  ["dark", darkTokens],
  ["light", explicitLightTokens],
] as const)("%s theme: syntax color contracts", (_themeName, tokens) => {
  it("uses distinct chromatic colors for the principal grammar roles", () => {
    const primary = ["keyword", "string", "number", "function", "type", "property", "variable", "comment"];
    const colors = primary.map((role) => tokens.get("--gl-syntax-" + role));
    expect(new Set(colors).size).toBe(primary.length);
    for (const role of primary.filter((role) => role !== "comment")) {
      const hex = tokens.get("--gl-syntax-" + role)!;
      expect(hex).toMatch(/^#[0-9a-f]{6}$/i);
      const channels = [1, 3, 5].map((offset) => parseInt(hex.slice(offset, offset + 2), 16));
      expect(Math.max(...channels) - Math.min(...channels)).toBeGreaterThanOrEqual(24);
    }
  });

  it.each(SYNTAX_ROLES)("%s clears AA on the actual code surface", (role) => {
    const color = tokens.get("--gl-syntax-" + role);
    const background = tokens.get("--gl-surface-inset-deep");
    expect(color).toBeDefined();
    expect(background).toBeDefined();
    expect(contrastRatio(color!, background!)).toBeGreaterThanOrEqual(WCAG_AA_TEXT);
  });

  it.each(CODE_CONTRAST_PAIRS)("%s clears AA on %s", (foreground, background) => {
    const fg = tokens.get("--gl-syntax-" + foreground);
    const bg = tokens.get("--gl-syntax-" + background);
    expect(fg).toBeDefined();
    expect(bg).toBeDefined();
    expect(contrastRatio(fg!, bg!)).toBeGreaterThanOrEqual(WCAG_AA_TEXT);
  });
});

// UI-04: check newly introduced color tokens as well as the legacy text roles.
// The accent is a selection indicator (not body text), so contrast is checked
// against the canvas where that indicator appears, never against a text role.
describe.each([
  ["dark", darkTokens],
  ["light", explicitLightTokens],
] as const)("%s theme: v2 color and overlay contracts", (themeName, tokens) => {
  it("selection tint aliases stay in sync and show against the canvas", () => {
    expect(tokens.get("--gl-graph-selection")).toBe("var(--gl-accent)");
    expect(tokens.get("--gl-connection-active")).toBe("var(--gl-accent)");
    const accent = tokens.get("--gl-accent");
    const canvas = tokens.get("--gl-surface-canvas");
    expect(accent).toBeDefined();
    expect(canvas).toBeDefined();
    expect(contrastRatio(accent!, canvas!)).toBeGreaterThanOrEqual(WCAG_AA_TEXT);
    // The 4.5:1 canvas check remains. A selection outline / accent bar on
    // field, raised or overlay surfaces needs at least 3:1 (non-text).
    for (const surfaceName of ["--gl-surface-field", "--gl-surface-raised", "--gl-surface-overlay"]) {
      const surface = tokens.get(surfaceName);
      expect(surface, `${surfaceName} missing in ${themeName}`).toBeDefined();
      expect(contrastRatio(accent!, surface!)).toBeGreaterThanOrEqual(WCAG_NON_TEXT);
    }
  });

  it("overlay elevation and scrim match the palette", () => {
    const overlay = tokens.get("--gl-surface-overlay");
    const raised = tokens.get("--gl-surface-raised");
    expect(overlay).toBeDefined();
    expect(raised).toBeDefined();
    if (themeName === "light") {
      expect(tokens.get("--gl-surface-canvas")).toBe("#F2F2F2");
      expect(raised).toBe("#FFFFFF");
      expect(overlay).toBe("#FFFFFF");
      expect(tokens.get("--gl-scrim")).toBe("rgba(15, 15, 15, 0.16)");
      expect(tokens.get("--gl-shadow-popover")).toContain("rgba(0, 0, 0, 0.18)");
      expect(tokens.get("--gl-shadow-dialog")).toContain("rgba(0, 0, 0, 0.22)");
    } else {
      expect(relativeLuminance(overlay!)).toBeGreaterThan(relativeLuminance(raised!));
      expect(tokens.get("--gl-scrim")).toBe("rgba(0, 0, 0, 0.43)");
      expect(tokens.get("--gl-shadow-popover")).toContain("rgba(0, 0, 0, 0.45)");
      expect(tokens.get("--gl-shadow-dialog")).toContain("rgba(0, 0, 0, 0.55)");
    }
  });
});

describe("the contrast checker itself catches a real regression", () => {
  it("flags a low-contrast pair", () => {
    // near-identical grays - should fail AA badly
    expect(contrastRatio("#808080", "#888888")).toBeLessThan(WCAG_AA_TEXT);
  });

  it("passes a genuinely high-contrast pair", () => {
    expect(contrastRatio("#ffffff", "#000000")).toBeGreaterThanOrEqual(WCAG_AA_TEXT);
  });
});
