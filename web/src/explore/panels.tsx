// The results panel: what the page says before anything is asked, a box's
// report, and unit search results. Every map is cited by title, authors,
// publisher, date and source page wherever its data shows (#182).

import type { ReactNode } from 'react';

import type {
  Report, ReportDataset, ReportUnit, ReportUnitGroup, Unit, UnitSearchResults,
} from '../api/types';
import { BorrowedNote, Chip, DatasetMeta, SourceBadge, SourceLink } from './bits';
import { plural, scaleText } from './format';
import { unitFeatureCount, unitTargets } from './hits';
import type { TilesState } from './useGeologyMap';

const UNITS_SHOWN = 12;

/** Before anything is asked. Signed out, `prompt` says what an account adds. */
export function IdlePanel({ tiles, note, signedIn = true, prompt }: {
  tiles: TilesState; note?: string; signedIn?: boolean; prompt?: ReactNode;
}) {
  const info = tiles.status === 'ready' ? tiles.info : null;
  return <>
    {tiles.status === 'error' && <div className="empty notice">{tiles.message}</div>}
    {note && <div className="empty notice">{note}</div>}
    <div className="empty">
      {signedIn
        ? 'Draw a bounding box to list the maps in it, search unit descriptions, or click a polygon '
          + 'for its unit and attributes.'
        : 'Click a polygon for its unit: its name, age and lithology, and its description where '
          + 'the source’s terms allow.'}
    </div>
    {prompt}
    <div className="meta spaced">
      Each map is drawn from a zoom set by its scale (1:24,000 quads from zoom 10); below that its
      outline shows where it is. Where maps overlap, turn one off under Maps, at the top right, to
      see the one beneath.
    </div>
    {info?.features != null && (
      <div className="meta spaced">
        {plural(info.datasets, 'map')}, {plural(info.features, 'polygon')}; tiles built{' '}
        {String(info.built_at).slice(0, 10)}.
      </div>
    )}
  </>;
}

function UnitRows({ d, units, offset, active, onRow, mapsOf }: {
  d: ReportDataset; units: ReportUnit[]; offset: number; active: string | null;
  onRow?(d: ReportDataset, u: ReportUnit, key: string): void;
  /** Group id -> how many of the box's maps the unit is on. */
  mapsOf: Map<number, number>;
}) {
  return <table className={`units${onRow ? ' pickable' : ''}`}><tbody>{units.map((u, j) => {
    const key = `${d.id}:${j + offset}`;
    const maps = u.group_id != null ? mapsOf.get(u.group_id) ?? 0 : 0;
    return (
      <tr key={key} className={active === key ? 'active' : undefined}
          onClick={onRow && (() => onRow(d, u, key))}>
        <td><span className="code">{u.unit_code}</span></td>
        <td title={u.description_from?.label}>
          {u.name || ''}{u.description_from && <sup className="borrowed">†</sup>}
          {maps > 1 && <span className="also" title="The same unit on other maps in this box">
            {' '}· on {maps} maps</span>}
        </td>
        <td className="n">{u.feature_count.toLocaleString()}</td>
      </tr>
    );
  })}</tbody></table>;
}

/** Units on several of the box's maps, each once (#222). */
function GroupRows({ groups, active, onGroup }: {
  groups: ReportUnitGroup[]; active: string | null;
  onGroup?(g: ReportUnitGroup, key: string): void;
}) {
  return <table className={`units${onGroup ? ' pickable' : ''}`}><tbody>{groups.map((g) => {
    const key = `group:${g.group_id}`;
    const titles = g.maps.map((m) => m.title || '(untitled)').join('\n');
    return (
      <tr key={key} className={active === key ? 'active' : undefined}
          onClick={onGroup && (() => onGroup(g, key))}>
        <td><span className="code">{g.unit_code_norm}</span></td>
        <td>{g.name || ''} <span className="also" title={titles}>· {plural(g.maps.length, 'map')}</span></td>
        <td className="n">{g.feature_count.toLocaleString()}</td>
      </tr>
    );
  })}</tbody></table>;
}

/** A box's report. On the map, `onZoom` and `onRow` make the titles zoom to
 *  their map and the units highlight; without them (the report page), the
 *  list is only to read. */
export function ReportPanel({ data, activeRow = null, onZoom, onRow, onGroup }: {
  data: Report; activeRow?: string | null;
  onZoom?(d: ReportDataset): void;
  onRow?(d: ReportDataset, u: ReportUnit, key: string): void;
  onGroup?(g: ReportUnitGroup, key: string): void;
}) {
  const ds = data.datasets;
  if (!ds.length) return <div className="empty">No maps intersect this box.</div>;
  const total = ds.reduce((n, d) => n + d.feature_count_in_bbox, 0);
  // Reports saved before unit groups (#222) have no unit_groups.
  const groups = (data.unit_groups ?? []).filter((g) => g.maps.length > 1);
  const mapsOf = new Map(groups.map((g) => [g.group_id, g.maps.length]));
  return <>
    <div className="meta spaced-below">
      {plural(ds.length, 'map')}, {plural(total, 'polygon')} in this box.
      {onRow && ' Click a unit to highlight it, a title to zoom to the map, or the map for a '
        + 'polygon\'s attributes.'}
    </div>
    {groups.length > 0 && (
      <div className="ds groups">
        <h3>Units on several maps</h3>
        <div className="meta">
          Each is one unit that its publisher mapped on neighbouring maps, with its polygons summed over them.
        </div>
        <GroupRows groups={groups.slice(0, UNITS_SHOWN)} active={activeRow} onGroup={onGroup} />
        {groups.length > UNITS_SHOWN && (
          <details><summary className="meta">{groups.length - UNITS_SHOWN} more</summary>
            <GroupRows groups={groups.slice(UNITS_SHOWN)} active={activeRow} onGroup={onGroup} />
          </details>
        )}
      </div>
    )}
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
          {head.length > 0 && <UnitRows d={d} units={head} offset={0} active={activeRow} onRow={onRow}
                                        mapsOf={mapsOf} />}
          {rest.length > 0 && (
            <details><summary className="meta">{rest.length} more</summary>
              <UnitRows d={d} units={rest} offset={UNITS_SHOWN} active={activeRow} onRow={onRow}
                        mapsOf={mapsOf} />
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
  const others = u.group ? u.group.members.slice(1) : [];
  const polygons = unitFeatureCount(u);
  const hasFeatures = unitTargets(u).length > 0;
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
        {!!polygons && (
          <Chip title={others.length ? 'polygons carrying this unit\'s code, on all its maps'
                                     : 'polygons carrying this unit\'s code'}>{plural(polygons, 'polygon')}</Chip>
        )}
        {!hasFeatures && <Chip title="no polygon in this dataset carries this unit's code">no polygons</Chip>}
      </div>
      {/* The API escapes the description and adds only <mark> (search.py, snippet_html). */}
      {u.snippet_html && <div className="snippet" dangerouslySetInnerHTML={{ __html: u.snippet_html }} />}
      <BorrowedNote from={u.description_from} />
      <div className="meta">{d.title || '(untitled)'}{' · '}<DatasetMeta d={d} /></div>
      {others.length > 0 && (
        <div className="meta also" title={others.map((m) => m.dataset.title || '(untitled)').join('\n')}>
          Also on {plural(others.length, 'neighbouring map')}:{' '}
          {others.map((m) => m.dataset.title || '(untitled)').join(', ')}
        </div>
      )}
      {/* A unit each map describes in its own words (#220's same_unit): only
          the best match's text shows here. */}
      {u.group && u.group.text_variants > 1 && (
        <div className="meta also">
          Its maps describe it in {u.group.text_variants} different texts; this is the one that
          matched. Click the unit on another map for that map&rsquo;s own.
        </div>
      )}
    </div>
  );
}

export function UnitsPanel({ data, active, onFocus }: {
  data: UnitSearchResults; active: number | null; onFocus(i: number): void;
}) {
  const units = data.units;
  const where = data.bbox ? ' in this box' : '';
  if (!units.length) return <div className="empty">No units match “{data.q}”{where}.</div>;
  const shown = units.filter((u) => unitTargets(u).length > 0).length;
  return <>
    <div className="meta spaced-below">
      {units.length}{units.length === data.limit ? '+' : ''} units match “{data.q}”{where}; the {shown}
      {' '}with polygons are highlighted. Click one to zoom to it.
    </div>
    {units.map((u, i) => <UnitCard key={u.id} u={u} active={active === i} onClick={() => onFocus(i)} />)}
  </>;
}
