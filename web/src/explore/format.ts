// Small text helpers for what the API returns. Attribute values and
// descriptions come from the source data; React escapes them when rendering.

/** map_scale is "1:24,000" in some rows and "24000" in others. */
export const scaleText = (s: string | number) => (/^1\s*:/.test(String(s)) ? String(s) : `1:${s}`);

export const yearOf = (date: string | null | undefined) => (date ? String(date).slice(0, 4) : '');

/** Links only to http(s): the URLs come from scraped pages. */
export const safeUrl = (url: string | null | undefined): string | null =>
  url && /^https?:\/\//i.test(url) ? url : null;

export const attrText = (v: unknown): string =>
  v == null ? '' : typeof v === 'object' ? JSON.stringify(v) : String(v);

export const plural = (n: number, word: string, many = `${word}s`) =>
  `${n.toLocaleString()} ${n === 1 ? word : many}`;

/** The first zoom a dataset's polygons are drawn at: build_tiles.py's
 *  minzoom_for_scale, from the scale in map_scale or the title. */
export function minzoomFor(d: { map_scale?: string | null; title?: string | null }): number {
  let s: number | null = null;
  for (const t of [d.map_scale, d.title]) {
    const m = /1\s*:\s*(\d[\d,]*)/.exec(t || '');
    if (m) { s = +m[1].replace(/,/g, ''); break; }
  }
  if (s == null && /^\s*\d[\d,]*\s*$/.test(d.map_scale || '')) s = +(d.map_scale as string).replace(/,/g, '');
  if (s == null || !(s >= 1000 && s <= 5e7)) s = 100000;
  return Math.max(0, Math.min(12, Math.round(Math.log2(2.14e8 / s)) - 3));
}
