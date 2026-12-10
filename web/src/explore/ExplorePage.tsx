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
// view, or from a polygon's popup. The same control narrows the map to one
// publisher's maps, one of its series, or one band of map scales (series.ts).

import type { LngLat, MapGeoJSONFeature, MapMouseEvent } from 'maplibre-gl';
import { useCallback, useEffect, useLayoutEffect, useMemo, useRef, useState, type ReactNode } from 'react';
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
import { areaText, bboxAreaKm2, boxOf, whenText } from '../reports/format';
import { SaveReport } from '../reports/SaveReport';
import { CopyButton, DESCRIPTION_SOURCES, MACHINE_SOURCES } from './bits';
import { groupTargets, hitsOf, mergeHits, unitTargets } from './hits';
import { startBoxDraw } from './draw';
import { exploreLink, parseBox, parseMapView, viewHash, type ExploreAsk } from './links';
import { minzoomFor, plural, whyText } from './format';
import { PlaceSearch } from './PlaceSearch';
import type { Place } from './places';
import { MapPopup, PopupBody, type FetchAt, type OutlineProps, type PopupContent } from './MapPopup';
import { MapsControl } from './MapsControl';
import { IdlePanel, ReportPanel, UnitsPanel } from './panels';
import { NO_FILTER, filterLabel, filteredIds, publisherFacets, validFilter, type SeriesFilter } from './series';
import {
  BASEMAPS, COLOUR_SCHEMES, DEFAULT_BASEMAP, L, applyStyle, legendRows, type ColourScheme, type Hits,
} from './style';
import { tileItems, UnitFiles, type DatasetEntry } from './unitFiles';
import { showBox, showPlace, useGeologyMap, zoomTo, type MapHandlers } from './useGeologyMap';

// The map size from which the legend starts open: smaller, and it would
// cover too much of the sheet.
const LEGEND_MIN_W = 560, LEGEND_MIN_H = 440;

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
  /** `retry`: asks again, where that could work. */
  | { kind: 'error'; text: string; asked?: Asked; retry?: () => void; signInTo?: () => string }
  /** `job`: a saved report's result, rather than /report's. */
  | { kind: 'report'; data: Report; activeRow: string | null; asked: Asked; job?: ReportJob }
  /** `fetched`: how many matches the API sent, before the classification was applied. */
  | { kind: 'units'; data: UnitSearchResults; active: number | null; fetched: number };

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

/** What a link asks for, to tell a link that has arrived from the page's own. */
const askKey = (p: URLSearchParams) =>
  ['report', 'q', 'box', 'classification', 'machine'].map((k) => p.get(k) ?? '').join('|');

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
  // The place last gone to: marked on the map until Clear or the next one.
  const [place, setPlace] = useState<Place | null>(null);
  // The place's extent is the box (its "Use it as the box"): the box's line
  // stands for both, and the offer is made again if the box is taken away.
  const placeIsBox = !!place?.box && !!bbox && place.box.every((v, i) => Math.abs(v - bbox[i]) < 1e-9);
  const [panel, setPanel] = useState<Panel>({ kind: 'idle' });
  // What the panel was asked for: the words searched, the box, the filter.
  // The scope line shows it, and the address carries it (links.ts), so a
  // result can be reloaded and shared.
  const [ask, setAsk] = useState<ExploreAsk | null>(null);
  const urlAsk = useRef<string | null>(null);
  const show = (a: ExploreAsk | null) => {
    setAsk(a);
    const search = exploreLink(a ?? {}, '').slice('/explore'.length);
    urlAsk.current = askKey(new URLSearchParams(search));
    navigate({ search, hash: window.location.hash }, { replace: true });
  };
  const [reportIds, setReportIds] = useState<string[]>([]);
  const [hits, setHits] = useState<Hits>(() => new Map());
  const [popup, setPopup] = useState<PopupState | null>(null);
  // Maps turned off, for this tab: through a sign-in, but not to the next visit.
  const [hidden, setHidden] = useSessionSet('rocktalk.hiddenMaps');
  const hiddenIds = useMemo(() => [...hidden], [hidden]);
  const small = useMediaQuery(SMALL_SCREEN);
  const touch = useMediaQuery(TOUCH);
  // The legend opens where the map has room for it, by the map's own size:
  // beside the panel, or zoomed in, a map can be small in a wide window. Once
  // opened or closed by hand, it stays as it was left.
  const [mapRoomy, setMapRoomy] = useState(true);
  const [legendChosen, setLegendChosen] = useState<boolean | null>(null);
  const legendOpen = legendChosen ?? mapRoomy;
  useEffect(() => {
    const el = container.current;
    if (!el || typeof ResizeObserver === 'undefined') return;
    const measure = () => setMapRoomy(el.clientWidth >= LEGEND_MIN_W && el.clientHeight >= LEGEND_MIN_H);
    measure();
    const ro = new ResizeObserver(measure);
    ro.observe(el);
    return () => ro.disconnect();
  }, []);
  // On a phone the panel sits under the map and starts hidden, so the map
  // has the screen; results show it. It's hidden before the map is made:
  // MapLibre ignores the first size its ResizeObserver reports.
  const [panelOpen, setPanelOpen] = useState(() => !window.matchMedia(SMALL_SCREEN).matches);
  const [optsOpen, setOptsOpen] = useState(false);
  const [searchParams] = useSearchParams();

  const handlers = useRef<MapHandlers>({});
  const { map, mapReady, layersReady, styleVersion, tiles, boxCapKm2 } =
    useGeologyMap(container, session, basemap, setBasemap, handlers);
  const boxCap = useRef(boxCapKm2);
  boxCap.current = boxCapKm2;
  // The area of the box being dragged, written straight into the draw hint:
  // it changes with every move of the pointer.
  const dragArea = useRef<HTMLSpanElement>(null);
  const showDragArea = (box: BBox | null) => {
    if (!dragArea.current) return;
    const area = box && bboxAreaKm2(box);
    // The limit is on listing a box's maps: a search in a box has none.
    const cap = latest.current.query.trim() ? null : boxCap.current;
    dragArea.current.textContent = !area ? ''
      : ` · ${areaText(area)}${cap && area > cap ? `, too large to list here (over ${areaText(cap)})` : ''}`;
  };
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

  // The series filter: which maps are drawn at all. For this tab, like the
  // maps turned off, and applied once datasets.json says which maps it means.
  const [filterPublisher, setFilterPublisher] = useStoredState<string>('rocktalk.mapPublisher', '', () => true, 'session');
  const [filterSeries, setFilterSeries] = useStoredState<string>('rocktalk.mapSeries', '', () => true, 'session');
  const facets = useMemo(() => (datasetIndex ? publisherFacets(datasetIndex) : []), [datasetIndex]);
  const [filterScale, setFilterScale] = useStoredState<string>('rocktalk.mapScale', '', () => true, 'session');
  const seriesFilter = useMemo(
    () => validFilter(facets, { publisher: filterPublisher, series: filterSeries, scale: filterScale }),
    [facets, filterPublisher, filterSeries, filterScale]);
  const only = useMemo(() => (datasetIndex ? filteredIds(datasetIndex, seriesFilter) : null),
                       [datasetIndex, seriesFilter]);
  const onlyIds = useMemo(() => (only ? [...only] : null), [only]);
  const seriesLabel = filterLabel(facets, seriesFilter);
  const setSeriesFilter = (f: SeriesFilter) => {
    setFilterPublisher(f.publisher); setFilterSeries(f.series); setFilterScale(f.scale);
  };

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
                        hidden: hiddenIds, only: onlyIds });
    }
  }, [map, layersReady, styleVersion, scheme, classification, reportIds, shownHits, popupGroup, hiddenIds, onlyIds]);

  // The dashed outline follows the box (except mid-drag).
  useEffect(() => {
    if (map && mapReady && !drawingNow.current) showBox(map, bbox);
  }, [map, mapReady, styleVersion, bbox]);

  // So does the place's mark.
  useEffect(() => {
    if (map && mapReady) showPlace(map, placeIsBox ? null : place);
  }, [map, mapReady, styleVersion, place, placeIsBox]);

  // On a phone, a popup needs the map's height: the panel under it folds
  // away when one opens, and "Show results" brings it back. Not for a popup
  // of a line or two (bare map, one map's outline): a stray tap would
  // hide the results for nothing.
  const popupId = popup?.id;
  const popupKind = popup?.content.kind;
  const popupSmall = popupKind === 'nothing'
    || (popup?.content.kind === 'outlines' && popup.content.items.length === 1);
  useEffect(() => {
    if (popupId != null && !popupSmall && window.matchMedia(SMALL_SCREEN).matches) setPanelOpen(false);
    // popupKind: a popup that grows from "loading" keeps its id.
  }, [popupId, popupKind, popupSmall]);
  // Results have arrived: on a phone the filters fold back behind "Options",
  // so the map keeps its room over the list.
  const listed = panel.kind === 'units' || panel.kind === 'report';
  useEffect(() => { if (listed) setOptsOpen(false); }, [listed]);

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
  /** `again`: the link that asks for the same thing, for after signing in
   *  again. `what` was being done ("load the maps in this box"), and `retry`
   *  does it again. */
  const failed = (e: unknown, again: () => string, what: string, retry: () => void) => {
    if (aborted(e)) return;
    // The sign-in ended mid-request, and couldn't be renewed.
    if (e instanceof AuthError) { askSignIn('expired', again); return; }
    setPanel({ kind: 'error', text: `Couldn’t ${what}: ${whyText(e)}.`, retry });
  };

  const runReport = useCallback(async (box: BBox, cls: string) => {
    const again = linkBack({ box, classification: cls });
    show({ box, classification: cls });
    // A box the API would refuse is said to be too large here, before anyone
    // is asked to sign in for it.
    const area = bboxAreaKm2(box), cap = boxCap.current;
    if (cap && area > cap) {
      request.current?.abort();
      setPanelOpen(true);
      setPopup(null);
      setReportIds([]);
      setHits(new Map());
      setPanel({ kind: 'error',
                 text: `This box is ${areaText(area)}, too large to list here (over ${areaText(cap)}). `
                   + 'Draw a smaller box, or zoom in and use the view.',
                 asked: signedInRef.current ? { box, classification: cls } : undefined,
                 // Signed out, the way on needs an account: say so, and come back to this box.
                 signInTo: signedInRef.current ? undefined : linkBack({ box, classification: cls }) });
      return;
    }
    if (!signedInRef.current) { askSignIn('report', again); return; }
    const ac = begin('Loading the maps in this box…');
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
        setPanel({ kind: 'error', text: `This box can’t be summarised here: ${whyText(e)}.`,
                   asked: { box, classification: cls } });
      } else {
        failed(e, again, 'load the maps in this box', () => void runReport(box, cls));
      }
    }
  }, [session]);

  /** A saved report's result on the map: its box, its filter, its maps. */
  const openSaved = useCallback(async (id: string) => {
    const again = linkBack({ report: id });
    show({ report: id });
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
      setAsk({ report: id, box, classification: cls });
      setPanel({ kind: 'report', data, activeRow: null, asked: { box, classification: cls }, job });
      setReportIds(data.datasets.map((d) => d.id));
    } catch (e) {
      failed(e, again, 'open the saved report', () => void openSaved(id));
    }
  }, [session, map]);

  const runSearch = useCallback(async (q: string, box: BBox | null, noMachine: boolean, cls: string) => {
    const again = linkBack({ q, box, classification: cls, noMachine });
    show({ q, box, classification: cls, noMachine });
    if (!signedInRef.current) { askSignIn('search', again); return; }
    const ac = begin('Searching…');
    setReportIds([]);
    setHits(new Map());
    try {
      const data = await apiJson<UnitSearchResults>(session, apiUrl('/api/units', {
        q, limit: 100, bbox: box?.join(','),
        source: noMachine ? DESCRIPTION_SOURCES.filter((s) => !MACHINE_SOURCES.has(s)) : undefined,
      }), { signal: ac.signal });
      // The search has no classification filter, and the map shows only that
      // kind: the list keeps to it too, so the two agree.
      const units = cls ? data.units.filter((u) => u.dataset.classification === cls) : data.units;
      setPanel({ kind: 'units', data: { ...data, units }, active: null, fetched: data.units.length });
      setHits(hitsOf(units.flatMap(unitTargets)));
    } catch (e) {
      failed(e, again, 'search the unit descriptions', () => void runSearch(q, box, noMachine, cls));
    }
  }, [session]);

  const search = () => {
    const q = query.trim();
    if (q) void runSearch(q, bbox, hideMachine, classification);
    else if (bbox) void runReport(bbox, classification);
    else {
      // Nothing to search for and no box: say so, where results would be,
      // and what was asked before goes (its scope, its highlights).
      unask();
      setPanelOpen(true);
      setPanel({ kind: 'idle', note: 'Type a word to search unit descriptions, or draw a box to list its maps.' });
    }
  };

  /** A box, drawn or taken from the view: its search if words are typed, else its report. */
  const boxChosen = (box: BBox) => {
    setBbox(box);
    if (map) showBox(map, box);
    const { query: q, classification: cls, hideMachine: noMachine } = latest.current;
    if (q.trim()) void runSearch(q.trim(), box, noMachine, cls);
    else void runReport(box, cls);
  };

  /** The map's view as the box: a box without a drag, for the keyboard. */
  const boxFromView = () => {
    if (!map || !mapReady) return;
    stopDrawing.current?.();
    const b = map.getBounds();
    boxChosen([Math.max(-180, b.getWest()), Math.max(-90, b.getSouth()),
               Math.min(180, b.getEast()), Math.min(90, b.getNorth())]);
  };

  // The view's area, while it is too large to list: said beside
  // "Use view as box" before the click, not only after it.
  const [viewOver, setViewOver] = useState(false);
  useEffect(() => {
    if (!map || !mapReady || !boxCapKm2) { setViewOver(false); return; }
    const check = () => {
      const b = map.getBounds();
      setViewOver(bboxAreaKm2([Math.max(-180, b.getWest()), Math.max(-90, b.getSouth()),
                               Math.min(180, b.getEast()), Math.min(90, b.getNorth())]) > boxCapKm2);
    };
    check();
    map.on('moveend', check);
    return () => { map.off('moveend', check); };
  }, [map, mapReady, boxCapKm2]);

  const startDraw = () => {
    if (!map || !mapReady) return;
    setPopup(null);
    setDrawing(true);
    drawingNow.current = true;
    stopDrawing.current = startBoxDraw(map, {
      onDrag: (a, b) => {
        showBox(map, [a.lng, a.lat, b.lng, b.lat]);
        showDragArea([Math.min(a.lng, b.lng), Math.min(a.lat, b.lat), Math.max(a.lng, b.lng), Math.max(a.lat, b.lat)]);
      },
      onReset: () => { showBox(map, latest.current.bbox); showDragArea(null); },
      onBox: boxChosen,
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
  const machineParam = searchParams.get('machine');
  useEffect(() => {
    if (!map || !mapReady) return;
    if (drawParam) {
      // Done with the link; the map's view stays in the hash.
      navigate({ search: '', hash: window.location.hash }, { replace: true });
      if (!stopDrawing.current) startDraw();
      return;
    }
    // The page's own address, written by show(), isn't a link arriving.
    if ((!reportParam && !boxParam && !qParam) || askKey(searchParams) === urlAsk.current) return;
    if (reportParam) { void openSaved(reportParam); return; }
    const box = parseBox(boxParam);
    const cls = clsParam && CLASSIFICATIONS.includes(clsParam) ? clsParam : '';
    const q = (qParam ?? '').trim();
    setBbox(box);
    setClassification(cls);
    setQuery(q);
    // The link says whether OCR/LLM text was left out, so it shows what its sender saw.
    const noMachine = q ? machineParam === 'hide' : hideMachine;
    setHideMachine(noMachine);
    if (box && !viewFromLink.current) zoomTo(map, box);
    if (q) void runSearch(q, box, noMachine, cls);
    else if (box) void runReport(box, cls);
    // Not on openSaved, startDraw and the rest (new each render): only when a link arrives.
  }, [map, mapReady, reportParam, drawParam, boxParam, qParam, clsParam, machineParam]);

  // Leaving the page mid-draw: the draw's listeners go with it. Before the
  // map's own teardown, which a layout effect's cleanup is.
  useLayoutEffect(() => () => { stopDrawing.current?.(); }, []);

  const clear = () => {
    stopDrawing.current?.();
    request.current?.abort();
    // Everything that was asked: the box, the words and the filter.
    setBbox(null);
    setQuery('');
    setClassification('');
    setHideMachine(false);
    setPlace(null);
    setPopup(null);
    setReportIds([]);
    setHits(new Map());
    setPanel({ kind: 'idle' });
    show(null);
  };

  /** Nothing is asked any more, and nothing else is touched: the filters
   *  and the place stay as they were set. */
  const unask = () => {
    request.current?.abort();
    setPopup(null);
    setReportIds([]);
    setHits(new Map());
    setPanel({ kind: 'idle' });
    show(null);
  };

  // The scope line's parts, each taken away on its own: what's left is asked
  // again, and taking away the last one takes away only that one.
  const dropQuery = () => {
    setQuery('');
    if (ask?.box) void runReport(ask.box, classification); else unask();
  };
  const dropBox = () => {
    setBbox(null);
    if (ask?.q) void runSearch(ask.q, null, hideMachine, classification); else unask();
  };
  const dropClassification = () => {
    setClassification('');
    if (ask?.q) void runSearch(ask.q, ask.box ?? null, hideMachine, '');
    else if (ask?.box) void runReport(ask.box, '');
  };

  const dropMachine = () => {
    setHideMachine(false);
    if (ask?.q) void runSearch(ask.q, ask.box ?? null, false, classification);
  };
  const showMaps = (ids: string[]) => setHidden(new Set([...hidden].filter((id) => !ids.includes(id))));
  const mapsOff = { hidden, onShow: showMaps };

  // "Go to a place": the view moves there, and nothing is asked. A place is
  // not a box: the box is drawn, or taken from the view, once there.
  const goPlace = (p: Place) => {
    if (!map) return;
    setPopup(null);
    setPlace(p);
    if (p.box) zoomTo(map, p.box, p.minzoom ?? 0);
    else if (p.lat != null && p.lon != null) {
      map.easeTo({ center: [p.lon, p.lat],
                   zoom: p.kind === 'point' ? Math.max(map.getZoom(), 12) : p.zoom ?? 12 });
    }
    // At coordinates the keyboard goes to the map: Enter reads the units at the dot.
    if (p.kind === 'point') map.getCanvas().focus();
  };

  // A unit on several maps lights up on each of them in the box (#222).
  const onRow = (d: ReportDataset, u: ReportUnit, key: string) => {
    if (panel.kind !== 'report') return;
    const on = panel.activeRow !== key;
    setPanel({ ...panel, activeRow: on ? key : null });
    const g = u.group_id != null ? panel.data.unit_groups?.find((x) => x.group_id === u.group_id) : undefined;
    setHits(!on ? new Map() : g ? reportGroupHits(g) : hitsOf([{ dataset_id: d.id, feature_codes: [u.unit_code] }]));
  };

  const onGroup = (g: ReportUnitGroup, key: string) => {
    if (panel.kind !== 'report') return;
    const on = panel.activeRow !== key;
    setPanel({ ...panel, activeRow: on ? key : null });
    setHits(on ? reportGroupHits(g) : new Map());
  };

  /** Fits the map to these units' polygons, each one's extent asked of the
   *  API; `fallback` is a box to fit where none answers. False if there was
   *  nowhere to go. Picking a record never does this: its "Zoom to" does. */
  const zoomToUnits = async (ids: string[], minZoom: number, fallback?: readonly number[] | null) => {
    if (!map) return false;
    const exts = await Promise.all(ids.slice(0, MAX_EXTENTS).map((id) =>
      apiJson<UnitExtent>(session, apiUrl(`/api/units/${encodeURIComponent(id)}/extent`)).catch(() => null)));
    const boxes = exts.map((e) => e?.bbox).filter((b): b is BBox => !!b);
    if (!boxes.length) {
      if (fallback) zoomTo(map, fallback, minZoom);
      return !!fallback;
    }
    zoomTo(map, [Math.min(...boxes.map((b) => b[0])), Math.min(...boxes.map((b) => b[1])),
                 Math.max(...boxes.map((b) => b[2])), Math.max(...boxes.map((b) => b[3]))], minZoom);
    return true;
  };
  const zoomRow = (d: ReportDataset, u: ReportUnit) =>
    zoomToUnits(u.unit_id ? [u.unit_id] : [], minzoomFor(d), d.extent);
  const zoomGroup = (g: ReportUnitGroup) =>
    zoomToUnits(g.maps.map((m) => m.unit_id).filter((id): id is string => !!id),
                Math.min(...g.maps.map((m) => datasetIndex?.[m.dataset_id]?.minzoom ?? 0)));
  const zoomUnit = (i: number) => {
    if (panel.kind !== 'units') return Promise.resolve(false);
    const u = panel.data.units[i];
    const ids = u.group
      ? u.group.members.filter((m) => m.has_features && m.unit_id).map((m) => m.unit_id as string)
      : [u.id];
    return zoomToUnits(ids, minzoomFor(u.dataset));
  };

  // One unit: highlight it alone, on every map it's on. Picked again, every
  // match is highlighted as before. The map stays where it is.
  const focusUnit = (i: number) => {
    if (panel.kind !== 'units') return;
    const u = panel.data.units[i];
    const targets = unitTargets(u);
    if (!targets.length) return;   // nothing of it on the map
    setPopup(null);
    if (panel.active === i) {
      setPanel({ ...panel, active: null });
      setHits(hitsOf(panel.data.units.flatMap(unitTargets)));
      return;
    }
    setPanel({ ...panel, active: i });
    setHits(hitsOf(targets));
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
      // Bare map: say so, once. A click with a popup open only closes it.
      setPopup(outlines.length ? { id: seq, lngLat, content: { kind: 'outlines', items: outlines }, group: null }
        : popup ? null : { id: seq, lngLat, content: { kind: 'nothing' }, group: null });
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
      setPopup({ id: seq, lngLat, content: { kind: 'error', message: whyText(err) }, group });
    }
  };

  // The keyboard's click: with the map focused, Enter shows the units at its
  // centre, which a crosshair marks (styles.css). MapLibre's own keys pan and zoom.
  useEffect(() => {
    if (!map) return;
    const canvas = map.getCanvas();
    canvas.setAttribute('aria-label',
      'Geologic map. Arrow keys pan, plus and minus zoom, Enter shows the units at the centre.');
    const key = (e: KeyboardEvent) => {
      if (e.key !== 'Enter' || e.target !== canvas) return;
      e.preventDefault();
      const c = map.getCenter();
      void handlers.current.onClick?.({ point: map.project(c), lngLat: c } as MapMouseEvent);
    };
    canvas.addEventListener('keydown', key);
    return () => canvas.removeEventListener('keydown', key);
  }, [map]);

  // What the panel now holds, in a line, for a screen reader: the results
  // themselves are too long to read out when they arrive.
  const announce = panel.kind === 'busy' ? panel.text
    : panel.kind === 'report' ? `${plural(panel.data.datasets.length, 'map')} in this box.`
    : panel.kind === 'units' ? `${plural(panel.data.units.length, 'unit')} found.`
    : panel.kind === 'signin' ? 'This needs a free account: sign in to continue.'
    : panel.kind === 'idle' ? panel.note ?? '' : '';
  // And what a click, or Enter at the crosshair, opened on the map.
  const pc = popup?.content;
  const popupSaid = !pc ? ''
    : pc.kind === 'tile' ? (pc.items.length
        ? `${plural(pc.items.length, 'map')} at this point: ${pc.items.map((it) =>
            [it.unitCode, it.unit?.name].filter(Boolean).join(' ') || 'a unit').slice(0, 3).join('; ')}.`
        : 'No map has a polygon at this point.')
    : pc.kind === 'features' ? (pc.data.features.length
        ? `${plural(pc.data.features.length, 'polygon')} at this point.` : 'No map has a polygon at this point.')
    : pc.kind === 'nothing' ? `No map has a polygon at this point.${
        classification ? ` Only ${classification} maps are shown.` : ''}${
        seriesLabel ? ` The Maps filter is on: ${seriesLabel}.` : ''}${hidden.size
        ? ` ${plural(hidden.size, 'map')} ${hidden.size === 1 ? 'is' : 'are'} turned off under Maps.` : ''}`
    : pc.kind === 'signin' ? 'This map’s units aren’t in the public map files: sign in to see them.'
    : pc.kind === 'outlines' ? `${plural(pc.items.length, 'map outline')} at this point: zoom in for the units.`
    : '';

  // What "Clear" would clear, and the filters that "Options" hides on a phone.
  const nothingAsked = !place && !bbox && !query && !classification && !hideMachine && !ask && panel.kind === 'idle'
    && !drawing;
  const filtersOn = (classification ? 1 : 0) + (hideMachine ? 1 : 0);

  const isHit = (ds: string, code: string | null) => !!code && !!shownHits.get(ds)?.has(code);
  const legend = legendRows(scheme);

  let body;
  switch (panel.kind) {
    case 'idle':
      body = <IdlePanel tiles={tiles} note={panel.note} signedIn={signedIn} prompt={!signedIn && (
        <div className="meta spaced">
          Drawing a box and searching descriptions need a free account. You’ll be asked to sign in
          when you use one, and you come back to the same view.
        </div>
      )} />;
      break;
    case 'signin':
      body = (
        <SignInPrompt returnTo={panel.returnTo} returning={panel.need === 'expired' || panel.need === 'saved'}>
          {SIGN_IN_FOR[panel.need]}
        </SignInPrompt>
      );
      break;
    case 'busy': body = <div className="empty">{panel.text}</div>; break;
    case 'error':
      body = <>
        <div className="notice spaced-below" role="alert">
          {panel.text}
          {panel.retry && <>{' '}<button type="button" className="link-button" onClick={panel.retry}>Try again</button></>}
        </div>
        {panel.asked && (
          <SaveReport key={askedKey(panel.asked)} box={panel.asked.box} classification={panel.asked.classification}
                      note="Or save it as a report: without polygons, reports take a box of any size. It runs in the background and is kept under Reports." />
        )}
        {panel.signInTo && (
          <SignInPrompt returnTo={panel.signInTo}>
            With a free account this box can be saved as a report: without polygons, reports take a box of any size.
          </SignInPrompt>
        )}
      </>;
      break;
    case 'report':
      body = <>
        {panel.job
          ? <SavedHeader job={panel.job} />
          : <SaveReport key={askedKey(panel.asked)} box={panel.asked.box} classification={panel.asked.classification} />}
        <ReportPanel data={panel.data} activeRow={panel.activeRow} onRow={onRow} onGroup={onGroup}
                     onZoom={(d) => map && zoomTo(map, d.extent, minzoomFor(d))} off={mapsOff}
                     onZoomRow={zoomRow} onZoomGroup={zoomGroup}
                     files={unitFiles} saved={!!panel.job} />
      </>;
      break;
    case 'units':
      body = <UnitsPanel data={panel.data} active={panel.active} onFocus={(i) => void focusUnit(i)} off={mapsOff}
                         onEverywhere={dropBox} onZoom={zoomUnit} files={unitFiles}
                         only={ask?.classification
                           ? { classification: ask.classification, fetched: panel.fetched } : undefined} />;
      break;
  }

  // The words and what narrows them sit at the head of the panel, over their
  // answer, wherever the panel is beside the map and open. Folded, the map's
  // card keeps the search row; on a phone the card above the map keeps it all.
  const inPanel = !small && panelOpen;
  // Searching from the folded card opens the panel, and the field moves
  // there: the cursor goes with it.
  const refocus = useRef(false);
  useEffect(() => {
    if (!inPanel || !refocus.current) return;
    refocus.current = false;
    document.querySelector<HTMLInputElement>('#panel .ask-head input[type="search"]')?.focus();
  }, [inPanel]);
  const asked = !!ask && !!(ask.q || ask.box);
  const helpShown = small || (inPanel && !asked);
  const searchForm = (
    <form className="tb-row tb-search" role="search" aria-label="Unit descriptions"
          onSubmit={(e) => {
            e.preventDefault();
            if (touch) (document.activeElement as HTMLElement | null)?.blur(); // put the keyboard away
            else if (!inPanel && !small) refocus.current = true;
            search();
          }}>
      <input type="search" enterKeyHint="search" aria-label="Search unit descriptions" value={query}
             aria-describedby={helpShown ? 'tb-search-help' : undefined} placeholder="Search unit descriptions"
             onChange={(e) => setQuery(e.target.value)} />
      <button type="submit" className="secondary">Search</button>
    </form>
  );
  const searchHelp = (
    <div className="tb-row tb-help tb-opts">
      <span id="tb-search-help">loess · "varved clay" · lahar -debris</span>
    </div>
  );
  // Which maps, and which descriptions.
  const filters = (
    <div className="tb-row tb-filter tb-opts">
      <label>Classification{' '}
        <select value={classification}
                onChange={(e) => {
                  setClassification(e.target.value);
                  // Whatever is shown is asked again with the new filter.
                  if (ask?.q) void runSearch(ask.q, ask.box ?? null, hideMachine, e.target.value);
                  else if (bbox) void runReport(bbox, e.target.value);
                }}>
          <option value="">any</option>
          {CLASSIFICATIONS.map((c) => <option key={c} value={c}>{c}</option>)}
        </select>
      </label>
      <label className="opt">
        <input type="checkbox" checked={hideMachine} onChange={(e) => {
          setHideMachine(e.target.checked);
          // As with the classification: the answered words are asked again.
          if (ask?.q) void runSearch(ask.q, ask.box ?? null, e.target.checked, classification);
        }} /> Hide OCR/LLM text in search results
      </label>
    </div>
  );

  return (
    <div className={`explore${panelOpen ? '' : ' panel-closed'}`}>
      <h1 className="visually-hidden">Explore the maps</h1>
      <div className="mapwrap">
        {/* What acts on the map: where, which needs no account, then the box.
            The words are asked at the head of the panel (below), except
            where the panel is folded or under the map. How the map looks
            sits below a rule. */}
        <div className={`toolbar${optsOpen ? ' opts-open' : ''}${small ? '' : ' no-opts'}`} role="group" aria-label="Map tools">
          <PlaceSearch files={unitFiles} datasets={datasetIndex} hidden={hidden} onGo={goPlace}
                       marked={place != null} onUnmark={() => setPlace(null)}
                       boxPlace={place?.box && !placeIsBox ? place : null}
                       boxCapKm2={query.trim() ? null : boxCapKm2}
                       onUseBox={(p) => { stopDrawing.current?.(); setPopup(null); if (p.box) boxChosen(p.box); }}
                       onShowMap={(id) => showMaps([id])}
                       only={only} onUnfilter={() => setSeriesFilter(NO_FILTER)} />
          <div className="tb-row tb-actions">
            {/* Neither can do anything until the map has loaded. */}
            <button type="button" className={drawing ? 'secondary active' : 'primary'} onClick={toggleDraw}
                    disabled={!mapReady}>
              {drawing ? 'Cancel' : 'Draw box'}
            </button>
            <button type="button" className="secondary" onClick={boxFromView} disabled={!mapReady}>
              Use view<span className="tb-long"> as box</span>
            </button>
            <button type="button" className="link-button tb-clear" onClick={clear} disabled={nothingAsked}>
              Clear all
            </button>
            {/* On a phone the filters fold away: the button says how many are on. */}
            <button type="button" className="secondary opts-toggle" aria-expanded={optsOpen}
                    onClick={() => setOptsOpen(!optsOpen)}>
              Options{small && filtersOn > 0 ? ` · ${filtersOn}` : ''}
            </button>
          </div>
          {/* Not while words are typed: a search in the view has no limit. */}
          {viewOver && boxCapKm2 && !bbox && !drawing && !query.trim() && (
            <div className="tb-row tb-help tb-view-over">
              <span>
                The view is too large to list here (over {areaText(boxCapKm2)}).{' '}
                {signedIn ? 'Zoom in, or use it and save it as a report.' : 'Zoom in to list its maps.'}
              </span>
            </div>
          )}
          {!inPanel && searchForm}
          {small && searchHelp}
          {small && filters}
          {/* Beside the map only "Colour by" is left for "Options" to hide: it stays out. */}
          <div className={`tb-row tb-view${small ? ' tb-opts' : ''}`}>
            <label>Colour by{' '}
              <select value={scheme} onChange={(e) => setScheme(e.target.value as ColourScheme)}>
                <option value="lithology">lithology</option>
                <option value="age">age</option>
                <option value="plain">none</option>
              </select>
            </label>
            {/* The filter is set at the head of the panel, and hides polygons
                here: the map's card says it is on, and takes it off. */}
            {!small && classification && (
              <ScopePart what="the classification filter" onRemove={dropClassification}>
                {classification} maps only
              </ScopePart>
            )}
            {/* Set under Maps, top right: said here too, since it empties most of the map. */}
            {seriesLabel && (
              <ScopePart what="the Maps filter" onRemove={() => setSeriesFilter(NO_FILTER)}>
                Only {seriesLabel}
              </ScopePart>
            )}
          </div>
        </div>
        {legend.length > 0 && (
          // Open where there's room: it is the key to the map's colours.
          <details className="legend" open={legendOpen}
                   onToggle={(e) => { if (e.currentTarget.open !== legendOpen) setLegendChosen(e.currentTarget.open); }}>
            <summary>Legend</summary>
            <div className="rows">{legend.map(([c, n]) => (
              <div className="row" key={n}><span className="sw" style={{ background: c }} />{n}</div>
            ))}</div>
          </details>
        )}
        {/* Over the map, not in the panel: on a phone the panel starts closed. */}
        {tiles.status === 'error' && (
          <div className="map-note notice" role="alert">
            {tiles.message}{/[.!?]$/.test(tiles.message) ? '' : '.'}{' '}
            <button type="button" className="link-button" onClick={() => window.location.reload()}>
              Reload the page
            </button>
          </div>
        )}
        {tiles.status === 'loading' && !drawing && (
          <div className="draw-hint" role="status">Loading the map tiles…</div>
        )}
        {drawing && (
          <div className="draw-hint" role="status">
            {touch ? 'Drag across the map to draw a box' : 'Drag across the map to draw a box · Esc cancels'}
            {/* Not read out: it would speak with every move. */}
            <span ref={dragArea} aria-hidden="true" />
          </div>
        )}
        <div className="map" ref={container} />
        <MapsControl map={map} ready={layersReady} classification={classification} datasets={datasetIndex}
                     hidden={hidden} setHidden={setHidden}
                     facets={facets} filter={seriesFilter} setFilter={setSeriesFilter} only={only} />
        {map && popup && (
          <MapPopup key={popup.id} map={map} lngLat={popup.lngLat} fitKey={popup.content}
                    onClose={() => setPopup(null)}>
            <PopupBody content={popup.content} isHit={isHit} onZoomIn={(z) => {
              map.easeTo({ center: popup.lngLat, zoom: Math.max(map.getZoom(), z) });
              setPopup(null);
            }} hidden={hidden} classification={classification} seriesFilter={seriesLabel} onOff={(id, off) => {
              // The popup stays: "Turn it on" is there if this was a slip.
              if (off) setHidden(new Set([...hidden, id])); else showMaps([id]);
            }} />
          </MapPopup>
        )}
      </div>
      {/* Folds the panel away at every width: a bar under the map on a phone,
          a strip between the map and the panel beside it. */}
      <button type="button" className="panel-toggle" aria-expanded={panelOpen} aria-controls="panel"
              title={small ? undefined : panelOpen ? 'Hide the panel' : 'Show the panel'}
              onClick={() => setPanelOpen(!panelOpen)}>
        {/* Before anything is asked, the panel holds what the map is and how to use it. */}
        <span className="pt-text">
          {panel.kind === 'idle' ? (panelOpen ? 'Hide' : 'About this map')
            : (panelOpen ? 'Hide results' : 'Show results')}
        </span>
        <svg viewBox="0 0 10 10" width="10" height="10" aria-hidden="true">
          <path d="M3 1.5 7 5 3 8.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
        </svg>
      </button>
      <div className="visually-hidden" role="status">{announce}</div>
      <div className="visually-hidden" role="status">{popupSaid}</div>
      <section className="panel" id="panel" aria-labelledby="panel-title">
        <h2 className="visually-hidden" id="panel-title">{panel.kind === 'idle' ? 'About this map' : 'Results'}</h2>
        {inPanel && (
          <div className="ask-head">
            {searchForm}
            {asked && ask ? (
              <div className="tb-row ask-scope">
                {ask.box ? <>
                  <span>{ask.q ? 'in' : 'Maps in'}</span>
                  <ScopePart what="the box" onRemove={dropBox}>this box ({areaText(bboxAreaKm2(ask.box))})</ScopePart>
                </> : <span>on every map</span>}
                <span className="scope-copy">
                  <CopyButton text={() => window.location.origin + linkBack(ask)()}>Copy link</CopyButton>
                </span>
              </div>
            ) : searchHelp}
            {filters}
          </div>
        )}
        {small && asked && ask && (
          <div className="scope">
            <span>{ask.q ? 'Units matching' : 'Maps in'}</span>
            {ask.q && <ScopePart what="the search words" onRemove={dropQuery}>“{ask.q}”</ScopePart>}
            {ask.q && ask.box && <span>in</span>}
            {ask.q && !ask.box && <span>on every map</span>}
            {ask.box && (
              <ScopePart what="the box" onRemove={dropBox}>this box ({areaText(bboxAreaKm2(ask.box))})</ScopePart>
            )}
            {ask.classification && (
              <ScopePart what="the classification filter" onRemove={dropClassification}>
                {ask.classification} maps only
              </ScopePart>
            )}
            {ask.q && ask.noMachine && (
              <ScopePart what="the OCR/LLM filter" onRemove={dropMachine}>no OCR/LLM text</ScopePart>
            )}
            <span className="scope-copy">
              <CopyButton text={() => window.location.origin + linkBack(ask)()}>Copy link</CopyButton>
            </span>
          </div>
        )}
        {body}
      </section>
    </div>
  );
}

/** One part of what was asked, with a button that takes it away. */
function ScopePart({ what, onRemove, children }: { what: string; onRemove(): void; children: ReactNode }) {
  return (
    <span className="scope-part">
      {children}
      <button type="button" aria-label={`Remove ${what}`} title={`Remove ${what}`} onClick={onRemove}>
        <svg viewBox="0 0 10 10" width="10" height="10" aria-hidden="true">
          <path d="M2 2l6 6M8 2l-6 6" fill="none" stroke="currentColor" strokeWidth="1.5" strokeLinecap="round" />
        </svg>
      </button>
    </span>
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
