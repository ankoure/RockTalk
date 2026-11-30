// The maps the view shows: what the Maps control (MapsControl.tsx) offers to
// hide. They're read from the tiles loaded for the view rather than from
// what's drawn, so a hidden map stays on the list while it's in view.
//
// A map is in the tiles one of two ways (build_tiles.py): its polygons, on
// the `geology` layer from its minzoom, or its outline, on the `datasets`
// layer below it.

import type { FilterSpecification, Map as MapLibreMap, MapGeoJSONFeature } from 'maplibre-gl';

import { GEO_SRC } from './style';

type Geometry = MapGeoJSONFeature['geometry'];

export interface MapInView {
  id: string;
  /** Its polygons are drawn at this zoom. If not, only its outline is. */
  drawn: boolean;
  minzoom: number;
  classification?: string;
  /** From the outline's tile fields. datasets.json has every map's. */
  title?: string;
  map_scale?: string;
}

/** [west, south, east, north] in degrees. */
export type Bounds = [number, number, number, number];

/** What collectInView needs of a querySourceFeatures result. MapLibre gives
 *  each one the tile it came from (`tile`), though its types don't say so. */
export interface SourceFeature {
  properties: Record<string, unknown>;
  tile?: { z: number; x: number; y: number };
  readonly geometry: Geometry;
}

/** A tile's extent. */
export function tileBounds(z: number, x: number, y: number): Bounds {
  const n = 2 ** z;
  const lat = (t: number) => (Math.atan(Math.sinh(Math.PI * (1 - (2 * t) / n))) * 180) / Math.PI;
  return [(x / n) * 360 - 180, lat(y + 1), ((x + 1) / n) * 360 - 180, lat(y)];
}

const inside = (a: Bounds, b: Bounds) => a[0] >= b[0] && a[1] >= b[1] && a[2] <= b[2] && a[3] <= b[3];
const overlaps = (a: Bounds, b: Bounds) => a[0] <= b[2] && a[2] >= b[0] && a[1] <= b[3] && a[3] >= b[1];

/** The view, and its copies a world to the east and west: a view across the
 *  antimeridian runs past ±180, and the tiles don't. */
const copies = (v: Bounds): Bounds[] => [v, [v[0] - 360, v[1], v[2] - 360, v[3]],
                                         [v[0] + 360, v[1], v[2] + 360, v[3]]];

/** A geometry's extent, or null if it has no coordinates. */
export function geometryBounds(g: Geometry): Bounds | null {
  const b: Bounds = [Infinity, Infinity, -Infinity, -Infinity];
  const walk = (c: unknown): void => {
    if (!Array.isArray(c)) return;
    if (typeof c[0] === 'number') {
      const [x, y] = c as number[];
      if (x < b[0]) b[0] = x;
      if (y < b[1]) b[1] = y;
      if (x > b[2]) b[2] = x;
      if (y > b[3]) b[3] = y;
      return;
    }
    for (const p of c) walk(p);
  };
  const coords = (x: Geometry): unknown =>
    (x.type === 'GeometryCollection' ? x.geometries.map(coords) : x.coordinates);
  walk(coords(g));
  return b[0] <= b[2] ? b : null;
}

/** The maps that `polygons` and `outlines` (from querySourceFeatures) put
 *  in `view`. A feature from a tile wholly inside the view counts without
 *  its geometry being read. Only those from the tiles along the view's edges
 *  are measured, and only for maps not already found. */
export function collectInView(polygons: SourceFeature[], outlines: SourceFeature[],
                              view: Bounds): MapInView[] {
  const views = copies(view);
  const found = new Map<string, MapInView>();
  // Per tile: 'in' (wholly inside the view), 'edge', or 'out'.
  const tiles = new Map<string, 'in' | 'edge' | 'out'>();
  const edge: [SourceFeature, boolean][] = [];

  const add = (f: SourceFeature, drawn: boolean) => {
    const p = f.properties;
    const id = String(p.dataset_id);
    const had = found.get(id);
    if (had) {
      // Mid-zoom the view can hold tiles of two zooms: drawn wins.
      had.drawn ||= drawn;
      had.title ??= str(p.title);
      had.map_scale ??= str(p.map_scale);
      return;
    }
    found.set(id, { id, drawn, minzoom: Number(p.minzoom) || 0, classification: str(p.classification),
                    title: str(p.title), map_scale: str(p.map_scale) });
  };

  const consider = (f: SourceFeature, drawn: boolean) => {
    if (f.properties.dataset_id == null) return;
    const t = f.tile;
    let where: 'in' | 'edge' | 'out' = 'edge';
    if (t) {
      const key = `${t.z}/${t.x}/${t.y}`;
      let w = tiles.get(key);
      if (!w) {
        const tb = tileBounds(t.z, t.x, t.y);
        w = views.some((v) => inside(tb, v)) ? 'in' : views.some((v) => overlaps(tb, v)) ? 'edge' : 'out';
        tiles.set(key, w);
      }
      where = w;
    }
    if (where === 'in') add(f, drawn);
    else if (where === 'edge') edge.push([f, drawn]);
  };

  for (const f of polygons) consider(f, true);
  for (const f of outlines) consider(f, false);
  for (const [f, drawn] of edge) {
    const had = found.get(String(f.properties.dataset_id));
    if (had && (had.drawn || !drawn)) continue;
    const b = geometryBounds(f.geometry);
    if (b && views.some((v) => overlaps(b, v))) add(f, drawn);
  }
  return [...found.values()];
}

const str = (v: unknown) => (v == null || v === '' ? undefined : String(v));

/** The maps in the map's view now, of `classification` if one is chosen. */
export function mapsInView(map: MapLibreMap, classification: string): MapInView[] {
  if (!map.getSource(GEO_SRC)) return [];
  const filter: FilterSpecification | undefined = classification
    ? ['==', ['get', 'classification'], classification] : undefined;
  const query = (sourceLayer: string) =>
    map.querySourceFeatures(GEO_SRC, { sourceLayer, filter }) as unknown as SourceFeature[];
  const b = map.getBounds();
  return collectInView(query('geology'), query('datasets'),
                       [b.getWest(), b.getSouth(), b.getEast(), b.getNorth()]);
}

/** The list's order: the drawn maps first, the most detailed on top (as the
 *  map draws them), then those drawn soonest as you zoom in. */
export function sortMaps(maps: MapInView[], titleOf: (m: MapInView) => string): MapInView[] {
  return [...maps].sort((a, b) => Number(b.drawn) - Number(a.drawn)
    || (a.drawn ? b.minzoom - a.minzoom : a.minzoom - b.minzoom)
    || titleOf(a).localeCompare(titleOf(b)));
}
