// The results panel: what the page says before anything is asked, a box's
// report, and unit search results. Every map is cited by title, authors,
// publisher, date and source page wherever its data shows (#182).

import type { Report, ReportDataset, ReportUnit, Unit, UnitSearchResults } from '../api/types';
import { BorrowedNote, Chip, DatasetMeta, SourceBadge, SourceLink } from './bits';
import { plural, scaleText } from './format';
import type { TilesState } from './useGeologyMap';

const UNITS_SHOWN = 12;

export function IdlePanel({ tiles, note }: { tiles: TilesState; note?: string }) {
  const info = tiles.status === 'ready' ? tiles.info : null;
  return <>
    {tiles.status === 'error' && <div className="empty notice">{tiles.message}</div>}
    {note && <div className="empty notice">{note}</div>}
    <div className="empty">
      Draw a bounding box to list the maps in it, search unit descriptions, or click a polygon for
      its unit and attributes.
    </div>
    <div className="meta spaced">
      Each map is drawn from a zoom set by its scale (1:24,000 quads from zoom 10); below that its
      outline shows where it is.
    </div>
    {info?.features != null && (
      <div className="meta spaced">
        {plural(info.datasets, 'map')}, {plural(info.features, 'polygon')}; tiles built{' '}
        {String(info.built_at).slice(0, 10)}.
      </div>
    )}
  </>;
}

function UnitRows({ d, units, offset, active, onRow }: {
  d: ReportDataset; units: ReportUnit[]; offset: number; active: string | null;
  onRow?(d: ReportDataset, u: ReportUnit, key: string): void;
}) {
  return <table className={`units${onRow ? ' pickable' : ''}`}><tbody>{units.map((u, j) => {
    const key = `${d.id}:${j + offset}`;
    return (
      <tr key={key} className={active === key ? 'active' : undefined}
          onClick={onRow && (() => onRow(d, u, key))}>
        <td><span className="code">{u.unit_code}</span></td>
        <td title={u.description_from?.label}>{u.name || ''}{u.description_from && <sup className="borrowed">†</sup>}</td>
        <td className="n">{u.feature_count.toLocaleString()}</td>
      </tr>
    );
  })}</tbody></table>;
}

/** A box's report. On the map, `onZoom` and `onRow` make the titles zoom to
 *  their map and the units highlight; without them (the report page), the
 *  list is only to read. */
export function ReportPanel({ data, activeRow = null, onZoom, onRow }: {
  data: Report; activeRow?: string | null;
  onZoom?(d: ReportDataset): void;
  onRow?(d: ReportDataset, u: ReportUnit, key: string): void;
}) {
  const ds = data.datasets;
  if (!ds.length) return <div className="empty">No maps intersect this box.</div>;
  const total = ds.reduce((n, d) => n + d.feature_count_in_bbox, 0);
  return <>
    <div className="meta spaced-below">
      {plural(ds.length, 'map')}, {plural(total, 'polygon')} in this box.
      {onRow && ' Click a unit to highlight it, a title to zoom to the map, or the map for a '
        + 'polygon\'s attributes.'}
    </div>
    {ds.map((d) => {
      const head = d.units.slice(0, UNITS_SHOWN), rest = d.units.slice(UNITS_SHOWN);
      const title = d.title || '(untitled)';
      return (
        <div className="ds" key={d.id}>
          <h3>{onZoom
            ? <button type="button" className="link zoom" title="Zoom to this map" onClick={() => onZoom(d)}>
                {title}
              </button>
            : title}</h3>
          <div className="meta">
            <Chip>{d.classification}</Chip>
            {d.map_scale && <Chip>{scaleText(d.map_scale)}</Chip>}
            {d.publication_date && <Chip>{d.publication_date}</Chip>}
          </div>
          {d.authors && <div className="meta">{d.authors}</div>}
          {d.publisher && <div className="meta">{d.publisher}{d.series ? `, ${d.series}` : ''}</div>}
          <div>
            <span className="count">{d.feature_count_in_bbox.toLocaleString()}</span> features in box
            {d.units.length > 0 && `, ${plural(d.units.length, 'unit')}`}
          </div>
          {head.length > 0 && <UnitRows d={d} units={head} offset={0} active={activeRow} onRow={onRow} />}
          {rest.length > 0 && (
            <details><summary className="meta">{rest.length} more</summary>
              <UnitRows d={d} units={rest} offset={UNITS_SHOWN} active={activeRow} onRow={onRow} />
            </details>
          )}
          <div><SourceLink url={d.source_url}>source page</SourceLink></div>
        </div>
      );
    })}
  </>;
}

function UnitCard({ u, active, onClick }: { u: Unit; active: boolean; onClick(): void }) {
  const d = u.dataset;
  return (
    <div className={`unit${active ? ' active' : ''}`} role="button" tabIndex={0} onClick={onClick}
         onKeyDown={(e) => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); onClick(); } }}>
      <h3><span className="code">{u.unit_code || u.unit_code_norm}</span> {u.name || u.full_name || ''}</h3>
      <div className="meta">
        <SourceBadge source={u.description_source} />
        {u.extraction_confidence != null && (
          <Chip title="extraction confidence">{Math.round(u.extraction_confidence * 100)}%</Chip>
        )}
        {u.age && <Chip>{u.age}</Chip>}
        {u.geomaterial && <Chip>{u.geomaterial}</Chip>}
        {!!u.feature_count && (
          <Chip title="polygons carrying this unit's code">{plural(u.feature_count, 'polygon')}</Chip>
        )}
        {!u.has_features && <Chip title="no polygon in this dataset carries this unit's code">no polygons</Chip>}
      </div>
      {/* The API escapes the description and adds only <mark> (search.py, snippet_html). */}
      {u.snippet_html && <div className="snippet" dangerouslySetInnerHTML={{ __html: u.snippet_html }} />}
      <BorrowedNote from={u.description_from} />
      <div className="meta">{d.title || '(untitled)'}{' · '}<DatasetMeta d={d} /></div>
    </div>
  );
}

export function UnitsPanel({ data, active, onFocus }: {
  data: UnitSearchResults; active: number | null; onFocus(i: number): void;
}) {
  const units = data.units;
  const where = data.bbox ? ' in this box' : '';
  if (!units.length) return <div className="empty">No units match “{data.q}”{where}.</div>;
  const shown = units.filter((u) => u.has_features).length;
  return <>
    <div className="meta spaced-below">
      {units.length}{units.length === data.limit ? '+' : ''} units match “{data.q}”{where}; the {shown}
      {' '}with polygons are highlighted. Click one to zoom to it.
    </div>
    {units.map((u, i) => <UnitCard key={u.id} u={u} active={active === i} onClick={() => onFocus(i)} />)}
  </>;
}
