# Syntax highlighting

Graphlink's shared Markdown pipeline uses the full grammar registry from the
locked Lowlight / Highlight.js engine. It renders structured text and span
nodes, not serialized HTML. The same pipeline covers node cards, code
previews, pending Python approval previews, and Document View.

## Language coverage and behavior

The bundled registry supports roughly 190 languages. See the
[upstream grammar list](https://github.com/highlightjs/highlight.js/blob/11.11.1/SUPPORTED_LANGUAGES.md)
for names and aliases; entries requiring a separate package are not bundled.
Common generated labels such as Python3, TSX, JSX, C++, C#, F#, shellscript,
pwsh, and YAML aliases are normalized for lookup without changing the visible
language label. Use an explicit language on fenced blocks. Unknown languages,
unlabelled code, and text/nohighlight fences are rendered as exact plain text;
the app deliberately does not guess.

Highlighting is local and works offline. Nothing executes, uploads, or
persists the code through the highlighter. Embedded markup remains inert.
Copy uses the rendered source text rather than the token markup; Markdown's
normal newline normalization still applies. Raw code previews size their
fences to the actual source and validate the language label.

## Responsiveness and theme

The tokenizer registry is created once on first use. A bounded, in-memory LRU
cache shares token trees across equivalent rerenders and normalized aliases;
independent copies prevent search marks from modifying cached trees.
Per-block, per-line, per-document and token-tree limits avoid excessive
highlighting and DOM growth. Code exceeding a limit stays fully readable/
copyable without token colors. These are resource limits, not a hard
wall-clock deadline: this integration uses the synchronous Markdown pipeline,
not a worker or semantic language server.

Code content deliberately uses a chromatic palette, independent of graphite
application chrome. Each palette has individually tuned dark and light values:

| Syntax role | Visual treatment |
| --- | --- |
| Keywords and control flow | Violet, semibold |
| Strings and regular expressions | Green and gold |
| Numbers and literals | Amber and warm orange |
| Functions, builtins, and types | Blue, cyan, and teal |
| Properties, attributes, and variables | Coral and magenta |
| Comments and punctuation | Muted slate and neutral blue-grey |
| Metadata and directives | Lavender |
| Diff additions and deletions | Green/red text and subtle contrasting fills; +/- prefixes retained |
| Search results | Gold-toned foreground/background pairs; current match outlined |

Colors are CSS custom properties, so switching theme does not re-tokenize code.
All 17 foreground roles are checked against the code surface and the existing
text-bearing surfaces in both themes. Diff and search pairs have additional
contrast assertions. Citation outlines remain visible without washing out code.
The base code surface is a deep inset, with preserved indentation and
horizontal scrolling. Search, citation and copy continue to operate on source.

## Validation

From `web_ui/`, run:

```sh
npm ci
npm run test -- src/app/canvas/syntaxHighlight.test.ts src/app/canvas/syntaxHighlight.integration.test.tsx src/app/canvas/NodeMarkdown.test.tsx src/app/canvas/DocumentViewMarkdown.test.tsx src/lib/tokens/token-theme-contrast.test.ts
npm run check
```

For a visual review, open a note with Python, TSX, C++, Dockerfile, Julia,
HTML with embedded JavaScript, and unified diff fences. Switch dark/light
themes, search across a keyword and identifier, copy a block, and inspect
a large unhighlighted snippet and an unknown fence. Verify the corresponding
code node and pending approval preview preserve source containing literal
backtick fences. No CI gates are relaxed by this change.
