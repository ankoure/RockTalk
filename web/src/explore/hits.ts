import type { Unit, UnitGroup } from '../api/types';
import type { Hits } from './style';

/** One unit on one map: the codes its polygons carry there. */
export interface Target { dataset_id: string; feature_codes: string[] }

/** Highlights units through a style filter on the tiles: (dataset_id,
 *  unit_code in the unit's feature codes). No geometry is fetched. */
export function hitsOf(units: Target[]): Hits {
  const hits: Hits = new Map();
  for (const u of units) {
    if (!u.dataset_id || !u.feature_codes.length) continue;
    const codes = hits.get(u.dataset_id) ?? new Set<string>();
    for (const c of u.feature_codes) codes.add(c);
    hits.set(u.dataset_id, codes);
  }
  return hits;
}

/** A unit group on every map it's on (#222). */
export function groupTargets(g: UnitGroup): Target[] {
  return g.members.filter((m) => m.has_features)
    .map((m) => ({ dataset_id: m.dataset.id, feature_codes: m.feature_codes }));
}

/** A search hit: its group's maps when it's on several, else its own. */
export function unitTargets(u: Unit): Target[] {
  if (u.group) return groupTargets(u.group);
  return u.has_features ? [{ dataset_id: u.dataset.id, feature_codes: u.feature_codes }] : [];
}

/** Polygons of a search hit, over all its maps; null when no map's codes are indexed. */
export function unitFeatureCount(u: Unit): number | null {
  if (!u.group) return u.feature_count;
  const known = u.group.members.map((m) => m.feature_count).filter((n): n is number => n != null);
  return known.length ? known.reduce((a, b) => a + b, 0) : null;
}

export function mergeHits(a: Hits, b: Hits | undefined): Hits {
  if (!b?.size) return a;
  if (!a.size) return b;
  const out: Hits = new Map([...a].map(([ds, codes]) => [ds, new Set(codes)]));
  for (const [ds, codes] of b) {
    const into = out.get(ds) ?? new Set<string>();
    for (const c of codes) into.add(c);
    out.set(ds, into);
  }
  return out;
}
