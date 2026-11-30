// Explore: the geologic map. Draw a box for the maps in it, search unit
// descriptions, click a polygon for its unit and attributes. A port of the
// old /map page (rocktalk/api/static/map.html) onto the app.
//
// Anyone can look: the tiles, and the static files a click reads, are
// public. A box's report, unit search and what a click asks the API for
// (source attributes, descriptions kept behind the sign-in, #182) need a free
// account; signed out, each asks for one and comes back to the same thing
// after (links.ts).
//
// A box's results can be saved as a report (#185), which runs in the
// background and is kept under Reports. Links in: `?report=<id>` shows a done
// report on the map, `?draw=1` starts drawing a box, `?box=w,s,e,n` (with
// `classification`) runs a box's report and `?q=` a search.
//
// Maps can be turned off (MapsControl.tsx): from the list of the maps in
// view, or from a polygon's popup.

import type { LngLat, MapGeoJSONFeature, MapMouseEvent } from 'maplibre-gl';
import { useCallback, useEffect, useMemo, useRef, useState } from 'react';
import { Link, useNavigate, useSearchParams } from 'react-router';

import { ApiError, AuthError, apiJson, apiUrl } from '../api/client';
import type {
  BBox, FeaturesAt, Report, ReportDataset, ReportJob, ReportUnit, ReportUnitGroup, UnitExtent,
  UnitSearchResults,
} from '../api/types';
import { useSession, useSessionState } from '../auth/AuthProvider';
import { SignInPrompt, useSignIn } from '../auth/SignIn';
import { SMALL_SCREEN, TOUCH, useMediaQuery, useSessionSet, useStoredState } from '../hooks';
import { getReport, getResult } from '../reports/api';
import { boxOf, whenText } from '../reports/format';
import { SaveReport } from '../reports/SaveReport';
import { DESCRIPTION_SOURCES, MACHINE_SOURCES } from './bits';
import { groupTargets, hitsOf, mergeHits, unitTargets } from './hits';
import { startBoxDraw } from './draw';
import { exploreLink, parseBox, parseMapView, viewHash, type ExploreAsk } from './links';
import { minzoomFor } from './format';
import { MapPopup, PopupBody, type FetchAt, type OutlineProps, type PopupContent } from './MapPopup';
import { MapsControl } from './MapsControl';
import { IdlePanel, ReportPanel, UnitsPanel } from './panels';
import {
  BASEMAPS, COLOUR_SCHEMES, DEFAULT_BASEMAP, L, applyStyle, legendRows, type ColourScheme, type Hits,
} from './style';
import { tileItems, UnitFiles, type DatasetEntry } from './unitFiles';
import { showBox, useGeologyMap, zoomTo, type MapHandlers } from './useGeologyMap';

/** The box and filter a report is for. */
interface Asked { box: BBox; classification: string }

/** What the panel asks an account for. */
type SignInNeed = 'report' | 'search' | 'saved' | 'expired';

const SIGN_IN_FOR: Record<SignInNeed, string> = {
  report: 'Sign in to see what the maps in this box hold, and to save it as a report to download. '
    + 'An account is free, and this box runs as soon as you’re back.',
  search: 'Sign in to search the maps’ unit descriptions. An account is free, and this search runs '
    + 'as soon as you’re back.',
  saved: 'Reports are kept in your account. Sign in to see this one.',
  expired: 'Your sign-in has ended. Sign in again to carry on.',
};

type Panel =
  | { kind: 'idle'; note?: string }
  /** `returnTo`: the link back to what was asked, with the map's view then. */
  | { kind: 'signin'; need: SignInNeed; returnTo: () => string }
  | { kind: 'busy'; text: string }
  /** `asked`: a box /report refused (too big, say), which a report job may take. */
  | { kind: 'error'; text: string; asked?: Asked }
  /** `job`: a saved report's result, rather than /report's. */
  | { kind: 'report'; data: Report; activeRow: string | null; asked: Asked; job?: ReportJob }
  | { kind: 'units'; data: UnitSearchResults; active: number | null };

/** `group`, from the clicked polygon's tile, and `groupHits`, from the
 *  answer's first unit, highlight that unit on every map it's on (#222)
 *  while the popup is open. */
interface PopupState {
  id: number; lngLat: LngLat; content: PopupContent; group: number | null; groupHits?: Hits;
}

/** The (sub)set of maps a report's unit group covers, as hits. */
const reportGroupHits = (g: ReportUnitGroup): Hits =>
  hitsOf(g.maps.map((m) => ({ dataset_id: m.dataset_id, feature_codes: m.unit_codes })));

/** How many maps a unit's extent is fetched for when zooming to it. */
const MAX_EXTENTS = 12;

const CLASSIFICATIONS = ['surficial', 'bedrock', 'mixed', 'other'];

const aborted = (e: unknown) => (e as Error)?.name === 'AbortError';

export function ExplorePage() {
  const session = useSession();
  const signedIn = useSessionState().status === 'signedIn';
  // For the map's handlers and the draw callbacks, made before a sign-in ends.
  const signedInRef = useRef(signedIn);
  signedInRef.current = signedIn;
  const { go: goSignIn } = useSignIn();
  const navigate = useNavigate();
  // A view in the link (back from signing in, or shared): the map opens
  // there, so a box in the link needn't be zoomed to.
  const viewFromLink = useRef(parseMapView(window.location.hash) != null);
  const container = useRef<HTMLDivElement>(null);
  const [basemap, setBasemap] = useStoredState<string>('rocktalk.basemap', DEFAULT_BASEMAP, (v) => v in BASEMAPS);
  const [scheme, setScheme] = useStoredState<ColourScheme>(
    'rocktalk.colour', 'lithology', (v) => (COLOUR_SCHEMES as string[]).includes(v));
  const [classification, setClassification] = useState('');
  const [query, setQuery] = useState('');
  const [hideMachine, setHideMachine] = useState(false);
  const [bbox, setBbox] = useState<BBox | null>(null);
  const [drawing, setDrawing] = useState(false);
  const [panel, setPanel] = useState<Panel>({ kind: 'idle' });
  const [reportIds, setReportIds] = useState<string[]>([]);
  const [hits, setHits] = useState<Hits>(() => new Map());
  const [popup, setPopup] = useState<PopupState | null>(null);
  // Maps turned off, for this tab: through a sign-in, but not to the next visit.
  const [hidden, setHidden] = useSessionSet('rocktalk.hiddenMaps');
  const hiddenIds = useMemo(() => [...hidden], [hidden]);
  const small = useMediaQuery(SMALL_SCREEN);
  const touch = useMediaQuery(TOUCH);
  // On a phone the panel sits under the map and starts hidden, so the map
  // has the screen; results show it. It's hidden before the map is made:
  // MapLibre ignores the first size its ResizeObserver reports.
  const [panelOpen, setPanelOpen] = useState(() => !window.matchMedia(SMALL_SCREEN).matches);
  const [optsOpen, setOptsOpen] = useState(false);
  const [searchParams] = useSearchParams();

  const handlers = useRef<MapHandlers>({});
  const { map, mapReady, layersReady, styleVersion, tiles } =
    useGeologyMap(container, session, basemap, setBasemap, handlers);
  const mapRef = useRef(map);
  mapRef.current = map;
  /** A link back to `ask` at the map's view now, for after signing in. */
  const linkBack = (ask: ExploreAsk) => () => {
    const m = mapRef.current;
    const c = m?.getCenter();
    return exploreLink(ask, m && c ? viewHash({ zoom: m.getZoom(), center: [c.lng, c.lat] })
                                   : window.location.hash);
  };
  // The static files beside the archive (docs/tile_schema.md): what a click
  // shows, with no API call. Fetched once the tiles are, so the first click
  // finds them.
  const tilesUrl = tiles.status === 'ready' ? tiles.url : null;
  const unitFiles = useMemo(() => (tilesUrl ? new UnitFiles(tilesUrl) : null), [tilesUrl]);
  // Every map's title, for the Maps control.
  const [datasetIndex, setDatasetIndex] = useState<Record<string, DatasetEntry> | null>(null);
  useEffect(() => {
    let gone = false;
    unitFiles?.datasets().then((d) => { if (!gone) setDatasetIndex(d); }, () => undefined);
    unitFiles?.vocab().catch(() => undefined);
    return () => { gone = true; };
  }, [unitFiles]);

  const stopDrawing = useRef<(() => void) | null>(null);
  const drawingNow = useRef(false);
  const request = useRef<AbortController | null>(null);
  const clickSeq = useRef(0);
  // What the map's event handlers and the draw callbacks read.
  const latest = useRef({ query, classification, hideMachine, bbox, hits });
  latest.current = { query, classification, hideMachine, bbox, hits };

  // The layers follow the view.
  const popupGroup = popup?.group ?? null;
  const popupHits = popup?.groupHits;
  const shownHits = useMemo(() => mergeHits(hits, popupHits), [hits, popupHits]);
  useEffect(() => {
    if (map && layersReady) {
      applyStyle(map, { scheme, classification, reportIds, hits: shownHits, group: popupGroup,
                        hidden: hiddenIds });
    }
  }, [map, layersReady, styleVersion, scheme, classification, reportIds, shownHits, popupGroup, hiddenIds]);

  // The dashed outline follows the box (except mid-drag).
  useEffect(() => {
    if (map && mapReady && !drawingNow.current) showBox(map, bbox);
  }, [map, mapReady, styleVersion, bbox]);

  // Each panel request cancels the one before it.
  const begin = (text: string) => {
    request.current?.abort();
    const ac = new AbortController();
    request.current = ac;
    setPanelOpen(true);
    setPanel({ kind: 'busy', text });
    setPopup(null);
    return ac;
  };
  /** Signed out: say what an account is for, and come back to `returnTo`. */
  const askSignIn = (need: SignInNeed, returnTo: () => string) => {
    request.current?.abort();
    setPanelOpen(true);
    setPopup(null);
    setReportIds([]);
    setHits(new Map());
    setPanel({ kind: 'signin', need, returnTo });
  };
  /** `again`: the link that asks for the same thing, for after signing in again. */
  const failed = (e: unknown, again: () => string) => {
    if (aborted(e)) return;
    // The sign-in ended mid-request, and couldn't be renewed.
    if (e instanceof AuthError) { askSignIn('expired', again); return; }
    setPanel({ kind: 'error', text: (e as Error).message ?? String(e) });
  };

  const runReport = useCallback(async (box: BBox, cls: string) => {
    const again = linkBack({ box, classification: cls });
    if (!signedInRef.current) { askSignIn('report', again); return; }
    const ac = begin('Loading…');
    setHits(new Map());
    try {
      const data = await apiJson<Report>(session, apiUrl('/api/report', {
        minx: box[0], miny: box[1], maxx: box[2], maxy: box[3], classification: cls,
      }), { signal: ac.signal });
      setPanel({ kind: 'report', data, activeRow: null, asked: { box, classification: cls } });
      setReportIds(data.datasets.map((d) => d.id));
    } catch (e) {
      // A 400 is a box /report won't summarise here, most often one over its
      // area cap; a report job has none without polygons.
      if (e instanceof ApiError && !(e instanceof AuthError) && e.status === 400) {
        setPanel({ kind: 'error', text: e.message, asked: { box, classification: cls } });
      } else {
        failed(e, again);
      }
    }
  }, [session]);

  /** A saved report's result on the map: its box, its filter, its maps. */
  const openSaved = useCallback(async (id: string) => {
    const again = linkBack({ report: id });
    if (!signedInRef.current) { askSignIn('saved', again); return; }
    const ac = begin('Loading the report…');
    setHits(new Map());
    try {
      const job = await getReport(session, id, ac.signal);
      if (job.status !== 'done') throw new Error(`That report is ${job.status}, so there's nothing to show yet.`);
      const data = await getResult(session, id, ac.signal);
      const box = boxOf(job.params);
      const cls = job.params.classification ?? '';
      setBbox(box);
      setClassification(cls);
      setQuery('');
      if (map) zoomTo(map, box);
      setPanel({ kind: 'report', data, activeRow: null, asked: { box, classification: cls }, job });
      setReportIds(data.datasets.map((d) => d.id));
    } catch (e) {
      failed(e, again);
    }
  }, [session, map]);

  const runSearch = useCallback(async (q: string, box: BBox | null, noMachine: boolean) => {
    const again = linkBack({ q, box });
    if (!signedInRef.current) { askSignIn('search', again); return; }
    const ac = begin('Searching…');
    setReportIds([]);
    setHits(new Map());
    try {
      const data = await apiJson<UnitSearchResults>(session, apiUrl('/api/units', {
        q, limit: 100, bbox: box?.join(','),
        source: noMachine ? DESCRIPTION_SOURCES.filter((s) => !MACHINE_SOURCES.has(s)) : undefined,
      }), { signal: ac.signal });
      setPanel({ kind: 'units', data, active: null });
      setHits(hitsOf(data.units.flatMap(unitTargets)));
    } catch (e) {
      failed(e, again);
    }
  }, [session]);

  const search = () => {
    const q = query.trim();
    if (q) void runSearch(q, bbox, hideMachine);
    else if (bbox) void runReport(bbox, classification);
  };

  const startDraw = () => {
    if (!map || !mapReady) return;
    setPopup(null);
    setDrawing(true);
    drawingNow.current = true;
    stopDrawing.current = startBoxDraw(map, {
      onDrag: (a, b) => showBox(map, [a.lng, a.lat, b.lng, b.lat]),
      onReset: () => showBox(map, latest.current.bbox),
      onBox: (box) => {
        setBbox(box);
        showBox(map, box);
        const { query: q, classification: cls, hideMachine: noMachine } = latest.current;
        if (q.trim()) void runSearch(q.trim(), box, noMachine);
        else void runReport(box, cls);
      },
      onEnd: () => {
        stopDrawing.current = null;
        setDrawing(false);
        // After this pointerup's click event, which isn't a click on the map.
        setTimeout(() => { drawingNow.current = false; }, 0);
      },
    });
  };

  const toggleDraw = () => {
    if (stopDrawing.current) stopDrawing.current();
    else startDraw();
  };

  // Links in (links.ts), once the map can show them: from the report pages,
  // and back from signing in.
  const reportParam = searchParams.get('report');
  const drawParam = searchParams.get('draw');
  const boxParam = searchParams.get('box');
  const qParam = searchParams.get('q');
  const clsParam = searchParams.get('classification');
  useEffect(() => {
    if (!map || !mapReady || (!reportParam && !drawParam && !boxParam && !qParam)) return;
    // Done with the link; the map's view stays in the hash.
    navigate({ search: '', hash: window.location.hash }, { replace: true });
    if (reportParam) { void openSaved(reportParam); return; }
    if (drawParam) { if (!stopDrawing.current) startDraw(); return; }
    const box = parseBox(boxParam);
    const cls = clsParam && CLASSIFICATIONS.includes(clsParam) ? clsParam : '';
    const q = (qParam ?? '').trim();
    setBbox(box);
    setClassification(cls);
    setQuery(q);
    if (box && !viewFromLink.current) zoomTo(map, box);
    if (q) void runSearch(q, box, hideMachine);
    else if (box) void runReport(box, cls);
    // Not on openSaved, startDraw and the rest (new each render): only when a link arrives.
  }, [map, mapReady, reportParam, drawParam, boxParam, qParam, clsParam]);

  const clear = () => {
    stopDrawing.current?.();
    request.current?.abort();
    setBbox(null);
    setPopup(null);
    setReportIds([]);
    setHits(new Map());
    setPanel({ kind: 'idle' });
  };

  // A unit on several maps lights up on each of them in the box (#222).
  const onRow = (d: ReportDataset, u: ReportUnit, key: string) => {
    if (panel.kind !== 'report') return;
    const on = panel.activeRow !== key;
    setPanel({ ...panel, activeRow: on ? key : null });
    const g = u.group_id != null ? panel.data.unit_groups?.find((x) => x.group_id === u.group_id) : undefined;
    setHits(!on ? new Map() : g ? reportGroupHits(g) : hitsOf([{ dataset_id: d.id, feature_codes: [u.unit_code] }]));
    if (on && map && map.getZoom() < minzoomFor(d)) map.easeTo({ center: map.getCenter(), zoom: minzoomFor(d) });
  };

  const onGroup = (g: ReportUnitGroup, key: string) => {
    if (panel.kind !== 'report') return;
    const on = panel.activeRow !== key;
    setPanel({ ...panel, activeRow: on ? key : null });
    setHits(on ? reportGroupHits(g) : new Map());
  };

  // One unit: highlight it alone, on every map it's on, and zoom to its
  // polygons' extent there.
  const focusUnit = async (i: number) => {
    if (panel.kind !== 'units') return;
    const u = panel.data.units[i];
    setPanel({ ...panel, active: i });
    setPopup(null);
    const targets = unitTargets(u);
    setHits(hitsOf(targets));
    if (!targets.length || !map) return;
    const ids = u.group
      ? u.group.members.filter((m) => m.has_features && m.unit_id).map((m) => m.unit_id as string)
      : [u.id];
    const exts = await Promise.all(ids.slice(0, MAX_EXTENTS).map((id) =>
      apiJson<UnitExtent>(session, apiUrl(`/api/units/${encodeURIComponent(id)}/extent`))
        .catch(() => null)));   // no zoom to that map; the highlight still shows
    const boxes = exts.map((e) => e?.bbox).filter((b): b is BBox => !!b);
    if (!boxes.length) return;
    const all: BBox = [Math.min(...boxes.map((b) => b[0])), Math.min(...boxes.map((b) => b[1])),
                       Math.max(...boxes.map((b) => b[2])), Math.max(...boxes.map((b) => b[3]))];
    zoomTo(map, all, minzoomFor(u.dataset));
  };

  // Clicking shows the unit of each map drawn under the point, top layer
  // first (a quad on a county atlas): from the tiles and their static files
  // where the archive has them, and the API asked only for the source
  // attributes. An archive built before the files: the API's features.
  handlers.current.isDrawing = () => drawingNow.current;
  handlers.current.onClick = async (e: MapMouseEvent) => {
    if (drawingNow.current || !map || !map.getLayer(L.fill)) return;
    const rendered: MapGeoJSONFeature[] = map.queryRenderedFeatures(e.point, {
      layers: [L.hitFill, L.fill, L.outlineFill] });
    const polys = rendered.filter((f) => f.layer.id !== L.outlineFill);
    const ids = [...new Set(polys.map((f) => String(f.properties.dataset_id)))];
    // The top polygon's unit, on every map of its group (#222).
    const top = polys[0]?.properties.unit_group;
    const group = top == null || top === '' ? null : Number(top);
    const seq = ++clickSeq.current;
    const lngLat = e.lngLat;
    if (!ids.length) {
      const seen = new Set<string>();
      const outlines = rendered.filter((f) => f.layer.id === L.outlineFill)
        .map((f) => f.properties as OutlineProps)
        .filter((p) => !seen.has(p.dataset_id) && !!seen.add(p.dataset_id));
      setPopup(outlines.length
        ? { id: seq, lngLat, content: { kind: 'outlines', items: outlines }, group: null } : null);
      return;
    }
    setPopup({ id: seq, lngLat, content: { kind: 'loading' }, group });
    // Signed out, what only the API has asks for an account instead.
    const signIn = signedInRef.current ? undefined : () => goSignIn('signIn', linkBack({})());
    const at = (datasetIds: string[]) => apiJson<FeaturesAt>(session, apiUrl('/api/features/at', {
      lon: lngLat.lng.toFixed(6), lat: lngLat.lat.toFixed(6),
      // 3 pixels: the tiles are simplified, so a click near an edge can
      // miss the real polygon.
      tolerance: Math.min(0.01, (3 * 360) / (512 * 2 ** map.getZoom())).toPrecision(3),
      dataset_id: datasetIds,
    }));
    if (unitFiles) {
      try {
        const items = await tileItems(unitFiles, polys);
        if (items) {
          const [datasets, vocab] = await Promise.all([unitFiles.datasets(), unitFiles.vocab()]);
          const fetchAt: FetchAt = async (id) => {
            const data = await at([id]);
            return data.features.find((f) => f.dataset.id === id) ?? null;
          };
          if (seq === clickSeq.current) {
            setPopup({ id: seq, lngLat, group,
                       content: { kind: 'tile', items, datasets: datasets ?? {}, vocab, fetchAt, signIn } });
          }
          return;
        }
      } catch (err) {
        console.warn('unit files:', err); // the API answers instead
      }
    }
    if (signIn) {
      setPopup({ id: seq, lngLat, content: { kind: 'signin', signIn }, group });
      return;
    }
    try {
      const data = await at(ids);
      // Tiles built before groups have no unit_group: the answer's codes do it.
      const g = data.features[0]?.unit?.group;
      if (seq === clickSeq.current) {
        setPopup({ id: seq, lngLat, content: { kind: 'features', data }, group,
                   groupHits: g ? hitsOf(groupTargets(g)) : undefined });
      }
    } catch (err) {
      if (seq !== clickSeq.current) return;
      if (err instanceof AuthError) { setPopup(null); return; }
      setPopup({ id: seq, lngLat, content: { kind: 'error', message: (err as Error).message }, group });
    }
  };

  const isHit = (ds: string, code: string | null) => !!code && !!shownHits.get(ds)?.has(code);
  const legend = legendRows(scheme);

  let body;
  switch (panel.kind) {
    case 'idle':
      body = <IdlePanel tiles={tiles} note={panel.note} signedIn={signedIn} prompt={!signedIn && (
        <SignInPrompt className="spaced">
          A free account lets you draw a box for a report of the maps in it, search unit
          descriptions, and keep reports to download.
        </SignInPrompt>
      )} />;
      break;
    case 'signin':
      body = <SignInPrompt returnTo={panel.returnTo}>{SIGN_IN_FOR[panel.need]}</SignInPrompt>;
      break;
    case 'busy': body = <div className="empty">{panel.text}</div>; break;
    case 'error':
      body = <>
        <div className="empty spaced-below">Error: {panel.text}</div>
        {panel.asked && (
          <SaveReport key={askedKey(panel.asked)} box={panel.asked.box} classification={panel.asked.classification}
                      note="Or save it as a report: without polygons, reports take a box of any size. It runs in the background and is kept under Reports." />
        )}
      </>;
      break;
    case 'report':
      body = <>
        {panel.job
          ? <SavedHeader job={panel.job} />
          : <SaveReport key={askedKey(panel.asked)} box={panel.asked.box} classification={panel.asked.classification} />}
        <ReportPanel data={panel.data} activeRow={panel.activeRow} onRow={onRow} onGroup={onGroup}
                     onZoom={(d) => map && zoomTo(map, d.extent, minzoomFor(d))} />
      </>;
      break;
    case 'units':
      body = <UnitsPanel data={panel.data} active={panel.active} onFocus={(i) => void focusUnit(i)} />;
      break;
  }

  return (
    <div className={`explore${panelOpen ? '' : ' panel-closed'}`}>
      <div className="mapwrap">
        <div className={`toolbar${optsOpen ? ' opts-open' : ''}`}>
          <div className="tb-row tb-actions">
            <button type="button" aria-pressed={drawing} onClick={toggleDraw}>
              {drawing ? 'Cancel' : 'Draw box'}
            </button>
            <button type="button" onClick={clear}>Clear</button>
            <button type="button" className="opts-toggle" aria-expanded={optsOpen}
                    onClick={() => setOptsOpen(!optsOpen)}>Options</button>
            <span className="tb-opts">
              <select title="Only maps of this kind" aria-label="Classification" value={classification}
                      onChange={(e) => {
                        setClassification(e.target.value);
                        if (bbox && !query.trim()) void runReport(bbox, e.target.value);
                      }}>
                <option value="">any classification</option>
                {CLASSIFICATIONS.map((c) => <option key={c} value={c}>{c}</option>)}
              </select>
              <select title="Colour the polygons by" aria-label="Colour by" value={scheme}
                      onChange={(e) => setScheme(e.target.value as ColourScheme)}>
                <option value="lithology">colour: lithology</option>
                <option value="age">colour: age</option>
                <option value="plain">colour: none</option>
              </select>
            </span>
          </div>
          <form className="tb-row tb-search" role="search"
                onSubmit={(e) => {
                  e.preventDefault();
                  if (touch) (document.activeElement as HTMLElement | null)?.blur(); // put the keyboard away
                  search();
                }}>
            <input type="search" enterKeyHint="search" aria-label="Search unit descriptions" value={query}
                   placeholder='Search units: loess, "varved clay", lahar -debris'
                   onChange={(e) => setQuery(e.target.value)} />
            <button type="submit">Search</button>
            <span className="tb-opts">
              <label className="opt" title="Hide descriptions extracted by OCR or an LLM">
                <input type="checkbox" checked={hideMachine} onChange={(e) => {
                  setHideMachine(e.target.checked);
                  if (query.trim()) void runSearch(query.trim(), bbox, e.target.checked);
                }} /> hide OCR/LLM
              </label>
            </span>
          </form>
        </div>
        {legend.length > 0 && (
          <details className="legend">
            <summary>Legend</summary>
            <div className="rows">{legend.map(([c, n]) => (
              <div className="row" key={n}><span className="sw" style={{ background: c }} />{n}</div>
            ))}</div>
          </details>
        )}
        {drawing && (
          <div className="draw-hint">
            {touch ? 'Drag across the map to draw a box' : 'Drag across the map to draw a box · Esc cancels'}
          </div>
        )}
        <div className="map" ref={container} />
        <MapsControl map={map} ready={layersReady} classification={classification} datasets={datasetIndex}
                     hidden={hidden} setHidden={setHidden} />
        {map && popup && (
          <MapPopup key={popup.id} map={map} lngLat={popup.lngLat} fitKey={popup.content}
                    onClose={() => setPopup(null)}>
            <PopupBody content={popup.content} isHit={isHit} onZoomIn={(z) => {
              map.easeTo({ center: popup.lngLat, zoom: Math.max(map.getZoom(), z) });
              setPopup(null);
            }} onOff={(id) => {
              setHidden(new Set([...hidden, id]));
              setPopup(null);
            }} />
          </MapPopup>
        )}
      </div>
      {small && (
        <button type="button" className="panel-toggle" aria-expanded={panelOpen} aria-controls="panel"
                onClick={() => setPanelOpen(!panelOpen)}>
          {panelOpen ? 'Hide results ▾' : 'Show results ▴'}
        </button>
      )}
      <div className="panel" id="panel">{body}</div>
    </div>
  );
}

const askedKey = (a: Asked) => `${a.box.join(',')}|${a.classification}`;

/** Above a saved report's result: which report it is. */
function SavedHeader({ job }: { job: ReportJob }) {
  return (
    <div className="save-report">
      <div className="save-row">
        <b>Saved report</b>
        <span className="meta">from {whenText(job.created_at)}</span>
        <Link to={`/reports/${job.id}`}>Details</Link>
      </div>
    </div>
  );
}
