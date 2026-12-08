// "Go to a place": what the field matches, all of it in the browser, so
// nothing typed is sent anywhere. Towns, counties, states and quadrangles
// come from places.json beside the tiles (docs/tile_schema.md); map titles
// from datasets.json; coordinates are read as typed.

import type { BBox } from '../api/types';
import type { DatasetEntry } from './unitFiles';

export type PlaceKind = 'state' | 'town' | 'county' | 'quad' | 'map' | 'point';

export const KIND_LABEL: Record<PlaceKind, string> = {
  state: 'State', town: 'Town', county: 'County', quad: 'Quadrangle', map: 'Map', point: 'Coordinates',
};

/** Somewhere the map can go: a box to fit, or a point and its zoom. */
export interface Place {
  kind: PlaceKind;
  name: string;
  /** The state's USPS code, where the place has one. */
  state?: string;
  box?: BBox;
  lat?: number;
  lon?: number;
  zoom?: number;
  /** A map: its id, and the zoom its polygons are drawn from. */
  datasetId?: string;
  minzoom?: number;
  /** Its scale, or how typed coordinates were read. */
  note?: string;
}

type PointRow = [name: string, state: number, lat: number, lon: number, zoom?: number];
type StateRow = [name: string, state: number, west: number, south: number, east: number, north: number];

/** places.json (rocktalk/publish/build_places.py). */
export interface PlacesFile {
  state_codes: string[];
  states: StateRow[];
  counties: PointRow[];
  towns: PointRow[];
  quads: PointRow[];
}

/** Lower case, no accents, words apart by one space: "Coeur d'Alene" and
 *  "coeur d alene" are the same name. */
export const normalise = (s: string) =>
  s.normalize('NFD').replace(/[̀-ͯ]/g, '').toLowerCase().replace(/[^a-z0-9]+/g, ' ').trim();

// ------------------------------------------------------------ coordinates

const COORD_TOKEN = /[-+]?\d+(?:\.\d+)?|[NSEW]/g;

export interface Coordinates {
  lat: number;
  lon: number;
  /** A longitude typed without a sign or a letter, read as west. */
  assumedWest: boolean;
}

/** Coordinates as people type them: "44.26, -72.58", "44.26 N 72.58 W",
 *  "-72.58 44.26", 44°15'36"N 72°34'48"W, "44 15.6 N, 72 34.8 W". Null for
 *  anything else, so a place's name is never taken for a point. */
export function parseCoordinates(text: string): Coordinates | null {
  const t = text.trim().toUpperCase();
  const tokens = t.match(COORD_TOKEN) ?? [];
  // Numbers, compass letters, and nothing between them but marks and spaces.
  if (t.replace(COORD_TOKEN, '').replace(/[\s,;:°º'’′"”″]/g, '') !== '') return null;
  const isLetter = (x: string) => /^[NSEW]$/.test(x);
  const letters = tokens.filter(isLetter).length;
  type Part = { nums: string[]; hemi: string };
  let parts: Part[];
  if (letters === 0) {
    if (![2, 4, 6].includes(tokens.length)) return null;
    const half = tokens.length / 2;
    parts = [{ nums: tokens.slice(0, half), hemi: '' }, { nums: tokens.slice(half), hemi: '' }];
  } else if (letters === 2) {
    // "N 44.26 W 72.58" or "44.26 N 72.58 W": a letter opens its part or closes it.
    const leading = isLetter(tokens[0] ?? '');
    parts = [];
    let cur: Part = { nums: [], hemi: '' };
    for (const tok of tokens) {
      if (!isLetter(tok)) { cur.nums.push(tok); continue; }
      if (leading) {
        if (cur.hemi) { parts.push(cur); cur = { nums: [], hemi: '' }; }
        cur.hemi = tok;
      } else {
        cur.hemi = tok;
        parts.push(cur);
        cur = { nums: [], hemi: '' };
      }
    }
    if (leading) parts.push(cur);
    else if (cur.nums.length) return null;
  } else {
    return null;
  }
  if (parts.length !== 2) return null;

  const value = ({ nums, hemi }: Part): number | null => {
    if (nums.length < 1 || nums.length > 3) return null;
    const [d, m = 0, s = 0] = nums.map(Number);
    if (m < 0 || s < 0 || m >= 60 || s >= 60) return null;
    const v = Math.abs(d) + m / 60 + s / 3600;
    return nums[0].startsWith('-') || hemi === 'S' || hemi === 'W' ? -v : v;
  };
  const a = value(parts[0]), b = value(parts[1]);
  if (a == null || b == null) return null;

  let lat: number, lon: number;
  const ns = (p: Part) => p.hemi === 'N' || p.hemi === 'S';
  if (letters) {
    if (ns(parts[0]) === ns(parts[1])) return null;   // two latitudes, or two longitudes
    [lat, lon] = ns(parts[0]) ? [a, b] : [b, a];
  } else if (Math.abs(a) > 90 && Math.abs(b) <= 90) {
    [lat, lon] = [b, a];
  } else if (Math.abs(a) <= 90 && Math.abs(b) <= 90 && a < 0 && b > 0) {
    [lat, lon] = [b, a];   // "-72.58, 44.26": in the US, the negative one is the longitude
  } else {
    [lat, lon] = [a, b];
  }
  // The US is west: "44.26, 72.58" means 72.58° W. A typed E is believed.
  const assumedWest = !letters && lon > 0 && lon >= 64 && lat >= 13 && lat <= 72;
  if (assumedWest) lon = -lon;
  if (Math.abs(lat) > 90 || Math.abs(lon) > 180) return null;
  return { lat, lon, assumedWest };
}

const fixed = (v: number) => v.toFixed(5).replace(/\.?0+$/, '');

function pointPlace(c: Coordinates): Place {
  return { kind: 'point', name: `${fixed(c.lat)}, ${fixed(c.lon)}`, lat: c.lat, lon: c.lon,
           note: c.assumedWest ? 'longitude read as west' : undefined };
}

// ------------------------------------------------------------------ names

// States, towns, counties, quadrangles, maps: how equal matches are ordered.
const KIND_ORDER: PlaceKind[] = ['state', 'town', 'county', 'quad', 'map'];
/** Half a 7.5-minute cell, in degrees. */
const QUAD_HALF = 0.0625;

interface Entry { norm: string; place: Place; size: number }

/** 0 for the name itself, 1 where it starts with what was typed, 2 where one
 *  of its words does; -1 for no match. */
function score(norm: string, q: string): number {
  if (norm === q) return 0;
  if (norm.startsWith(q)) return 1;
  return norm.includes(` ${q}`) ? 2 : -1;
}

/** The names of places.json, ready to match. */
export class Gazetteer {
  private readonly entries: Entry[] = [];
  /** A state's code, by its normalised name and by its code. */
  private readonly states = new Map<string, string>();

  constructor(file: PlacesFile) {
    const code = (i: number) => file.state_codes[i];
    for (const [name, st, w, s, e, n] of file.states) {
      this.states.set(normalise(name), code(st));
      this.states.set(code(st).toLowerCase(), code(st));
      this.entries.push({ norm: normalise(name), size: 0,
                          place: { kind: 'state', name, state: code(st), box: [w, s, e, n] } });
    }
    const points = (rows: PointRow[], kind: 'town' | 'county') => {
      for (const [name, st, lat, lon, zoom] of rows) {
        this.entries.push({ norm: normalise(name), size: zoom ?? 12,
                            place: { kind, name, state: code(st), lat, lon, zoom } });
      }
    };
    points(file.towns, 'town');
    points(file.counties, 'county');
    for (const [name, st, lat, lon] of file.quads) {
      this.entries.push({ norm: normalise(name), size: 0,
                          place: { kind: 'quad', name, state: code(st),
                                   box: [lon - QUAD_HALF, lat - QUAD_HALF, lon + QUAD_HALF, lat + QUAD_HALF] } });
    }
  }

  /** "golden co" -> ["golden", "CO"]: a state's name or code typed after a
   *  name narrows it. Null when the words don't end in one. */
  splitState(q: string): [rest: string, state: string] | null {
    const words = q.split(' ');
    for (let n = Math.min(3, words.length - 1); n >= 1; n--) {
      const st = this.states.get(words.slice(-n).join(' '));
      if (st) return [words.slice(0, -n).join(' '), st];
    }
    return null;
  }

  match(q: string, state: string | null, out: Scored[]) {
    for (const e of this.entries) {
      if (state && e.place.state !== state) continue;
      const s = score(e.norm, q);
      if (s >= 0) out.push({ score: s, size: e.size, place: e.place });
    }
  }
}

interface Scored { score: number; size: number; place: Place }

/** A map's title matches where each word typed starts one of its words. */
function matchMaps(datasets: Record<string, DatasetEntry>, q: string, out: Scored[]) {
  const words = q.split(' ');
  for (const [id, d] of Object.entries(datasets)) {
    if (!d.extent || !d.title) continue;
    const title = ` ${normalise(d.title)}`;
    if (!words.every((w) => title.includes(` ${w}`))) continue;
    const quad = d.quadname ? normalise(d.quadname.split(',')[0]) : '';
    out.push({ score: quad === q ? 1 : 3, size: d.scale_denominator ?? 0,
               place: { kind: 'map', name: d.title, box: d.extent, datasetId: id, minzoom: d.minzoom,
                        note: d.source_map_scale } });
  }
}

export interface PlaceResults {
  places: Place[];
  /** More matched than are listed. */
  more: boolean;
}

/** What `text` could mean, best first: coordinates if it is a pair of them,
 *  else names from the gazetteer (null while it loads, or without one) and
 *  the maps' titles. */
export function searchPlaces(text: string, gazetteer: Gazetteer | null,
                             datasets: Record<string, DatasetEntry> | null, limit = 8): PlaceResults {
  const coords = parseCoordinates(text);
  if (coords) return { places: [pointPlace(coords)], more: false };
  const q = normalise(text);
  if (q.length < 2) return { places: [], more: false };
  const found: Scored[] = [];
  gazetteer?.match(q, null, found);
  // "Golden CO": Golden in Colorado, as well as anything named "Golden Co…".
  const split = gazetteer?.splitState(q);
  if (split && split[0].length >= 2) gazetteer?.match(split[0], split[1], found);
  if (datasets) matchMaps(datasets, q, found);
  const order = (p: Place) => KIND_ORDER.indexOf(p.kind);
  found.sort((a, b) => a.score - b.score || order(a.place) - order(b.place)
    || a.size - b.size || a.place.name.length - b.place.name.length
    || a.place.name.localeCompare(b.place.name) || (a.place.state ?? '').localeCompare(b.place.state ?? ''));
  return { places: found.slice(0, limit).map((f) => f.place), more: found.length > limit };
}
