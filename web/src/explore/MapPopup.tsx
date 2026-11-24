// A MapLibre popup whose contents React renders, for clicks on the map.

import { Popup, type LngLat, type Map as MapLibreMap } from 'maplibre-gl';
import { useEffect, useLayoutEffect, useRef, useState, type ReactNode } from 'react';
import { createPortal } from 'react-dom';

import type { FeatureHere, FeaturesAt } from '../api/types';
import { attrText, plural, scaleText } from './format';
import { BorrowedNote, Chip, DatasetMeta, SourceBadge } from './bits';

const MAX_DESC = 600;

/** What a click opened: an outline (a map drawn from a deeper zoom), the
 *  features under the point, or an error. */
export type PopupContent =
  | { kind: 'loading' }
  | { kind: 'outlines'; items: OutlineProps[] }
  | { kind: 'features'; data: FeaturesAt }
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
    const p = new Popup({ maxWidth: 'min(380px, calc(100vw - 40px))', closeOnClick: false })
      .setDOMContent(container).setLngLat(lngLat).addTo(map);
    const closed = () => onCloseRef.current();
    p.on('close', closed);
    popupRef.current = p;
    return () => { p.off('close', closed); p.remove(); popupRef.current = null; };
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
          <tr key={k} className={k === unitColumn ? 'unitcol' : undefined}
              title={k === unitColumn ? 'map unit column' : undefined}>
            <td className="k">{k}</td><td className="v">{attrText(v)}</td>
          </tr>))}</tbody></table></div>
      : <div className="meta">No attribute values.</div>}
    {empty > 0 && <div className="meta">{plural(empty, 'empty field')} not shown</div>}
  </>;
}

function FeatureSection({ f, open, hit }: { f: FeatureHere; open: boolean; hit: boolean }) {
  const d = f.dataset, u = f.unit;
  const others = u?.group ? u.group.members.filter((m) => m.dataset.id !== d.id) : [];
  const name = u ? u.name || u.full_name || '' : '';
  const title = d.title || '(untitled)';
  const lithology = u && (u.geomaterial_std || u.geomaterial);
  const desc = u?.description
    ? (u.description.length > MAX_DESC ? `${u.description.slice(0, MAX_DESC)}…` : u.description) : '';
  return (
    <details className={hit ? 'hit' : undefined} open={open}>
      <summary>
        {f.unit_code != null && f.unit_code !== '' && <><span className="code">{f.unit_code}</span>{' '}</>}
        {name || title}
      </summary>
      {name && <div className="meta">{title}</div>}
      <div className="meta"><DatasetMeta d={d} sourceLayer={f.source_layer} />{f.distance > 0 ? ' · nearest polygon' : ''}</div>
      {u && (u.age || lithology || u.description_source) && (
        <div className="meta">
          {u.age && <Chip title="age">{u.age}</Chip>}
          {lithology && <Chip title="lithology">{lithology}</Chip>}
          <SourceBadge source={u.description_source} />
        </div>
      )}
      {desc && <div className="desc">{desc}</div>}
      {desc && <BorrowedNote from={u?.description_from} />}
      {others.length > 0 && (
        <div className="meta also">
          Also on {plural(others.length, 'neighbouring map')}
          {open ? ', highlighted' : ''}: {others.map((m) => m.dataset.title || '(untitled)').join(', ')}
        </div>
      )}
      <details className="attrs-box" open={!u}>
        <summary>Source attributes ({Object.keys(f.attrs || {}).length})</summary>
        <AttrsTable attrs={f.attrs} unitColumn={d.unit_column} />
      </details>
    </details>
  );
}

export function PopupBody({ content, isHit, onZoomIn }: {
  content: PopupContent;
  isHit(datasetId: string, code: string | null): boolean;
  onZoomIn(zoom: number): void;
}) {
  switch (content.kind) {
    case 'loading':
      return <div className="meta">Loading…</div>;
    case 'error':
      return <div className="meta">Error: {content.message}</div>;
    case 'outlines':
      return <>{content.items.map((o) => (
        <details open key={o.dataset_id}>
          <summary>{o.title || '(untitled)'}</summary>
          <div className="meta">
            {o.map_scale ? `${scaleText(o.map_scale)} · ` : ''}
            {plural(o.feature_count || 0, 'polygon')}, drawn from zoom {o.minzoom}
          </div>
          <button type="button" className="zoom-ds" onClick={() => onZoomIn(o.minzoom)}>Zoom in</button>
        </details>
      ))}</>;
    case 'features': {
      const fs = content.data.features;
      if (!fs.length) return <div className="meta">No feature found here.</div>;
      return <>
        {fs.length > 1 && <div className="meta">{fs.length} features here</div>}
        {fs.map((f, i) => (
          <FeatureSection key={`${f.dataset.id}-${i}`} f={f} open={i === 0}
                          hit={isHit(f.dataset.id, f.unit_code)} />
        ))}
      </>;
    }
  }
}
