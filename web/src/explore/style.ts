// The map's look: basemaps, polygon colours, and the geology layers drawn
// from the PMTiles archive. Ported from the old /map page (map.html).

import type {
  ExpressionSpecification, FilterSpecification, Map as MapLibreMap, StyleSpecification,
} from 'maplibre-gl';

// ------------------------------------------------------------------ basemaps
// Keyless: OpenFreeMap vector styles, and raster tile services wrapped as
// minimal styles. (CARTO now needs an API key.)
const BG = { id: 'bg', type: 'background' as const, paint: { 'background-color': '#eef0f2' } };
const raster = (tiles: string[], maxzoom: number, attribution: string): StyleSpecification => ({
  version: 8,
  sources: { basemap: { type: 'raster', tiles, tileSize: 256, maxzoom, attribution } },
  layers: [BG, { id: 'basemap', type: 'raster', source: 'basemap' }],
});
const natmap = (svc: string) =>
  [`https://basemap.nationalmap.gov/arcgis/rest/services/${svc}/MapServer/tile/{z}/{y}/{x}`];
const OSM_ATTR = '© <a href="https://www.openstreetmap.org/copyright" target="_blank">OpenStreetMap</a> contributors';
const USGS_ATTR = '<a href="https://www.usgs.gov/programs/national-geospatial-program/national-map" target="_blank">USGS The National Map</a>';

export const BASEMAPS: Record<string, { label: string; style: string | StyleSpecification }> = {
  positron: { label: 'Light', style: 'https://tiles.openfreemap.org/styles/positron' },
  liberty: { label: 'Streets', style: 'https://tiles.openfreemap.org/styles/liberty' },
  osm: { label: 'OpenStreetMap', style: raster(['https://tile.openstreetmap.org/{z}/{x}/{y}.png'], 19, OSM_ATTR) },
  usgs_topo: { label: 'USGS Topo', style: raster(natmap('USGSTopo'), 16, USGS_ATTR) },
  usgs_imagery: { label: 'USGS Imagery', style: raster(natmap('USGSImageryOnly'), 16, USGS_ATTR) },
  usgs_relief: { label: 'USGS Shaded Relief', style: raster(natmap('USGSShadedReliefOnly'), 16, USGS_ATTR) },
  opentopo: {
    label: 'OpenTopoMap',
    style: raster(['https://tile.opentopomap.org/{z}/{x}/{y}.png'], 17,
                  `${OSM_ATTR}, SRTM | © <a href="https://opentopomap.org" target="_blank">OpenTopoMap</a> (CC-BY-SA)`),
  },
  none: { label: 'None', style: { version: 8, sources: {}, layers: [BG] } },
};
export const DEFAULT_BASEMAP = 'positron';

// ------------------------------------------------------------------ colours
export type ColourScheme = 'lithology' | 'age' | 'plain';
export const COLOUR_SCHEMES: ColourScheme[] = ['lithology', 'age', 'plain'];

export const NO_DATA = '#c4c9cf';
export const PLAIN = '#7d97b5';

// Lithology: the GeMS GeoMaterial hierarchy key of the polygon's unit
// (harmonize_units.py, #12). Longest prefix first.
export const LITHOLOGY: [prefix: string, colour: string, name: string][] = [
  ['01.01.01.01', '#ffe08a', 'Sand and gravel'],
  ['01.01.01.02', '#e8d9a5', 'Silt and clay'],
  ['01.01.01.03', '#fff4a6', 'Alluvium'],
  ['01.01.01.04', '#b9dd98', 'Glacial till'],
  ['01.01.01.05', '#f4bb72', 'Ice-contact and outwash'],
  ['01.01.01.06', '#f1e3bd', 'Eolian'],
  ['01.01.01.07', '#a7d2e6', 'Lacustrine'],
  ['01.01.01.08', '#ece4d4', 'Playa'],
  ['01.01.01.09', '#f2d9a6', 'Coastal'],
  ['01.01.01.10', '#b9dbe4', 'Marine'],
  ['01.01.01.11', '#d6b18a', 'Mass movement'],
  ['01.01.04', '#8f7a5a', 'Peat and muck'],
  ['01.01', '#f6edc6', 'Other sediment'],
  ['01.02.02', '#8cc2e8', 'Carbonate rock'],
  ['01.02.03', '#8cc2e8', 'Carbonate rock'],
  ['01.02.01', '#d8ae84', 'Clastic sedimentary rock'],
  ['01.02.07', '#5b5b5b', 'Coal and lignite'],
  ['01', '#cdbb98', 'Other sedimentary'],
  ['02', '#e5a6c7', 'Sedimentary and volcanic'],
  ['03.01', '#ee8c8c', 'Volcanic'],
  ['03.02', '#d9534f', 'Intrusive'],
  ['03', '#e07272', 'Igneous'],
  ['04', '#b58fc8', 'Igneous and metamorphic'],
  ['05.02', '#b3a3d9', 'Metasedimentary'],
  ['05.03', '#8d6db3', 'Metaigneous'],
  ['05', '#9f86c0', 'Metamorphic'],
  ['06.03', '#9a9a9a', 'Made land'],
  ['06.04', '#9cc6ea', 'Water or ice'],
  ['06', '#d7d7d7', 'Other'],
];

// Age: the period of the middle of the unit's age interval, in ICS chart
// colours. [upper bound (Ma), colour, name], youngest first.
export const AGES: [upperMa: number, colour: string, name: string][] = [
  [0.0117, '#feebd2', 'Holocene'],
  [2.58, '#f9f97f', 'Pleistocene'],
  [23.03, '#ffe619', 'Neogene'],
  [66.0, '#fd9a52', 'Paleogene'],
  [145.0, '#7fc64e', 'Cretaceous'],
  [201.4, '#34b2c9', 'Jurassic'],
  [251.9, '#812b92', 'Triassic'],
  [298.9, '#f04028', 'Permian'],
  [358.9, '#67a599', 'Carboniferous'],
  [419.2, '#cb8c37', 'Devonian'],
  [443.8, '#b3e1b6', 'Silurian'],
  [485.4, '#009270', 'Ordovician'],
  [538.8, '#7fa056', 'Cambrian'],
  [2500, '#f73563', 'Proterozoic'],
  [1e9, '#f0047f', 'Archean'],
];

type Expr = ExpressionSpecification;
const HAS_AGE: Expr = ['any', ['has', 'age_min_ma'], ['has', 'age_max_ma']];

export function fillColour(scheme: ColourScheme): string | Expr {
  if (scheme === 'plain') return PLAIN;
  if (scheme === 'age') {
    const lo: Expr = ['coalesce', ['get', 'age_min_ma'], ['get', 'age_max_ma']];
    const hi: Expr = ['coalesce', ['get', 'age_max_ma'], ['get', 'age_min_ma']];
    const step: unknown[] = ['step', ['/', ['+', lo, hi], 2], AGES[0][1]];
    for (let i = 1; i < AGES.length; i++) step.push(AGES[i - 1][0], AGES[i][1]);
    return ['case', HAS_AGE, step as Expr, NO_DATA];
  }
  const key: Expr = ['coalesce', ['get', 'geomaterial_key'], ''];
  const c: unknown[] = ['case'];
  for (const [prefix, colour] of LITHOLOGY) c.push(['==', ['slice', key, 0, prefix.length], prefix], colour);
  c.push(NO_DATA);
  return c as Expr;
}

/** Polygons the scheme has no colour for (units not harmonised yet) are
 *  fainter, so a national map without lithology doesn't veil everything. */
export function baseOpacity(scheme: ColourScheme): number | Expr {
  if (scheme === 'plain') return 0.6;
  const known: Expr = scheme === 'age' ? HAS_AGE : ['has', 'geomaterial_key'];
  return ['case', known, 0.75, 0.3];
}

/** The legend's rows for a scheme, each name once. */
export function legendRows(scheme: ColourScheme): [colour: string, name: string][] {
  if (scheme === 'plain') return [];
  const rows = (scheme === 'age' ? AGES : LITHOLOGY).map(([, c, n]) => [c, n] as [string, string]);
  const seen = new Set<string>();
  return [...rows, [NO_DATA, 'Not harmonised'] as [string, string]]
    .filter(([, n]) => !seen.has(n) && !!seen.add(n));
}

// ------------------------------------------------------------------ layers
export const GEO_SRC = 'geo-src';
export const BOX_SRC = 'bbox-src';
export const BOX_LAYER = 'bbox-layer';
/** The place last gone to ("Go to a place"): a point's marker, or the
 *  outline of a quadrangle, a state or a map. */
export const PLACE_SRC = 'place-src';
export const PLACE_LAYERS = { casing: 'place-casing', line: 'place-line', point: 'place-point' } as const;
/** A white line under the box's, so it shows on dark imagery too. */
export const BOX_CASING = 'bbox-casing';
export const L = {
  outlineFill: 'datasets-fill', outlineLine: 'datasets-line',
  fill: 'geology-fill', line: 'geology-line',
  hitFill: 'hit-fill', hitLine: 'hit-line',
  // A map from the Maps control's list, while the pointer is on its row.
  peekFill: 'peek-fill', peekOutline: 'peek-outline',
} as const;

/** dataset_id -> the unit codes highlighted in it. */
export type Hits = Map<string, Set<string>>;

export interface StyleView {
  scheme: ColourScheme;
  classification: string;
  /** Datasets in the drawn box's report. */
  reportIds: string[];
  hits: Hits;
  /** A unit group (#222) to highlight on every map: the tiles' `unit_group`
   *  of a clicked polygon, so it always matches the archive drawn. */
  group?: number | null;
  /** Maps turned off in the Maps control (MapsControl.tsx). */
  hidden?: readonly string[];
  /** The only maps drawn, where the control's series filter is on (series.ts). */
  only?: readonly string[] | null;
}

export function hitFilter(hits: Hits, group: number | null = null): FilterSpecification {
  const parts: Expr[] = [...hits].map(([ds, codes]): Expr =>
    ['all', ['==', ['get', 'dataset_id'], ds], ['in', ['get', 'unit_code'], ['literal', [...codes]]]]);
  if (group != null) parts.push(['==', ['get', 'unit_group'], group]);
  return parts.length ? ['any', ...parts] : ['boolean', false];
}

/** Leaves out the maps in `hidden`, and all but those in `only` where it is
 *  given. A match, not an `in`: it looks a polygon's map up rather than
 *  reading the whole list. */
export function shownFilter(hidden: readonly string[] = [], only?: readonly string[] | null): FilterSpecification {
  const off = new Set(hidden);
  if (only) {
    const ids = [...new Set(only)].filter((id) => !off.has(id));
    return ids.length ? ['match', ['get', 'dataset_id'], ids, true, false] : ['boolean', false];
  }
  return off.size ? ['match', ['get', 'dataset_id'], [...off], false, true] : ['boolean', true];
}

export function withClass(classification: string, f: FilterSpecification): FilterSpecification {
  return classification ? ['all', ['==', ['get', 'classification'], classification], f as Expr] : f;
}

/** Applies the view to the geology layers; a no-op until they exist. */
export function applyStyle(map: MapLibreMap, view: StyleView) {
  if (!map.getLayer(L.fill)) return;
  const report: Expr = ['in', ['get', 'dataset_id'], ['literal', view.reportIds]];
  const group = view.group ?? null;
  let opacity: number | Expr = baseOpacity(view.scheme);
  if (view.hits.size || group != null) opacity = 0.25;
  else if (view.reportIds.length) opacity = ['case', report, opacity, 0.15];
  map.setPaintProperty(L.fill, 'fill-color', fillColour(view.scheme));
  map.setPaintProperty(L.fill, 'fill-opacity', opacity);
  const shown = shownFilter(view.hidden, view.only);
  const all = withClass(view.classification, shown);
  for (const id of [L.fill, L.line, L.outlineFill, L.outlineLine]) map.setFilter(id, all);
  const hitDatasets: Expr = ['in', ['get', 'dataset_id'], ['literal', [...view.hits.keys()]]];
  map.setPaintProperty(L.outlineLine, 'line-color',
    ['case', hitDatasets, '#e67700', report, '#0066cc', '#4a5a6b']);
  map.setPaintProperty(L.outlineLine, 'line-width', ['case', ['any', hitDatasets, report], 2.2, 1.1]);
  const hit = view.hidden?.length || view.only ? ['all', shown, hitFilter(view.hits, group)] as FilterSpecification
                                  : hitFilter(view.hits, group);
  map.setFilter(L.hitFill, withClass(view.classification, hit));
  map.setFilter(L.hitLine, withClass(view.classification, hit));
}

/** Outlines one map's polygons, or its outline below its minzoom (null: none).
 *  A hidden map shows too: the row says where it is. */
export function peekMap(map: MapLibreMap, datasetId: string | null) {
  if (!map.getLayer(L.peekFill)) return;
  const f: FilterSpecification = datasetId == null ? ['boolean', false] : ['==', ['get', 'dataset_id'], datasetId];
  map.setFilter(L.peekFill, f);
  map.setFilter(L.peekOutline, f);
}

export function addGeologyLayers(map: MapLibreMap, tilesUrl: string) {
  for (const id of Object.values(L)) if (map.getLayer(id)) map.removeLayer(id);
  if (map.getSource(GEO_SRC)) map.removeSource(GEO_SRC);
  map.addSource(GEO_SRC, {
    type: 'vector', url: `pmtiles://${tilesUrl}`,
    attribution: 'Geology: USGS NGMDB and state geological surveys',
  });
  const before = map.getLayer(BOX_CASING) ? BOX_CASING : map.getLayer(BOX_LAYER) ? BOX_LAYER : undefined;
  map.addLayer({ id: L.outlineFill, type: 'fill', source: GEO_SRC, 'source-layer': 'datasets',
                 paint: { 'fill-color': '#4a5a6b', 'fill-opacity': 0.06 } }, before);
  map.addLayer({ id: L.outlineLine, type: 'line', source: GEO_SRC, 'source-layer': 'datasets',
                 paint: { 'line-color': '#4a5a6b', 'line-width': 1.1 } }, before);
  // Where maps overlap, the most detailed (latest minzoom) draws on top.
  map.addLayer({ id: L.fill, type: 'fill', source: GEO_SRC, 'source-layer': 'geology',
                 layout: { 'fill-sort-key': ['get', 'minzoom'] },
                 paint: { 'fill-color': PLAIN, 'fill-opacity': 0.7 } }, before);
  // Unit boundaries, faint at first: they give maps without harmonised
  // units (drawn in one grey) their structure.
  map.addLayer({ id: L.line, type: 'line', source: GEO_SRC, 'source-layer': 'geology', minzoom: 9,
                 layout: { 'line-sort-key': ['get', 'minzoom'] },
                 paint: { 'line-color': '#333', 'line-width': 0.5,
                          'line-opacity': ['interpolate', ['linear'], ['zoom'], 9, 0.1, 12, 0.3] } }, before);
  map.addLayer({ id: L.hitFill, type: 'fill', source: GEO_SRC, 'source-layer': 'geology',
                 filter: ['boolean', false], paint: { 'fill-color': '#e67700', 'fill-opacity': 0.6 } }, before);
  map.addLayer({ id: L.hitLine, type: 'line', source: GEO_SRC, 'source-layer': 'geology',
                 filter: ['boolean', false], paint: { 'line-color': '#a34f00', 'line-width': 1.2 } }, before);
  const peek = { 'fill-color': '#1c7ed6', 'fill-opacity': 0.35, 'fill-outline-color': '#1864ab' };
  map.addLayer({ id: L.peekFill, type: 'fill', source: GEO_SRC, 'source-layer': 'geology',
                 filter: ['boolean', false], paint: peek }, before);
  map.addLayer({ id: L.peekOutline, type: 'fill', source: GEO_SRC, 'source-layer': 'datasets',
                 filter: ['boolean', false], paint: peek }, before);
}

/** setStyle() replaces every source and layer: carry the tiles and the box
 *  overlay, with their current filters and paint, over to the new basemap. */
export function keepOverlays(prev: StyleSpecification | undefined,
                             next: StyleSpecification): StyleSpecification {
  if (!prev) return next;
  const ours = new Set<string>([GEO_SRC, BOX_SRC, PLACE_SRC]);
  const sources = { ...next.sources };
  for (const id of ours) if (prev.sources[id]) sources[id] = prev.sources[id];
  return {
    ...next, sources,
    layers: [...next.layers, ...prev.layers.filter((l) => 'source' in l && ours.has(l.source as string))],
  };
}
