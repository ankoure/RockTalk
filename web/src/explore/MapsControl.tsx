// The Maps control, under the basemap picker: the maps in the view, each
// with a checkbox to turn it off. Where maps overlap (a quad on a county
// atlas on a state map), it lets you look at the one underneath. The list
// follows the view, and is read only while it's open (inView.ts).
//
// Above the list, a filter on the whole archive: one band of map scales, one
// publisher's maps, or one of its series (series.ts). It says which maps are drawn, wherever the
// view goes, and the list keeps to it.
//
// Hidden maps are the page's (ExplorePage.tsx) and kept for the tab
// (useSessionSet). A hidden map is gone from the map: not drawn, not
// clickable, not highlighted. A box's report still lists it.

import type { IControl, Map as MapLibreMap } from 'maplibre-gl';
import { useEffect, useMemo, useState } from 'react';
import { createPortal } from 'react-dom';

import { Chip } from './bits';
import { plural, scaleText } from './format';
import { mapsInView, sortMaps, type MapInView } from './inView';
import { NO_FILTER, SCALE_BANDS, scaleCounts, type PublisherFacet, type SeriesFilter } from './series';
import { peekMap } from './style';
import type { DatasetEntry } from './unitFiles';

/** Above this many maps in view, a box to filter them by title. */
const FILTER_FROM = 8;
/** Rows drawn at once. A national view holds every map in the archive. */
const MAX_ROWS = 200;

/** An empty control for React to render into. Not a maplibregl-ctrl-group,
 *  whose CSS makes every button in it a 29px square icon. */
class ElementControl implements IControl {
  readonly el = document.createElement('div');

  constructor(className: string) {
    this.el.className = `maplibregl-ctrl ${className}`;
  }

  onAdd() {
    return this.el;
  }

  onRemove() {
    this.el.remove();
  }
}

/** The maps in the map's view while `enabled`, else null. Read again each
 *  time the map settles after a move, once the new view's tiles are in. */
export function useMapsInView(map: MapLibreMap | null, enabled: boolean,
                              classification: string): MapInView[] | null {
  const [maps, setMaps] = useState<MapInView[] | null>(null);
  useEffect(() => {
    if (!map || !enabled) { setMaps(null); return; }
    let last: string | null = null;
    const update = () => {
      const list = mapsInView(map, classification);
      const key = list.map((m) => `${m.id}${m.drawn ? '+' : '-'}`).sort().join(',');
      if (key !== last) { last = key; setMaps(list); }
    };
    update();
    map.on('idle', update);
    return () => { map.off('idle', update); };
  }, [map, enabled, classification]);
  return maps;
}

export function MapsControl({ map, ready, classification, datasets, hidden, setHidden, ...series }: {
  map: MapLibreMap | null;
  /** The geology layers exist. */
  ready: boolean;
  classification: string;
  datasets: Record<string, DatasetEntry> | null;
  hidden: ReadonlySet<string>;
  setHidden(next: ReadonlySet<string>): void;
} & SeriesProps) {
  const [el, setEl] = useState<HTMLElement | null>(null);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!map || !ready) return;
    const ctrl = new ElementControl('maps-ctrl');
    map.addControl(ctrl, 'top-right');
    setEl(ctrl.el);
    return () => {
      setEl(null);
      // The map may be gone already: it's removed with its own controls.
      try { map.removeControl(ctrl); } catch { ctrl.onRemove(); }
    };
  }, [map, ready]);
  const maps = useMapsInView(map, ready && open, classification);
  if (!el) return null;
  return createPortal(
    <details open={open} onToggle={(e) => {
      const now = e.currentTarget.open;
      setOpen(now);
      if (!now && map) peekMap(map, null);
    }}>
      <summary title="The maps in view: turn any of them off">
        Maps{series.only && <span className="maps-hidden"> · filtered</span>}
        {hidden.size > 0 && <span className="maps-hidden"> · {hidden.size.toLocaleString()} off</span>}
      </summary>
      <MapsPanel maps={maps} datasets={datasets} hidden={hidden} setHidden={setHidden} {...series}
                 onPeek={(id) => map && peekMap(map, id)} />
    </details>,
    el);
}

/** The series filter (series.ts): the page's, like the hidden maps. */
interface SeriesProps {
  /** The archive's publishers and their series. None: no filter is offered. */
  facets?: PublisherFacet[];
  filter?: SeriesFilter;
  setFilter?(next: SeriesFilter): void;
  /** The maps the filter leaves, or null where it is off. */
  only?: ReadonlySet<string> | null;
}

/** The filter's fields. The scale comes first, where it stays; a series is
 *  one publisher's, so it is chosen after it. */
function SeriesPicker({ facets, datasets, filter, setFilter }: {
  facets: PublisherFacet[]; datasets: Record<string, DatasetEntry>; filter: SeriesFilter;
  setFilter(next: SeriesFilter): void;
}) {
  const publisher = facets.find((p) => p.name === filter.publisher);
  // Of the publisher and series chosen: the scale narrows those.
  const perBand = useMemo(() => scaleCounts(datasets, filter), [datasets, filter.publisher, filter.series]);
  return (
    <div className="maps-series">
      <label>
        <span>Scale</span>
        <select value={filter.scale} onChange={(e) => setFilter({ ...filter, scale: e.target.value })}>
          <option value="">any</option>
          {SCALE_BANDS.map((b) => (
            <option key={b.id} value={b.id}>{b.label} ({(perBand[b.id] ?? 0).toLocaleString()})</option>
          ))}
        </select>
      </label>
      <label>
        <span>Publisher</span>
        <select value={publisher ? filter.publisher : ''}
                onChange={(e) => setFilter({ ...filter, publisher: e.target.value, series: '' })}>
          <option value="">any</option>
          {facets.map((p) => <option key={p.name} value={p.name}>{p.name} ({p.count.toLocaleString()})</option>)}
        </select>
      </label>
      {publisher && (
        <label>
          <span>Series</span>
          <select value={filter.series} onChange={(e) => setFilter({ ...filter, series: e.target.value })}>
            <option value="">any ({publisher.count.toLocaleString()})</option>
            {publisher.series.map((x) => (
              <option key={x.key} value={x.key}>{x.name} ({x.count.toLocaleString()})</option>
            ))}
          </select>
        </label>
      )}
    </div>
  );
}

/** The list, once it's open. */
export function MapsPanel({ maps: inView, datasets, hidden, setHidden, onPeek, facets = [], filter = NO_FILTER,
                            setFilter, only = null }: {
  /** Null while the view is read. */
  maps: MapInView[] | null;
  datasets: Record<string, DatasetEntry> | null;
  hidden: ReadonlySet<string>;
  setHidden(next: ReadonlySet<string>): void;
  onPeek(id: string | null): void;
} & SeriesProps) {
  const [text, setText] = useState('');
  const titleOf = (m: MapInView) => datasets?.[m.id]?.title || m.title || '(untitled)';
  // The list is of the maps the filter leaves: the rest aren't drawn.
  const maps = useMemo(() => (inView && only ? inView.filter((m) => only.has(m.id)) : inView), [inView, only]);
  const sorted = useMemo(() => (maps ? sortMaps(maps, titleOf) : []), [maps, datasets]);
  const picker = setFilter && datasets && facets.length > 0
    && <SeriesPicker facets={facets} datasets={datasets} filter={filter} setFilter={setFilter} />;
  if (!maps || !inView) return <div className="maps-body">{picker}<div className="meta">Reading the view…</div></div>;
  const others = inView.length - maps.length;
  const othersRow = others > 0 && (
    <div className="meta maps-others">
      {plural(others, 'other map')} in view {others === 1 ? 'isn’t' : 'aren’t'} drawn: the filter leaves{' '}
      {others === 1 ? 'it' : 'them'} out.{' '}
      <button type="button" className="link-button" onClick={() => setFilter?.(NO_FILTER)}>Take it off</button>
    </div>
  );
  if (!maps.length) {
    return <div className="maps-body">
      {picker}
      <div className="meta">{others ? 'No map in view passes the filter.' : 'No maps in view.'}</div>
      {othersRow}
      {hidden.size > 0 && <ElsewhereRow n={hidden.size} onShow={() => setHidden(new Set())} />}
    </div>;
  }

  const words = text.trim().toLowerCase().split(/\s+/).filter(Boolean);
  const haystack = (m: MapInView) => {
    const d = datasets?.[m.id];
    return [titleOf(m), d?.publisher, d?.quadname, d?.authors].filter(Boolean).join(' ').toLowerCase();
  };
  const listed = words.length ? sorted.filter((m) => words.every((w) => haystack(m).includes(w))) : sorted;
  const rows = listed.slice(0, MAX_ROWS);
  const listable = new Set(maps.map((m) => m.id));
  const elsewhere = [...hidden].filter((id) => !listable.has(id));
  const offListed = listed.filter((m) => hidden.has(m.id)).length;
  const firstOutline = rows.findIndex((m) => !m.drawn);

  const toggle = (id: string) => {
    const next = new Set(hidden);
    if (!next.delete(id)) next.add(id);
    setHidden(next);
  };
  const onlyThis = (id: string) => {
    const next = new Set([...hidden, ...listable]);
    next.delete(id);
    setHidden(next);
  };
  const setListed = (off: boolean) => {
    const next = new Set(hidden);
    for (const m of listed) { if (off) next.add(m.id); else next.delete(m.id); }
    setHidden(next);
  };

  return (
    <div className="maps-body">
      {picker}
      {othersRow}
      <div className="maps-head">
        <span className="meta">
          {words.length ? `${listed.length.toLocaleString()} of ` : ''}{plural(maps.length, 'map')} in view
        </span>
        <span className="maps-bulk">
          <button type="button" className="link-button" disabled={!offListed} onClick={() => setListed(false)}>
            {words.length ? 'Show these' : 'Show all'}
          </button>
          <button type="button" className="link-button" disabled={offListed === listed.length}
                  onClick={() => setListed(true)}>
            {words.length ? 'Hide these' : 'Hide all'}
          </button>
        </span>
      </div>
      {maps.length > FILTER_FROM && (
        <input type="search" className="maps-filter" aria-label="Filter the maps by title" value={text}
               placeholder="Filter by title, quad, publisher" onChange={(e) => setText(e.target.value)} />
      )}
      <ul className="maps-list" onMouseLeave={() => onPeek(null)} onBlur={() => onPeek(null)}>
        {rows.map((m, i) => {
          const d = datasets?.[m.id];
          const title = titleOf(m);
          const scale = d?.map_scale || m.map_scale;
          const off = hidden.has(m.id);
          return <li key={m.id} className={off ? 'off' : undefined}
                     onMouseEnter={() => onPeek(m.id)} onFocus={() => onPeek(m.id)}>
            {i === firstOutline && (
              <div className="maps-sub">
                Outlines only: drawn as you zoom in
              </div>
            )}
            <div className="maps-row">
              <label title={[title, d?.publisher].filter(Boolean).join('\n')}>
                <input type="checkbox" checked={!off} onChange={() => toggle(m.id)} />
                <span className="maps-title">{title}</span>
              </label>
              {scale && <Chip>{scaleText(scale)}</Chip>}
              <button type="button" className="maps-only" title="Turn off the other maps in view"
                      aria-label={`Only this: ${title}. Turns off the other maps in view`}
                      onClick={() => onlyThis(m.id)}>only this</button>
            </div>
          </li>;
        })}
      </ul>
      {listed.length > rows.length && (
        <div className="meta">{plural(listed.length - rows.length, 'more map')}: zoom in or filter to find them.</div>
      )}
      {words.length > 0 && !listed.length && <div className="meta">No map in view matches.</div>}
      {elsewhere.length > 0 && (
        <ElsewhereRow n={elsewhere.length} onShow={() => {
          const next = new Set(hidden);
          for (const id of elsewhere) next.delete(id);
          setHidden(next);
        }} />
      )}
    </div>
  );
}

function ElsewhereRow({ n, onShow }: { n: number; onShow(): void }) {
  return (
    <div className="meta maps-elsewhere">
      {plural(n, 'map')} off outside the view.{' '}
      <button type="button" className="link-button" onClick={onShow}>Turn {n === 1 ? 'it' : 'them'} on</button>
    </div>
  );
}
