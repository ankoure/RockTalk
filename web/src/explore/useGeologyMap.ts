// The MapLibre map, its basemap, and the geology tiles: the current data
// release's archive (tiles.ts).

import 'maplibre-gl/dist/maplibre-gl.css';

import {
  GeolocateControl, Map as MapLibreMap, addProtocol, setWorkerUrl, type GeoJSONSource,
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
import { AuthedSource, TileCookies, releaseTilesPath, statusOf } from './tiles';
import { BASEMAPS, BOX_LAYER, BOX_SRC, L, addGeologyLayers, keepOverlays } from './style';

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
  const basemapRef = useRef(basemap);
  const setBasemapRef = useRef(setBasemap);
  setBasemapRef.current = setBasemap;

  useEffect(() => {
    if (!container.current) return;
    let cancelled = false;
    const m = new MapLibreMap({
      container: container.current,
      style: BASEMAPS[basemapRef.current].style,
      center: [-98, 39],
      zoom: 3,
    });
    const loaded = new Promise<void>((resolve) => m.once('load', () => resolve()));
    m.once('load', () => {
      // Added on load so the first switch always has overlays to carry over.
      m.addControl(new BasemapControl(() => basemapRef.current, (id) => setBasemapRef.current(id)),
                   'top-right');
      // "Where am I": in the field, the polygon under your feet.
      m.addControl(new GeolocateControl({ positionOptions: { enableHighAccuracy: true },
                                          trackUserLocation: true }), 'top-right');
      m.addSource(BOX_SRC, { type: 'geojson', data: { type: 'FeatureCollection', features: [] } });
      m.addLayer({ id: BOX_LAYER, type: 'line', source: BOX_SRC,
                   paint: { 'line-color': '#d33', 'line-width': 2, 'line-dasharray': [2, 2] } });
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
    const cookies = new TileCookies(() => apiFetch(session, apiUrl('/api/session/tiles'),
                                                   { method: 'POST' }));
    (async () => {
      let tilesUrl: string;
      try {
        tilesUrl = window.location.origin
          + await releaseTilesPath(() => apiFetch(session, apiUrl('/api/release')));
      } catch (err) {
        if (cancelled || err instanceof AuthError) return; // signed out: the page goes away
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
        if (err instanceof AuthError) return; // signed out: the page goes away
        console.warn('tile cookies:', err); // the tiles may not need them
      }
      try {
        await archive.getHeader();
      } catch (err) {
        if (cancelled) return;
        const status = statusOf(err);
        if (status === 401) {
          session.expire('The map tiles refused your sign-in: it has expired or isn’t valid. Sign in again.');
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

  return { map, mapReady, layersReady, styleVersion, tiles };
}
