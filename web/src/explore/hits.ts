import type { Hits } from './style';

/** Highlights units through a style filter on the tiles: (dataset_id,
 *  unit_code in the unit's feature codes). No geometry is fetched. */
export function hitsOf(units: { dataset_id: string; feature_codes: string[] }[]): Hits {
  const hits: Hits = new Map();
  for (const u of units) {
    if (!u.dataset_id || !u.feature_codes.length) continue;
    const codes = hits.get(u.dataset_id) ?? new Set<string>();
    for (const c of u.feature_codes) codes.add(c);
    hits.set(u.dataset_id, codes);
  }
  return hits;
}
