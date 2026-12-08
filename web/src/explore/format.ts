// Small text helpers for what the API returns. Attribute values and
// descriptions come from the source data; React escapes them when rendering.

/** map_scale is "1:24,000" in some rows and "24000" in others. */
/** Why a request failed, to end a sentence: fetch's own "Failed to fetch"
 *  says nothing a reader can act on. */
export const whyText = (e: unknown) => (!navigator.onLine ? 'you appear to be offline'
  : e instanceof TypeError ? 'the server could not be reached'
  : String((e as Error)?.message ?? e).replace(/\.$/, ''));

export const scaleText = (s: string | number) => (/^1\s*:/.test(String(s)) ? String(s) : `1:${s}`);

/** A map's reference in the USGS style, as reports and exports give it
 *  (api/catalog.py, citation): "Authors, Year, Title: Publisher, Series,
 *  scale 1:24,000." Parts it doesn't have are left out. */
export function citationOf(d: { title?: string | null; authors?: string | null; publisher?: string | null;
                                series?: string | null; publication_date?: string | null;
                                map_scale?: string | null }): string {
  const part = (v: string | null | undefined) => String(v ?? '').replace(/\s+/g, ' ').replace(/^[ ,;]+|[ ,;]+$/g, '');
  const date = part(d.publication_date);
  const year = date.match(/\b(1[6-9]\d\d|20\d\d)\b/)?.[1] ?? date;
  const head = [part(d.authors), year, part(d.title).replace(/\.+$/, '')].filter(Boolean);
  const tail = [part(d.publisher), part(d.series)].filter(Boolean);
  const scale = part(d.map_scale);
  if (scale) {
    const n = Number(scale.replace(/^1\s*:/, '').replace(/,/g, ''));
    tail.push(`scale ${Number.isFinite(n) && n > 0 ? `1:${n.toLocaleString('en-US')}` : scale}`);
  }
  const text = (head.join(', ') || 'Untitled map') + (tail.length ? `: ${tail.join(', ')}` : '');
  return `${text.replace(/\.+$/, '')}.`;
}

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
