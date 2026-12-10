// The filter of the Maps control (MapsControl.tsx): only one publisher's
// maps, or one of its series, are drawn, and only those of one band of map
// scales. The two narrow each other.
//
// datasets.json gives each map's series as its citation states it, with the
// number: "Scientific Investigations Map SIM-3334", "Open-File Report
// OF-02-03". The series is that without the number, and it belongs to its
// publisher: thirty surveys have an "Open-File Report".

import type { DatasetEntry } from './unitFiles';

/** The publisher whose maps are drawn, the series of its (seriesKey) if only
 *  one is, and the band of scales (SCALE_BANDS). '' is any. */
export interface SeriesFilter { publisher: string; series: string; scale: string }

export const NO_FILTER: SeriesFilter = { publisher: '', series: '', scale: '' };

/** The bands of map scale, most detailed first, each up to a denominator:
 *  7.5-minute quadrangles; 15-minute quadrangles and counties; 30 x 60 and
 *  1 x 2 degree sheets; states and regions. */
export const SCALE_BANDS: { id: string; label: string; upTo: number }[] = [
  { id: '25k', label: '1:25K and larger', upTo: 25_000 },
  { id: '63k', label: '1:25K to 1:63K', upTo: 63_360 },
  { id: '250k', label: '1:63K to 1:250K', upTo: 250_000 },
  { id: 'small', label: 'Smaller than 1:250K', upTo: Infinity },
];

/** The band a map's scale is in, or null where it states none. */
export function scaleBand(d: DatasetEntry): string | null {
  const n = d.scale_denominator;
  if (!n || !(n > 0)) return null;
  return SCALE_BANDS.find((b) => n <= b.upTo)!.id;
}

/** What the list calls maps whose citation names no series. */
export const NO_SERIES = 'No series stated';

// What comes between a series and its number: "v. 18", "Volume 7", "no. 2".
const COUNTER = /^(v|vol|volume|no|number|issue|part)\.?$/i;
// A series' code, which starts its numbers: "SIM-3334", "OF-GM 269", "PR 96".
const CODE = /^[A-Z]{2,}[A-Z-]*$/;

/** A map's series without its number: "Scientific Investigations Map" of
 *  "Scientific Investigations Map SIM-3334". The words up to the first that
 *  holds a digit or is a code in capitals. */
export function seriesName(raw: string | null | undefined): string {
  const words = (raw ?? '').trim().split(/\s+/).filter(Boolean);
  if (!words.length) return NO_SERIES;
  // A programme's sheets, named for their place: "STATEMAP Pulaski County-G".
  if (words.length > 1 && CODE.test(words[0]) && /-[A-Z]{1,2}$/.test(words[words.length - 1])) return words[0];
  let n = words.findIndex((w, i) => /\d/.test(w) || (i > 0 && CODE.test(w.replace(/[,;:]+$/, ''))));
  // Nothing before the number ("24K Surface Geology"): the series as stated.
  if (n === 0) return words.join(' ');
  if (n < 0) n = words.length;
  while (n > 1 && COUNTER.test(words[n - 1])) n--;
  return words.slice(0, n).join(' ').replace(/[,;:]+$/, '');
}

/** One spelling of a series' name: "Open File Report" is "Open-File Report",
 *  and "data release" is "Data Release". */
export const seriesKey = (name: string) => name.toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();

const keyOf = (d: DatasetEntry) => seriesKey(seriesName(d.series));

export interface SeriesFacet { key: string; name: string; count: number }
export interface PublisherFacet { name: string; count: number; series: SeriesFacet[] }

/** Every publisher in the archive by name, each with its series, the one
 *  with the most maps first. Maps without a publisher are in none. */
export function publisherFacets(datasets: Record<string, DatasetEntry>): PublisherFacet[] {
  const publishers = new Map<string, Map<string, Map<string, number>>>();
  for (const d of Object.values(datasets)) {
    if (!d.publisher) continue;
    let series = publishers.get(d.publisher);
    if (!series) publishers.set(d.publisher, series = new Map());
    const name = seriesName(d.series), key = seriesKey(name);
    let spellings = series.get(key);
    if (!spellings) series.set(key, spellings = new Map());
    spellings.set(name, (spellings.get(name) ?? 0) + 1);
  }
  return [...publishers].map(([name, series]) => {
    const list = [...series].map(([key, spellings]): SeriesFacet => ({
      key,
      // The spelling most of its maps use.
      name: [...spellings].sort((a, b) => b[1] - a[1] || a[0].localeCompare(b[0]))[0][0],
      count: [...spellings.values()].reduce((a, b) => a + b, 0),
    })).sort((a, b) => b.count - a.count || a.name.localeCompare(b.name));
    return { name, series: list, count: list.reduce((a, s) => a + s.count, 0) };
  }).sort((a, b) => a.name.localeCompare(b.name));
}

/** The filter as this archive can apply it: a publisher it doesn't have is
 *  no filter, and a series the publisher doesn't have is all of its series.
 *  (The filter is kept for the tab, and a new release may have neither.) */
export function validFilter(facets: PublisherFacet[], f: SeriesFilter): SeriesFilter {
  const scale = SCALE_BANDS.some((b) => b.id === f.scale) ? f.scale : '';
  const p = f.publisher ? facets.find((x) => x.name === f.publisher) : undefined;
  if (!p) return { ...NO_FILTER, scale };
  return { publisher: p.name, series: p.series.some((s) => s.key === f.series) ? f.series : '', scale };
}

const ofSeries = (d: DatasetEntry, f: SeriesFilter) =>
  !f.publisher || (d.publisher === f.publisher && (!f.series || keyOf(d) === f.series));

/** The maps a (valid) filter leaves, or null where it leaves them all. A map
 *  that states no scale is in no band. */
export function filteredIds(datasets: Record<string, DatasetEntry>, f: SeriesFilter): Set<string> | null {
  if (!f.publisher && !f.scale) return null;
  const ids = new Set<string>();
  for (const [id, d] of Object.entries(datasets)) {
    if (ofSeries(d, f) && (!f.scale || scaleBand(d) === f.scale)) ids.add(id);
  }
  return ids;
}

/** How many maps of the filter's publisher and series each band holds. */
export function scaleCounts(datasets: Record<string, DatasetEntry>, f: SeriesFilter): Record<string, number> {
  const counts: Record<string, number> = {};
  for (const d of Object.values(datasets)) {
    const band = ofSeries(d, f) ? scaleBand(d) : null;
    if (band) counts[band] = (counts[band] ?? 0) + 1;
  }
  return counts;
}

/** "Utah Geological Survey: Open-File Report, 1:25K and larger", for the map's card. */
export function filterLabel(facets: PublisherFacet[], f: SeriesFilter): string {
  const s = f.series && facets.find((p) => p.name === f.publisher)?.series.find((x) => x.key === f.series);
  // Mid-sentence: "smaller than 1:250K".
  const scale = SCALE_BANDS.find((b) => b.id === f.scale)?.label.replace(/^S/, 's');
  const publisher = f.publisher && (s ? `${f.publisher}: ${s.name}` : f.publisher);
  return [publisher, scale && (publisher ? scale : `maps at ${scale}`)].filter(Boolean).join(', ');
}
