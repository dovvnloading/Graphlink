/** Present raw source as inert Markdown, even when it contains closing fences.
 * A language label is data too: never allow it to inject another Markdown line.
 * CommonMark supplies one final newline when the source does not have one.
 */
export function fenceCode(source: string, language: string): string {
  const candidate = language.trim();
  const label = /^[a-z0-9_+.#/-]{1,64}$/i.test(candidate) ? candidate : "";
  let length = 3;
  for (const run of source.matchAll(/`+/g)) {
    length = Math.max(length, run[0].length + 1);
  }
  const fence = "`".repeat(length);
  return fence + label + "\n" + source + (source.endsWith("\n") ? "" : "\n") + fence;
}
