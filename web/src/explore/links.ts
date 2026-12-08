// Links into Explore that say what to show: a box's report, a search, or a
// saved report. Signing in goes away to the identity provider's pages and
// comes back to one of these, so a box drawn or a search typed before
// signing in runs after. The map's view rides along in the hash (`#map=`,
// MapLibre's own), so the map comes back where it was.
//
// `hash` defaults to the URL's; Explore passes the map's own view, which is
// there even before MapLibre has written it to the URL.

import type { BBox } from '../api/types';

export interface ExploreAsk {
  box?: BBox | null;
  /** The classification filter: '' or missing for any. */
  classification?: string;
  q?: string;
  /** A search that leaves out descriptions read by OCR or an LLM. */
  noMachine?: boolean;
  /** A saved report's id. */
  report?: string;
}

/** Five decimals is about a metre: plenty for a box drawn on screen. */
const coord = (v: number) => String(Number(v.toFixed(5)));

export function exploreLink(ask: ExploreAsk, hash: string = window.location.hash): string {
  const parts: string[] = [];
  if (ask.report) parts.push(`report=${encodeURIComponent(ask.report)}`);
  if (ask.q) parts.push(`q=${encodeURIComponent(ask.q)}`);
  if (ask.box) parts.push(`box=${ask.box.map(coord).join(',')}`);
  if (ask.classification) parts.push(`classification=${encodeURIComponent(ask.classification)}`);
  if (ask.q && ask.noMachine) parts.push('machine=hide');
  return `/explore${parts.length ? `?${parts.join('&')}` : ''}${hash}`;
}

/** A link's `box`, west,south,east,north; null if it isn't a valid one. */
export function parseBox(v: string | null): BBox | null {
  if (!v) return null;
  const n = v.split(',').map((x) => (x.trim() === '' ? NaN : Number(x)));
  if (n.length !== 4 || n.some((x) => !Number.isFinite(x))) return null;
  const [w, s, e, north] = n;
  if (w < -180 || e > 180 || s < -90 || north > 90 || w >= e || s >= north) return null;
  return [w, s, e, north];
}

export interface MapView { zoom: number; center: [lon: number, lat: number] }

/** The view in a URL hash (`#map=zoom/lat/lon`, MapLibre's `hash: 'map'`),
 *  or null. Read once: MapLibre takes it out of the URL when a map is removed. */
export function parseMapView(hash: string): MapView | null {
  const v = new URLSearchParams(hash.replace(/^#/, '')).get('map');
  const [zoom, lat, lon] = (v ?? '').split('/').map((x) => (x === '' ? NaN : Number(x)));
  if (![zoom, lat, lon].every(Number.isFinite)) return null;
  if (zoom < 0 || zoom > 24 || lat < -90 || lat > 90 || lon < -180 || lon > 180) return null;
  return { zoom, center: [lon, lat] };
}

/** A view as that hash, for a link back to it. */
export const viewHash = ({ zoom, center: [lon, lat] }: MapView) =>
  `#map=${Number(zoom.toFixed(2))}/${Number(lat.toFixed(5))}/${Number(lon.toFixed(5))}`;
