// A MapLibre popup whose contents React renders, for clicks on the map.

import { Popup, type LngLat, type Map as MapLibreMap } from 'maplibre-gl';
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';

import { AuthError } from '../api/client';
import type { DescriptionSource, FeatureHere, FeaturesAt } from '../api/types';
import { attrText, citationOf, plural, scaleText, whyText } from './format';
import {
  BorrowedNote, Chip, Citation, CopyQuote, DatasetMeta, Description, SourceBadge, SourceLink, SourceNote,
} from './bits';
import { feetText, type DatasetEntry, type TileItem, type Vocab } from './unitFiles';

/** The API's answer for one map at the clicked point (/features/at): its
 *  source attributes, and a description the static files can't carry. */
export type FetchAt = (datasetId: string) => Promise<FeatureHere | null>;

/** What a click opened: an outline (a map drawn from a deeper zoom), the
 *  units under the point from the tiles and their files (docs/tile_schema.md),
 *  the API's features where an archive has no files, or an error.
 *  `signIn` is there when signed out: what only the API has (the source
 *  attributes, a description kept behind the sign-in) offers it instead, and
 *  an archive without files has nothing to show without it. */
export type PopupContent =
  | { kind: 'loading' }
  | { kind: 'outlines'; items: OutlineProps[] }
  /** A click where nothing is drawn. */
  | { kind: 'nothing' }
  | { kind: 'tile'; items: TileItem[]; datasets: Record<string, DatasetEntry>; vocab: Vocab | null;
      fetchAt: FetchAt; signIn?: () => void }
  | { kind: 'features'; data: FeaturesAt }
  | { kind: 'signin'; signIn: () => void }
  | { kind: 'error'; message: string };

export interface OutlineProps {
  dataset_id: string;
  title?: string;
  map_scale?: string;
  feature_count?: number;
  minzoom: number;
}

/** MapLibre anchors a popup on the side of the point with more room, but it
 *  can still run off the map's edge: pan until it's inside. */
function fitPopup(map: MapLibreMap, p: Popup) {
  const m = map.getContainer().getBoundingClientRect();
  const r = p.getElement()?.getBoundingClientRect();
  if (!r) return;
  const pad = 10;
  const shift = (lo: number, hi: number, min: number, max: number) =>
    hi > max - pad ? Math.min(hi - (max - pad), lo - (min + pad)) : lo < min + pad ? lo - (min + pad) : 0;
  const dx = shift(r.left, r.right, m.left, m.right), dy = shift(r.top, r.bottom, m.top, m.bottom);
  if (dx || dy) map.panBy([dx, dy], { duration: 250 });
}

/** `fitKey` changes when the contents do, so the popup is panned into view
 *  then, not on every render of the page. */
export function MapPopup({ map, lngLat, fitKey, onClose, children }: {
  map: MapLibreMap; lngLat: LngLat; fitKey: unknown; onClose(): void; children: ReactNode;
}) {
  const [container] = useState(() => document.createElement('div'));
  const popupRef = useRef<Popup | null>(null);
  const onCloseRef = useRef(onClose);
  onCloseRef.current = onClose;

  useEffect(() => {
    // Closed by its button or by us; a click elsewhere on the map is the
    // page's to handle (it may open another popup).
    // MapLibre would put the focus on the first link or button it finds: the
    // close button, the last thing in the popup, or "turn this map off".
    // The popup itself takes it, so Tab starts at its first control and a
    // second Enter does nothing.
    const canvas = map.getCanvas();
    const from = document.activeElement;
    const p = new Popup({ maxWidth: 'min(380px, calc(100vw - 40px))', closeOnClick: false, focusAfterOpen: false })
      .setDOMContent(container).setLngLat(lngLat).addTo(map);
    const el = p.getElement();
    if (el) {
      el.setAttribute('role', 'dialog');
      el.setAttribute('aria-label', 'At this point on the map');
      el.tabIndex = -1;
      // Opened from the map, by a click or by Enter; not while typing elsewhere.
      if (!from || from === canvas || from === document.body) el.focus({ preventScroll: true });
    }
    // Closed with the focus in it (its button, a link inside): the removed
    // node would leave the keyboard nowhere, so the map has it back.
    const toMap = () => {
      const at = document.activeElement;
      if (!at || at === document.body) canvas.focus({ preventScroll: true });
    };
    const closed = () => { toMap(); onCloseRef.current(); };
    p.on('close', closed);
    popupRef.current = p;
    // Escape closes it, from inside it or from the map, and hands the
    // keyboard back to the map. Elsewhere (the search field) Escape is theirs.
    // "Inside it" is the popup's whole element: MapLibre puts the focus on
    // its close button, which is beside our container, not in it.
    const esc = (e: KeyboardEvent) => {
      const at = document.activeElement;
      const inside = container.contains(at) || !!p.getElement()?.contains(at);
      if (e.key !== 'Escape' || !(inside || at === map.getCanvas() || at === document.body)) return;
      p.remove();
      map.getCanvas().focus();
    };
    document.addEventListener('keydown', esc);
    return () => {
      document.removeEventListener('keydown', esc);
      const inside = !!p.getElement()?.contains(document.activeElement);
      p.off('close', closed); p.remove(); popupRef.current = null;
      if (inside) toMap();
    };
    // lngLat is set once: a click elsewhere opens a new popup (keyed by the page).
  }, [map, container]);

  // Measure on the next frame: right after rendering, the popup's box still
  // reads as where it was before MapLibre anchored it.
  useLayoutEffect(() => {
    const id = requestAnimationFrame(() => { if (popupRef.current) fitPopup(map, popupRef.current); });
    return () => cancelAnimationFrame(id);
  }, [map, fitKey]);

  // Capped to the map's height, which on a phone is smaller than a popup can
  // grow; its contents scroll instead.
  const maxHeight = Math.max(120, map.getContainer().clientHeight - 90);
  return createPortal(<div className="pop" style={{ maxHeight }}>{children}</div>, container);
}

function AttrsTable({ attrs, unitColumn }: { attrs: Record<string, unknown>; unitColumn: string | null }) {
  const all = Object.entries(attrs || {});
  const rows = all.filter(([, v]) => attrText(v).trim() !== '');
  const empty = all.length - rows.length;
  return <>
    {rows.length
      ? <div className="attrs"><table><tbody>{rows.map(([k, v]) => (
          <tr key={k} className={k === unitColumn ? 'unitcol' : undefined}>
            <td className="k">{k}{k === unitColumn && <span className="unitcol-note"> (the map’s unit column)</span>}</td><td className="v">{attrText(v)}</td>
          </tr>))}</tbody></table></div>
      : <div className="meta">No attribute values.</div>}
    {empty > 0 && <div className="meta">{plural(empty, 'empty field')} not shown</div>}
  </>;
}

/** Turns a map off from the popup, and back on: the popup stays, so a
 *  slip is undone where it was made (MapsControl.tsx has the rest). */
interface OnOff { off: boolean; set(off: boolean): void }

function OffButton({ onOff }: { onOff?: OnOff }) {
  if (!onOff) return null;
  return onOff.off
    ? <>{' · '}<span role="status">Turned off.</span>{' '}
        <button type="button" className="link-button" onClick={() => onOff.set(false)}>Turn it on</button></>
    : <>{' · '}<button type="button" className="link-button" onClick={() => onOff.set(true)}>Turn this map off</button></>;
}

/** Under a unit's name in a closed row: which map it is on, since several
 *  maps under one point often name the unit alike. */
function SummaryMap({ title, scale }: { title: string; scale: string | null | undefined }) {
  return <span className="sum-map">{title}{scale ? ` · ${scaleText(scale)}` : ''}</span>;
}

function FeatureSection({ f, open, hit, onOff }: {
  f: FeatureHere; open: boolean; hit: boolean; onOff?: OnOff;
}) {
  const d = f.dataset, u = f.unit;
  const others = u?.group ? u.group.members.filter((m) => m.dataset.id !== d.id) : [];
  const name = u ? u.name || u.full_name || '' : '';
  const title = d.title || '(untitled)';
  const lithology = u && (u.geomaterial_std || u.geomaterial);
  const desc = u?.description ?? '';
  return (
    <details className={hit ? 'hit' : undefined} open={open}>
      <summary>
        {f.unit_code != null && f.unit_code !== '' && <><span className="code">{f.unit_code}</span>{' '}</>}
        {name || title}
        {name && <SummaryMap title={title} scale={d.map_scale} />}
      </summary>
      {name && <div className="meta">{title}</div>}
      <div className="meta">
        <DatasetMeta d={d} sourceLayer={f.source_layer} cited />{f.distance > 0 ? ' · nearest polygon' : ''}
        <OffButton onOff={onOff} />
      </div>
      {u && (u.age || lithology || u.description_source) && (
        <div className="meta">
          {u.age && <Chip title="age">{u.age}</Chip>}
          {lithology && <Chip title="lithology">{lithology}</Chip>}
          <SourceBadge source={u.description_source} />
        </div>
      )}
      {desc && <Description text={desc} />}
      {desc && <SourceNote source={u?.description_source} />}
      {desc && <BorrowedNote from={u?.description_from} />}
      {desc && <CopyQuote code={f.unit_code} name={name} description={desc} source={u?.description_source}
                          borrowed={u?.description_from?.label}
                          citation={citationOf(u?.description_from?.dataset ?? d)} />}
      <Citation text={citationOf(d)} />
      {others.length > 0 && (
        <div className="meta also">
          Also on {plural(others.length, 'neighbouring map')}
          {open ? ', highlighted' : ''}: {others.map((m) => m.dataset.title || '(untitled)').join(', ')}
        </div>
      )}
      <details className="sub-box attrs-box" open={!u}>
        <summary>Source attributes ({Object.keys(f.attrs || {}).length})</summary>
        <AttrsTable attrs={f.attrs} unitColumn={d.unit_column} />
      </details>
    </details>
  );
}

// The tiles' keyword fields, in the order the popup lists them.
const FACT_FIELDS = ['genesis', 'material', 'landform', 'structure', 'gradation', 'consolidation',
                     'density', 'consistency', 'plasticity', 'chemistry', 'drainage', 'topography',
                     'uscs', 'hazard', 'thickness_desc', 'formation'];

type AtState =
  | { status: 'idle' | 'loading' | 'signin' }
  | { status: 'done'; f: FeatureHere | null }
  | { status: 'error'; message: string };

/** One map's unit from the tiles and its files, with the API asked only
 *  for what they don't carry: the source attributes, and a description the
 *  source's terms keep behind the sign-in. */
function TileSection({ item, open, hit, datasets, vocab, fetchAt, signIn, onOff }: {
  item: TileItem; open: boolean; hit: boolean; datasets: Record<string, DatasetEntry>;
  vocab: Vocab | null; fetchAt: FetchAt; signIn?: () => void; onOff?: OnOff;
}) {
  // Signed out, nothing is asked of the API: it would only refuse.
  const [at, setAt] = useState<AtState>({ status: signIn ? 'signin' : 'idle' });
  const load = () => {
    if (at.status !== 'idle' && at.status !== 'error') return;
    setAt({ status: 'loading' });
    fetchAt(item.datasetId).then(
      (f) => setAt({ status: 'done', f }),
      (err) => setAt(err instanceof AuthError ? { status: 'signin' }
                                              : { status: 'error', message: whyText(err) }));
  };
  const { props: p, dataset: d, unit: u } = item;
  const str = (k: string) => (p[k] == null || p[k] === '' ? '' : String(p[k]));
  const label = (k: string) => vocab?.fields[k]?.label ?? k;
  const name = u?.name || u?.full_name || str('formation');
  const title = d?.title || '(untitled)';
  const hkey = str('geomaterial_key');
  const lithology = (hkey && vocab?.geomaterial[hkey]) || u?.geomaterial || u?.lithology_text || '';
  const age = str('age') || u?.age_text || '';
  const fetched = at.status === 'done' ? at.f?.unit?.description ?? '' : '';
  const desc = u?.description || fetched;
  const behindSignIn = !u?.description && !!u?.description_source && d?.text_public === false;
  const facts: [string, string][] = FACT_FIELDS.filter((k) => str(k) && !(k === 'formation' && str(k) === name))
    .map((k) => [label(k), str(k)]);
  const thick = feetText(p.thickness_min_ft, p.thickness_max_ft);
  if (thick) facts.push(['Thickness', thick]);
  const clast = feetText(null, p.clast_max_ft);
  if (clast) facts.push(['Largest clasts', clast]);
  const others = (u?.group?.datasets ?? []).filter((id) => id !== item.datasetId);
  const from = u?.description_from;
  // The words are cited to the map they are from.
  const quoteCitation = from ? datasets[from.dataset_id]?.citation : d?.citation;
  return (
    <details className={hit ? 'hit' : undefined} open={open}>
      <summary>
        {item.unitCode != null && <><span className="code">{item.unitCode}</span>{' '}</>}
        {name || title}
        {name && <SummaryMap title={title} scale={d?.source_map_scale} />}
      </summary>
      {name && <div className="meta">{title}</div>}
      {(d || onOff) && (
        <div className="meta">
          {d && <DatasetMeta d={{ map_scale: d.source_map_scale ?? null, publication_date: d.publication_date ?? null,
                                  classification: d.classification ?? '', source_url: d.website_url ?? null }}
                                 cited={!!d.citation} />}
          <OffButton onOff={onOff} />
        </div>
      )}
      {(age || lithology || u?.description_source) && (
        <div className="meta">
          {age && <Chip title="age">{age}</Chip>}
          {lithology && <Chip title="lithology (GeMS GeoMaterial)">{lithology}</Chip>}
          {u?.description_source && <SourceBadge source={u.description_source as DescriptionSource} />}
        </div>
      )}
      {desc && <Description text={desc} />}
      {desc && <SourceNote source={u?.description_source as DescriptionSource | undefined} />}
      {behindSignIn && !desc && (at.status === 'signin'
        ? <div className="meta">
            This source’s terms allow its description only to signed-in readers.
            {signIn && <>{' '}<SignInLink signIn={signIn}>Sign in to read it</SignInLink>.</>}
          </div>
        : <button type="button" className="link-button" onClick={load} disabled={at.status === 'loading'}>
            {at.status === 'loading' ? 'Loading the description…' : 'Read description'}
          </button>)}
      {from && desc && (
        <div className="meta borrowed">
          {from.label}{datasets[from.dataset_id]?.website_url && <> · <SourceLink url={datasets[from.dataset_id].website_url} /></>}
        </div>
      )}
      {desc && quoteCitation && (
        <CopyQuote code={item.unitCode} name={name} description={desc} source={u?.description_source}
                   borrowed={from?.label} citation={quoteCitation} />
      )}
      {d?.citation && <Citation text={d.citation} />}
      {others.length > 0 && (
        <div className="meta also">
          Also on {plural(others.length, 'neighbouring map')}
          {open ? ', highlighted' : ''}: {others.map((id) => datasets[id]?.title || '(untitled)').join(', ')}
        </div>
      )}
      {/* After the source's own words, and closed: these are RockTalk's reading of them. */}
      {facts.length > 0 && (
        <details className="sub-box unit-facts">
          <summary>Keywords (derived)</summary>
          <div className="meta">
            {str('fields_source') === 'hand'
              ? 'Labelled by hand from the unit’s name and description.'
              : 'Read from the unit’s name and description by rules, so it may be wrong: check it against the description.'}
          </div>
          <table><tbody>{facts.map(([k, v]) => (
            <tr key={k}><td className="k">{k}</td><td className="v">{v}</td></tr>))}</tbody></table>
        </details>
      )}
      <details className="sub-box attrs-box" onToggle={(e) => { if (e.currentTarget.open) load(); }}>
        <summary>Source attributes</summary>
        {at.status === 'loading' && <div className="meta">Loading the source attributes…</div>}
        {at.status === 'signin' && (
          <div className="meta">
            {signIn ? <SignInLink signIn={signIn}>Sign in</SignInLink> : 'Sign in'} to see the source attributes.
          </div>
        )}
        {at.status === 'error' && (
          <div className="meta" role="alert">
            Couldn’t load the source attributes: {at.message}.{' '}
            <button type="button" className="link-button" onClick={load}>Try again</button>
          </div>
        )}
        {at.status === 'done' && (at.f
          ? <AttrsTable attrs={at.f.attrs} unitColumn={at.f.dataset.unit_column} />
          : <div className="meta">This map has no polygon at this point.</div>)}
      </details>
    </details>
  );
}

/** Free accounts: a link-styled button, since it leaves the page. */
function SignInLink({ signIn, children }: { signIn(): void; children: ReactNode }) {
  return <button type="button" className="link-button" onClick={signIn}>{children}</button>;
}

export function PopupBody({ content, isHit, onZoomIn, hidden, onOff, classification, seriesFilter }: {
  content: PopupContent;
  /** The Maps control's series filter, by name, when it is on. */
  seriesFilter?: string;
  /** The classification filter, when one narrows what the map draws. */
  classification?: string;
  isHit(datasetId: string, code: string | null): boolean;
  onZoomIn(zoom: number): void;
  /** The maps turned off, and the way to turn one off or on (MapsControl.tsx). */
  hidden?: ReadonlySet<string>;
  onOff?(datasetId: string, off: boolean): void;
}) {
  const off = (id: string): OnOff | undefined =>
    (onOff ? { off: !!hidden?.has(id), set: (v) => onOff(id, v) } : undefined);
  switch (content.kind) {
    case 'loading':
      return <div className="meta">Looking up this point…</div>;
    case 'error':
      return (
        <div className="meta" role="alert">
          Couldn’t look up this point: {content.message}. Click the map to try again.
        </div>
      );
    case 'signin':
      return (
        <div className="meta">
          This map’s units aren’t in the public map files.{' '}
          <SignInLink signIn={content.signIn}>Sign in to see them</SignInLink> (an account is free).
        </div>
      );
    case 'nothing':
      return (
        <div className="meta">
          No map has a polygon at this point.
          {classification ? ` Only ${classification} maps are shown.` : ''}
          {seriesFilter ? ` The Maps filter is on: ${seriesFilter}.` : ''}
          {hidden?.size ? ` ${plural(hidden.size, 'map')} ${hidden.size === 1 ? 'is' : 'are'} turned off under Maps.` : ''}
        </div>
      );
    case 'outlines':
      return <>{content.items.map((o) => (
        <details open key={o.dataset_id}>
          <summary>{o.title || '(untitled)'}</summary>
          <div className="meta">
            {o.map_scale ? `${scaleText(o.map_scale)} · ` : ''}
            {plural(o.feature_count || 0, 'polygon')}, shown when you zoom in
            <OffButton onOff={off(o.dataset_id)} />
          </div>
          <button type="button" className="secondary zoom-ds" onClick={() => onZoomIn(o.minzoom)}>Zoom in to this map’s units</button>
        </details>
      ))}</>;
    case 'tile': {
      const { items } = content;
      if (!items.length) return <div className="meta">No map has a polygon at this point.</div>;
      return <>
        {items.length > 1 && <div className="meta">{items.length} maps here</div>}
        {items.map((it, i) => (
          <TileSection key={it.datasetId} item={it} open={i === 0} hit={isHit(it.datasetId, it.unitCode)}
                       datasets={content.datasets} vocab={content.vocab} fetchAt={content.fetchAt}
                       signIn={content.signIn} onOff={off(it.datasetId)} />
        ))}
      </>;
    }
    case 'features': {
      const fs = content.data.features;
      if (!fs.length) return <div className="meta">No map has a polygon at this point.</div>;
      return <>
        {fs.length > 1 && <div className="meta">{plural(fs.length, 'polygon')} here</div>}
        {fs.map((f, i) => (
          <FeatureSection key={`${f.dataset.id}-${i}`} f={f} open={i === 0}
                          hit={isHit(f.dataset.id, f.unit_code)} onOff={off(f.dataset.id)} />
        ))}
      </>;
    }
  }
}
