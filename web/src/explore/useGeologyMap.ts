// The MapLibre map, its basemap, and the geology tiles: the current data
// release's archive (tiles.ts).

import 'maplibre-gl/dist/maplibre-gl.css';

import {
  GeolocateControl, Map as MapLibreMap, NavigationControl, ScaleControl, addProtocol, setWorkerUrl, type GeoJSONSource,
  type IControl, type MapMouseEvent,
} from 'maplibre-gl';
// MapLibre finds its worker next to its own module at run time, which a
// bundle doesn't have: point it at the copy Vite emits.
import workerUrl from 'maplibre-gl/dist/maplibre-gl-worker.mjs?url';
import { PMTiles, Protocol } from 'pmtiles';
import { useEffect, useRef, useState, type RefObject } from 'react';

import { AuthError, apiFetch, apiUrl } from '../api/client';
import type { BBox } from '../api/types';
import type { Session } from '../auth/session';
import { parseMapView } from './links';
import { AuthedSource, TileCookies, releaseInfo, statusOf } from './tiles';
import { BASEMAPS, BOX_CASING, BOX_LAYER, BOX_SRC, PLACE_LAYERS, PLACE_SRC, L, addGeologyLayers, keepOverlays } from './style';

setWorkerUrl(workerUrl);
const protocol = new Protocol();
addProtocol('pmtiles', protocol.tile);

/** The archive's description, written by build_tiles.py. */
export interface TilesInfo { built_at: string; datasets: number; features: number }

export type TilesState =
  | { status: 'loading' }
  /** `url`: the archive's, beside which its static files sit (unitFiles.ts). */
  | { status: 'ready'; info: TilesInfo | null; url: string }
  | { status: 'error'; message: string };

export interface MapHandlers {
  onClick?(e: MapMouseEvent): void;
  /** No pointer cursor while drawing. */
  isDrawing?(): boolean;
}

class BasemapControl implements IControl {
  private el: HTMLDivElement | null = null;
  private readonly current: () => string;
  private readonly onChange: (id: string) => void;

  constructor(current: () => string, onChange: (id: string) => void) {
    this.current = current;
    this.onChange = onChange;
  }

  onAdd() {
    const el = this.el = document.createElement('div');
    el.className = 'maplibregl-ctrl maplibregl-ctrl-group basemap-ctrl';
    const sel = document.createElement('select');
    sel.title = 'Basemap';
    sel.setAttribute('aria-label', 'Basemap');
    for (const [id, b] of Object.entries(BASEMAPS)) sel.add(new Option(b.label, id));
    sel.value = this.current();
    sel.onchange = () => this.onChange(sel.value);
    el.appendChild(sel);
    return el;
  }

  onRemove() {
    this.el?.remove();
  }
}

/** Marks the place gone to (or nothing): the outline of one with an
 *  extent, a dot at one that is a point. */
export function showPlace(map: MapLibreMap, place: { box?: BBox; lat?: number; lon?: number } | null) {
  const src = map.getSource(PLACE_SRC) as GeoJSONSource | undefined;
  if (!src) return;
  const b = place?.box;
  src.setData({
    type: 'FeatureCollection',
    features: b ? [{
      type: 'Feature', properties: {},
      geometry: { type: 'LineString', coordinates: [
        [b[0], b[1]], [b[2], b[1]], [b[2], b[3]], [b[0], b[3]], [b[0], b[1]],
      ] },
    }] : place?.lat != null && place.lon != null ? [{
      type: 'Feature', properties: {}, geometry: { type: 'Point', coordinates: [place.lon, place.lat] },
    }] : [],
  });
}

/** Shows `box` as the dashed outline (or nothing). */
export function showBox(map: MapLibreMap, box: BBox | null) {
  const src = map.getSource(BOX_SRC) as GeoJSONSource | undefined;
  if (!src) return;
  src.setData({
    type: 'FeatureCollection',
    features: box ? [{
      type: 'Feature', properties: {},
      geometry: { type: 'Polygon', coordinates: [[
        [box[0], box[1]], [box[2], box[1]], [box[2], box[3]], [box[0], box[3]], [box[0], box[1]],
      ]] },
    }] : [],
  });
}

/** Fit the box, but zoom in at least far enough to draw the dataset. */
export function zoomTo(map: MapLibreMap, b: readonly number[], minZoom = 0) {
  const cam = map.cameraForBounds([[b[0], b[1]], [b[2], b[3]]], { padding: 40, maxZoom: 14 });
  if (cam) map.easeTo({ center: cam.center, zoom: Math.max(cam.zoom ?? 0, minZoom) });
}

export function useGeologyMap(container: RefObject<HTMLDivElement | null>, session: Session,
                              basemap: string, setBasemap: (id: string) => void,
                              handlers: RefObject<MapHandlers>) {
  const [map, setMap] = useState<MapLibreMap | null>(null);
  // The basemap is loaded and the box overlay exists.
  const [mapReady, setMapReady] = useState(false);
  // The geology layers exist.
  const [layersReady, setLayersReady] = useState(false);
  // Bumped when a new basemap's style has loaded: the layers came over with
  // their last paint, but anything set mid-switch is re-applied.
  const [styleVersion, setStyleVersion] = useState(0);
  const [tiles, setTiles] = useState<TilesState>({ status: 'loading' });
  // The largest box a report takes, in km²: null until the release says, and
  // where it gives none.
  const [boxCapKm2, setBoxCapKm2] = useState<number | null>(null);
  const basemapRef = useRef(basemap);
  // The view in the link the page opened with. Kept here because removing a
  // map takes it out of the URL (as React's development mode does, making
  // the map twice).
  const startView = useRef(parseMapView(window.location.hash));
  const setBasemapRef = useRef(setBasemap);
  setBasemapRef.current = setBasemap;

  useEffect(() => {
    if (!container.current) return;
    let cancelled = false;
    const m = new MapLibreMap({
      container: container.current,
      style: BASEMAPS[basemapRef.current].style,
      center: startView.current?.center ?? [-98, 39],
      zoom: startView.current?.zoom ?? 3,
      // The view in the URL (#map=zoom/lat/lon): kept through signing in
      // (links.ts), and a link to a place can be shared.
      hash: 'map',
    });
    const loaded = new Promise<void>((resolve) => m.once('load', () => resolve()));
    m.once('load', () => {
      // Added on load so the first switch always has overlays to carry over.
      m.addControl(new BasemapControl(() => basemapRef.current, (id) => setBasemapRef.current(id)),
                   'top-right');
      // "Where am I": in the field, the polygon under your feet.
      m.addControl(new GeolocateControl({ positionOptions: { enableHighAccuracy: true },
                                          trackUserLocation: true }), 'top-right');
      // Zoom buttons, for those without a wheel or a pinch, and a scale bar:
      // a 1:24,000 map read at a county's width is read wrongly.
      m.addControl(new NavigationControl({ showCompass: false }), 'top-right');
      m.addControl(new ScaleControl({ unit: 'imperial' }), 'bottom-right');
      m.addSource(BOX_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
      // The box that was asked about: Ink, dashed, over white. Not red, which reads as an error.
      m.addLayer({ id: BOX_CASING, type: 'line', source: BOX_SRC,
                   paint: { 'line-color': '#fff', 'line-width': 4, 'line-opacity': 0.85 } });
      m.addLayer({ id: BOX_LAYER, type: 'line', source: BOX_SRC,
                   paint: { 'line-color': '#1d232a', 'line-width': 2, 'line-dasharray': [2, 2] } });
      // Where "Go to a place" went. Solid and thin, so it isn't taken for
      // the dashed box that was asked about; a dot for a point.
      m.addSource(PLACE_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
      m.addLayer({ id: PLACE_LAYERS.casing, type: 'line', source: PLACE_SRC, filter: ['==', '$type', 'LineString'],
                   paint: { 'line-color': '#fff', 'line-width': 3, 'line-opacity': 0.7 } });
      m.addLayer({ id: PLACE_LAYERS.line, type: 'line', source: PLACE_SRC, filter: ['==', '$type', 'LineString'],
                   paint: { 'line-color': '#1d232a', 'line-width': 1, 'line-opacity': 0.8 } });
      m.addLayer({ id: PLACE_LAYERS.point, type: 'circle', source: PLACE_SRC, filter: ['==', '$type', 'Point'],
                   paint: { 'circle-radius': 5, 'circle-color': '#1d232a', 'circle-stroke-color': '#fff',
                            'circle-stroke-width': 2 } });
      if (!cancelled) setMapReady(true);
    });
    m.on('style.load', () => { if (!cancelled) setStyleVersion((v) => v + 1); });
    m.on('click', (e) => handlers.current?.onClick?.(e));
    m.on('mousemove', (e) => {
      if (handlers.current?.isDrawing?.()) return;
      const layers = [L.fill, L.outlineFill].filter((id) => m.getLayer(id));
      const over = layers.length > 0 && m.queryRenderedFeatures(e.point, { layers }).length > 0;
      m.getCanvas().style.cursor = over ? 'pointer' : '';
    });
    setMap(m);

    // The tiles: the current data release's archive (#192), cookies first
    // where CloudFront wants them (#184), then the archive's header, then the
    // layers once the basemap has loaded. A release's archive never changes,
    // so the map keeps the one it started with until it's reloaded.
    // /api/release and the tiles are public. Signed out there are no cookies
    // to be had, so none are asked for: tiles that want a sign-in (#184's
    // switch, off) say so below.
    const signedIn = session.getState().status === 'signedIn';
    const cookies = new TileCookies(() => (signedIn
      ? apiFetch(session, apiUrl('/api/session/tiles'), { method: 'POST' })
      : Promise.resolve(new Response(null, { status: 204 }))));
    (async () => {
      let tilesUrl: string;
      try {
        const release = await releaseInfo(() => apiFetch(session, apiUrl('/api/release')));
        tilesUrl = window.location.origin + release.tilesPath;
        if (!cancelled) setBoxCapKm2(release.boxCapKm2);
      } catch (err) {
        if (cancelled) return;
        setTiles({ status: 'error',
                   message: `The map tiles could not be found: ${(err as Error).message ?? err}` });
        return;
      }
      if (cancelled) return;
      const archive = new PMTiles(new AuthedSource(tilesUrl, session, cookies));
      protocol.add(archive);
      try {
        await cookies.start();
      } catch (err) {
        // The tiles may not need them; a sign-in that ended is the page's to say.
        if (!(err instanceof AuthError)) console.warn('tile cookies:', err);
      }
      try {
        await archive.getHeader();
      } catch (err) {
        if (cancelled) return;
        const status = statusOf(err);
        if (status === 401) {
          // Explore stays, signed out: the header offers the sign-in.
          if (signedIn) session.expire('The map tiles refused your sign-in: it has expired or isn’t valid.');
          setTiles({ status: 'error', message: signedIn
            ? 'The map tiles refused your sign-in: it has expired or isn’t valid. Sign in again to see them.'
            : 'The map tiles need a sign-in here: sign in to see them.' });
          return;
        }
        // CloudFront answers 403 for an archive that isn't in the bucket: it
        // may read tiles/* but not list it.
        setTiles({ status: 'error', message: status === 404 || status === 403
          ? 'The map tiles haven’t been built yet, or the server can’t read them.'
          : `The map tiles could not be loaded: ${(err as Error).message ?? err}` });
        return;
      }
      let info: TilesInfo | null = null;
      try {
        const meta = await archive.getMetadata() as { description?: string };
        info = JSON.parse(meta.description || 'null');
      } catch {
        // no description: the panel just doesn't show the counts
      }
      await loaded;
      if (cancelled) return;
      addGeologyLayers(m, tilesUrl);
      setTiles({ status: 'ready', info, url: tilesUrl });
      setLayersReady(true);
    })();

    return () => {
      cancelled = true;
      cookies.stop();
      m.remove();
      setMap(null);
      setMapReady(false);
      setLayersReady(false);
    };
  }, [container, session, handlers]);

  // A new basemap: swap the style under the overlays.
  useEffect(() => {
    if (!map || basemap === basemapRef.current) return;
    basemapRef.current = basemap;
    map.setStyle(BASEMAPS[basemap].style, { transformStyle: keepOverlays });
  }, [map, basemap]);

  return { map, mapReady, layersReady, styleVersion, tiles, boxCapKm2 };
}
