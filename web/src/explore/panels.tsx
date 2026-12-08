// The results panel: what the page says before anything is asked, a box's
// report, and unit search results. Every map is cited by title, authors,
// publisher, date and source page wherever its data shows (#182).

import { Fragment, useId, useState, type ReactNode } from 'react';

import type {
  Report, ReportDataset, ReportUnit, ReportUnitGroup, Unit, UnitSearchResults,
} from '../api/types';
import { BorrowedNote, Chip, Citation, CopyButton, DatasetMeta, SourceBadge, SourceLink, SourceNote } from './bits';
import { citationOf, plural } from './format';
import { unitFeatureCount, unitTargets } from './hits';
import type { UnitFiles } from './unitFiles';
import { UnitText } from './UnitText';
import type { TilesState } from './useGeologyMap';

const UNITS_SHOWN = 12;

/** What the columns of a units table are; with the maps' files, a first one
 *  holds each row's "read the description" button. */
const unitsHead = (readable: boolean) => (
  <thead><tr>
    {readable && <th scope="col" className="read">Description</th>}
    <th scope="col">Unit</th><th scope="col">Name</th><th scope="col" className="n">Polygons</th>
  </tr></thead>
);

/** A click that ended a drag across the record's text: the reader was
 *  selecting words to copy, not picking the record. (A key press has no
 *  drag: `detail` is 0.) */
const selectedText = (e: { detail: number; currentTarget: Element }) => {
  if (e.detail === 0) return false;
  const sel = window.getSelection();
  return !!sel && !sel.isCollapsed && sel.toString().trim() !== '' && sel.containsNode(e.currentTarget, true);
};

/** Opens a row to its map's description, without picking the row. */
function ReadButton({ open, controls, what, onToggle }: {
  open: boolean; controls: string; what: string; onToggle(): void;
}) {
  return (
    <button type="button" className="row-read" aria-expanded={open} aria-controls={controls}
            aria-label={`${open ? 'Hide' : 'Read'} description of ${what}`}
            onClick={(e) => { e.stopPropagation(); onToggle(); }}>
      <svg viewBox="0 0 10 10" width="10" height="10" aria-hidden="true">
        <path d="M3 1.5 7 5 3 8.5" fill="none" stroke="currentColor" strokeWidth="1.5" />
      </svg>
      {/* Under the column's heading, "Description": the same words as a card's "Read description". */}
      {open ? 'Hide' : 'Read'}
    </button>
  );
}

/** "Zoom to", on the record that is picked: picking highlights and leaves the
 *  map where it is, and this goes there. `go` answers false where there was
 *  nowhere to go. */
function ZoomLink({ go, children = 'Zoom to' }: { go(): Promise<boolean> | void; children?: ReactNode }) {
  const [state, setState] = useState<'idle' | 'busy' | 'failed'>('idle');
  return <>
    <button type="button" className="link-button zoom-to" disabled={state === 'busy'}
            onClick={(e) => {
              e.stopPropagation();   // not a pick of the record it sits in
              const going = go();
              if (!going) return;
              setState('busy');
              going.then((ok) => setState(ok ? 'idle' : 'failed'), () => setState('failed'));
            }}>
      {children}
    </button>
    <span role="status">{state === 'failed' ? ' Couldn’t find where it is.' : ''}</span>
  </>;
}

/** Which rows of a table are open, by key. */
function useOpenRows(): [(key: string) => boolean, (key: string) => void] {
  const [open, setOpen] = useState<ReadonlySet<string>>(new Set());
  return [(key) => open.has(key), (key) => {
    const next = new Set(open);
    if (!next.delete(key)) next.add(key);
    setOpen(next);
  }];
}

/** Maps turned off under Maps, and the way to turn some back on: a result on
 *  one of them is listed all the same, and says why the map shows nothing. */
export interface MapsOff { hidden: ReadonlySet<string>; onShow(ids: string[]): void }

function OffNote({ ids, children, off }: { ids: string[]; children: ReactNode; off: MapsOff }) {
  return (
    <div className="meta off-note">
      {children}{' '}
      <button type="button" className="link-button"
              onClick={(e) => { e.stopPropagation(); off.onShow(ids); }}>
        {ids.length > 1 ? 'Turn them on' : 'Turn it on'}
      </button>
    </div>
  );
}

/** Before anything is asked. Signed out, `prompt` says what an account adds. */
export function IdlePanel({ tiles, note, signedIn = true, prompt }: {
  tiles: TilesState; note?: string; signedIn?: boolean; prompt?: ReactNode;
}) {
  const info = tiles.status === 'ready' ? tiles.info : null;
  return <>
    {/* The map says whether its tiles are loading or failed (ExplorePage.tsx): on a
        phone this panel starts closed. */}
    {note && <div className="empty notice">{note}</div>}
    <div className="empty">
      {signedIn
        ? 'Draw a box to list the maps in it, search unit descriptions, or click a polygon '
          + 'for its unit and attributes.'
        : 'Click a polygon for its unit: its name, age and lithology, and its description where '
          + 'the source’s terms allow.'}
    </div>
    {prompt}
    <div className="meta spaced">
      Detailed maps appear as you zoom in; until then an outline shows where each one is. Where maps overlap, turn one off under Maps, at the top right, to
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

function UnitRows({ d, units, offset, active, onRow, onZoomRow, mapsOf, files }: {
  d: ReportDataset; units: ReportUnit[]; offset: number; active: string | null;
  onRow?(d: ReportDataset, u: ReportUnit, key: string): void;
  onZoomRow?(d: ReportDataset, u: ReportUnit): Promise<boolean>;
  /** Group id -> how many of the box's maps the unit is on. */
  mapsOf: Map<number, number>;
  files?: UnitFiles | null;
}) {
  const [isOpen, toggle] = useOpenRows();
  const id = useId();
  return <table className={`units${onRow ? ' pickable' : ''}`}>{unitsHead(!!files)}<tbody>{units.map((u, j) => {
    const key = `${d.id}:${j + offset}`;
    const maps = u.group_id != null ? mapsOf.get(u.group_id) ?? 0 : 0;
    // A code the map has no unit for has nothing to read.
    const readable = !!files && (u.unit_id != null || !!u.description_from);
    const textId = `${id}-${j + offset}`;
    return <Fragment key={key}>
      <tr className={active === key ? 'active' : undefined}
          onClick={onRow && ((e) => { if (!selectedText(e)) onRow(d, u, key); })}>
        {files && <td className="read">{readable && (
          <ReadButton open={isOpen(key)} controls={textId} what={`${u.unit_code} ${u.name || ''}`.trim()}
                      onToggle={() => toggle(key)} />
        )}</td>}
        {/* A real button, for the keyboard: its click reaches the row's handler. */}
        <td>{onRow
          ? <button type="button" className="row-pick" aria-pressed={active === key}
                    aria-label={`Highlight ${u.unit_code} ${u.name || ''}`.trim()}>
              <span className="code">{u.unit_code}</span>
            </button>
          : <span className="code">{u.unit_code}</span>}</td>
        <td>
          {u.name || ''}
          {/* The key is under the table (ReportPanel). */}
          {u.description_from && <sup className="borrowed" aria-hidden="true">†</sup>}
          {u.description_from && <span className="visually-hidden"> (described on a neighbouring map)</span>}
          {maps > 1 && <span className="also">{' '}· on {maps} of this box’s maps</span>}
          {active === key && onZoomRow && <>{' · '}<ZoomLink go={() => onZoomRow(d, u)} /></>}
        </td>
        <td className="n">{u.feature_count.toLocaleString()}</td>
      </tr>
      {files && readable && isOpen(key) && (
        <tr className="row-text"><td colSpan={4} id={textId}>
          <UnitText files={files} datasetId={d.id} codes={[u.unit_code]} citation={citationOf(d)} />
        </td></tr>
      )}
    </Fragment>;
  })}</tbody></table>;
}

/** Units on several of the box's maps, each once (#222). */
function GroupRows({ groups, active, onGroup, onZoomGroup, files }: {
  groups: ReportUnitGroup[]; active: string | null;
  onGroup?(g: ReportUnitGroup, key: string): void;
  onZoomGroup?(g: ReportUnitGroup): Promise<boolean>;
  files?: UnitFiles | null;
}) {
  const [isOpen, toggle] = useOpenRows();
  const id = useId();
  return <table className={`units${onGroup ? ' pickable' : ''}`}>{unitsHead(!!files)}<tbody>{groups.map((g) => {
    const key = `group:${g.group_id}`;
    const textId = `${id}-${g.group_id}`;
    return <Fragment key={key}>
      <tr className={active === key ? 'active' : undefined}
          onClick={onGroup && ((e) => { if (!selectedText(e)) onGroup(g, key); })}>
        {files && <td className="read">
          <ReadButton open={isOpen(key)} controls={textId} what={`${g.unit_code_norm} ${g.name || ''}`.trim()}
                      onToggle={() => toggle(key)} />
        </td>}
        <td>{onGroup
          ? <button type="button" className="row-pick" aria-pressed={active === key}
                    aria-label={`Highlight ${g.unit_code_norm} ${g.name || ''}`.trim()}>
              <span className="code">{g.unit_code_norm}</span>
            </button>
          : <span className="code">{g.unit_code_norm}</span>}</td>
        <td>
          {g.name || ''}
          {/* Which maps: opened without picking the row. */}
          <details className="row-maps" onClick={(e) => e.stopPropagation()}>
            <summary>{plural(g.maps.length, 'map')}</summary>
            <ul>{g.maps.map((m, i) => <li key={i}>{m.title || '(untitled)'}</li>)}</ul>
          </details>
          {active === key && onZoomGroup && <>{' · '}<ZoomLink go={() => onZoomGroup(g)} /></>}
        </td>
        <td className="n">{g.feature_count.toLocaleString()}</td>
      </tr>
      {/* Each map's own words: neighbouring maps often word one unit differently. */}
      {files && isOpen(key) && (
        <tr className="row-text"><td colSpan={4} id={textId}>
          {g.maps.map((m) => (
            <div className="row-map-text" key={m.dataset_id}>
              <div className="row-map-title">{m.title || '(untitled)'}</div>
              <UnitText files={files} datasetId={m.dataset_id} codes={m.unit_codes} />
            </div>
          ))}
        </td></tr>
      )}
    </Fragment>;
  })}</tbody></table>;
}

/** The key to a table's daggers: where each borrowed description is from. */
const borrowedFrom = (units: ReportUnit[]) =>
  [...new Set(units.map((u) => u.description_from?.label).filter((l): l is string => !!l))];

/** A box's report. On the map, a unit's row is picked to highlight it
 *  (`onRow`, `onGroup`), the picked row has "Zoom to" (`onZoomRow`,
 *  `onZoomGroup`), and each map has "Zoom to map" (`onZoom`); without them
 *  (the report page), the list is only to read. */
export function ReportPanel({ data, activeRow = null, onZoom, onRow, onGroup, onZoomRow, onZoomGroup, off, files,
                              saved = false }: {
  data: Report; activeRow?: string | null; off?: MapsOff;
  onZoomRow?(d: ReportDataset, u: ReportUnit): Promise<boolean>;
  onZoomGroup?(g: ReportUnitGroup): Promise<boolean>;
  /** The maps' unit files: with them, a unit's row opens to its description. */
  files?: UnitFiles | null;
  /** A report run earlier: the descriptions are today's, and it says so. */
  saved?: boolean;
  onZoom?(d: ReportDataset): void;
  onRow?(d: ReportDataset, u: ReportUnit, key: string): void;
  onGroup?(g: ReportUnitGroup, key: string): void;
}) {
  const ds = data.datasets;
  if (!ds.length) {
    return (
      <div className="empty">
        No maps intersect this box. Try a larger box, or any classification if one is chosen.
      </div>
    );
  }
  const total = ds.reduce((n, d) => n + d.feature_count_in_bbox, 0);
  // Reports saved before unit groups (#222) have no unit_groups.
  const groups = (data.unit_groups ?? []).filter((g) => g.maps.length > 1);
  const mapsOf = new Map(groups.map((g) => [g.group_id, g.maps.length]));
  return <>
    {/* What the box holds, and the thing to take away: every map's citation,
        one to a line (each card has its own). The maps follow at once. */}
    <div className="report-head">
      <strong>{plural(ds.length, 'map')}, {plural(total, 'polygon')} in this box</strong>
      {ds.length > 1 && (
        <span className="report-copy">
          <CopyButton className="secondary" text={() => ds.map(citationOf).join('\n')}>
            Copy all {ds.length} citations
          </CopyButton>
        </span>
      )}
    </div>
    {files && saved && (
      <div className="meta spaced-below">
        Descriptions are as today’s map files give them, which may be newer than this report.
      </div>
    )}
    {groups.length > 0 && (
      <div className="ds groups">
        <h3>Units on several maps</h3>
        <div className="meta">
          Each is one unit that its publisher mapped on neighbouring maps, with its polygons summed over them.
        </div>
        <GroupRows groups={groups.slice(0, UNITS_SHOWN)} active={activeRow} onGroup={onGroup}
                   onZoomGroup={onZoomGroup} files={files} />
        {groups.length > UNITS_SHOWN && (
          <details><summary className="meta">{groups.length - UNITS_SHOWN} more</summary>
            <GroupRows groups={groups.slice(UNITS_SHOWN)} active={activeRow} onGroup={onGroup}
                       onZoomGroup={onZoomGroup} files={files} />
          </details>
        )}
      </div>
    )}
    {ds.map((d) => {
      const head = d.units.slice(0, UNITS_SHOWN), rest = d.units.slice(UNITS_SHOWN);
      const title = d.title || '(untitled)';
      return (
        <div className="ds" key={d.id}>
          <h3>{title}</h3>
          <div className="meta">
            {/* The citation below gives the scale and the year. */}
            <Chip>{d.classification}</Chip>
          </div>
          {off?.hidden.has(d.id) && (
            <OffNote ids={[d.id]} off={off}>This map is turned off, so its polygons aren’t drawn.</OffNote>
          )}
          <Citation text={citationOf(d)} />
          <div>
            <span className="count">{d.feature_count_in_bbox.toLocaleString()}</span> polygons in box
            {d.units.length > 0 && `, ${plural(d.units.length, 'unit')}`}
          </div>
          {head.length > 0 && <UnitRows d={d} units={head} offset={0} active={activeRow} onRow={onRow}
                                        onZoomRow={onZoomRow} mapsOf={mapsOf} files={files} />}
          {rest.length > 0 && (
            <details><summary className="meta">{rest.length} more</summary>
              <UnitRows d={d} units={rest} offset={UNITS_SHOWN} active={activeRow} onRow={onRow}
                        onZoomRow={onZoomRow} mapsOf={mapsOf} files={files} />
            </details>
          )}
          {borrowedFrom(d.units).map((label) => <div className="meta" key={label}>† {label}</div>)}
          <div className="ds-links">
            {onZoom && <ZoomLink go={() => onZoom(d)}>Zoom to map</ZoomLink>}
            <SourceLink url={d.source_url} />
          </div>
        </div>
      );
    })}
  </>;
}

function UnitCard({ u, active, onClick, onZoom, off, files }: {
  u: Unit; active: boolean; onClick(): void; onZoom?(): Promise<boolean>; off?: MapsOff;
  /** The maps' files: the card can open to the full description. */
  files?: UnitFiles | null;
}) {
  const d = u.dataset;
  const [reading, setReading] = useState(false);
  const readId = useId();
  const codesOf = (m: { feature_codes?: string[] | null; unit_code?: string | null; unit_code_norm?: string | null }) =>
    [...(m.feature_codes ?? []), m.unit_code, m.unit_code_norm].filter((c): c is string => !!c);
  const members = u.group && u.group.members.length > 1 ? u.group.members : null;
  const others = u.group ? u.group.members.slice(1) : [];
  const polygons = unitFeatureCount(u);
  const targets = unitTargets(u);
  const hasFeatures = targets.length > 0;
  const offIds = off ? targets.map((t) => t.dataset_id).filter((id) => off.hidden.has(id)) : [];
  const heading = <><span className="code">{u.unit_code || u.unit_code_norm}</span> {u.name || u.full_name || ''}</>;
  return (
    // A unit with no polygons has nothing to show on the map: its card is read, not picked.
    <div className={`unit${active ? ' active' : ''}${hasFeatures ? ' pickable' : ''}`}
         onClick={hasFeatures ? (e) => { if (!selectedText(e)) onClick(); } : undefined}>
      {/* The title is the button, for the keyboard (the card holds a link too,
          which a button can't); its click reaches the card's handler. */}
      <h3>
        {hasFeatures
          ? <button type="button" className="link" aria-pressed={active}>{heading}</button>
          : <span>{heading}</span>}
        {active && onZoom && <span className="unit-zoom"><ZoomLink go={onZoom} /></span>}
      </h3>
      <div className="meta">
        <SourceBadge source={u.description_source} />
        {u.age && <Chip>{u.age}</Chip>}
        {u.geomaterial && <Chip>{u.geomaterial}</Chip>}
        {/* Counts are said in words: a chip is a fact the map states. */}
        {[
          polygons ? `${plural(polygons, 'polygon')}${others.length ? ` on ${others.length + 1} maps` : ''}` : '',
          hasFeatures ? '' : 'no polygons carry this code',
          u.extraction_confidence != null ? `${Math.round(u.extraction_confidence * 100)}% extraction confidence` : '',
        ].filter(Boolean).join(' · ')}
      </div>
      {/* The API escapes the description and adds only <mark> (search.py, snippet_html). */}
      {u.snippet_html && <div className="snippet" dangerouslySetInnerHTML={{ __html: u.snippet_html }} />}
      {/* While the card is open the text below says where it is from. */}
      {!reading && <SourceNote source={u.description_source} />}
      <BorrowedNote from={u.description_from} />
      {/* The snippet says why it matched; the whole of the map's words is one click away. */}
      {files && <>
        <button type="button" className="link-button read-more" aria-expanded={reading} aria-controls={readId}
                onClick={(e) => { e.stopPropagation(); setReading(!reading); }}>
          {reading ? 'Hide description' : 'Read description'}
        </button>
        {reading && (
          // Reading and selecting its text doesn't pick the card.
          <div className="unit-text" id={readId} onClick={(e) => e.stopPropagation()}>
            {members
              ? members.map((m) => (
                <div className="row-map-text" key={m.dataset.id}>
                  <div className="row-map-title">{m.dataset.title || '(untitled)'}</div>
                  <UnitText files={files} datasetId={m.dataset.id} codes={codesOf(m)} citation={citationOf(m.dataset)} />
                </div>))
              : <UnitText files={files} datasetId={d.id} codes={codesOf(u)} citation={citationOf(d)} chips={false}
                          onMap={hasFeatures} />}
          </div>
        )}
      </>}
      <Citation text={citationOf(d)} />
      <div className="meta"><DatasetMeta d={d} cited /></div>
      {off && offIds.length > 0 && (
        <OffNote ids={offIds} off={off}>
          {targets.length === 1 ? 'This map is turned off, so its polygons aren’t drawn.'
            : offIds.length === targets.length ? 'Its maps are turned off, so its polygons aren’t drawn.'
            : `${offIds.length} of its ${targets.length} maps ${offIds.length === 1 ? 'is' : 'are'} turned off.`}
        </OffNote>
      )}
      {others.length > 0 && (
        <div className="meta also">
          Also on {plural(others.length, 'neighbouring map')}:{' '}
          {others.map((m) => m.dataset.title || '(untitled)').join(', ')}
        </div>
      )}
      {/* A unit each map describes in its own words (#220's same_unit): only
          the best match's text shows here. */}
      {u.group && u.group.text_variants > 1 && (
        <div className="meta also">
          Its maps describe it in {u.group.text_variants} different texts; this is the one that
          matched.{files ? ' “Read description” has each map’s own.' : ' Click the unit on another map for that map’s own.'}
        </div>
      )}
    </div>
  );
}

/** `only`: the classification the page kept of the `fetched` matches the
 *  API sent (its search has no such filter). */
export function UnitsPanel({ data, active, onFocus, onZoom, only, off, onEverywhere, files }: {
  files?: UnitFiles | null;
  data: UnitSearchResults; active: number | null; onFocus(i: number): void; off?: MapsOff;
  /** Goes to a unit's polygons: the picked card's "Zoom to". */
  onZoom?(i: number): Promise<boolean>;
  only?: { classification: string; fetched: number };
  /** Searches the same words without the box: offered where the box has no match. */
  onEverywhere?(): void;
}) {
  const units = data.units;
  const where = data.bbox ? ' in this box' : '';
  if (!units.length) {
    return (
      <div className="empty">
        No units match “{data.q}”{where}. Check the spelling or try other words
        {data.bbox && onEverywhere
          ? <>, or{' '}
              <button type="button" className="link-button" onClick={onEverywhere}>search every map instead</button>
            </>
          : ''}.
        {only && ` None of the first ${only.fetched} matches is on a ${only.classification} map.`}
        {only && only.fetched === data.limit
          && ` The search stops at ${data.limit}, so later matches weren’t looked at: add a word${data.bbox ? '' : ' or draw a box'} to reach them.`}
      </div>
    );
  }
  const shown = units.filter((u) => unitTargets(u).length > 0).length;
  // The API stopped at its limit: there may be matches it didn't send.
  const stopped = (only?.fetched ?? units.length) === data.limit;
  const narrow = `add a word${data.bbox ? '' : ' or draw a box'}`;
  return <>
    <div className="meta spaced-below">
      {units.length}{stopped ? '+' : ''} units match “{data.q}”{where}.{' '}
      {!shown
        ? 'None has polygons on the map, so nothing is highlighted.'
        : active == null
        ? `The ${shown} with polygons are highlighted. Click one to highlight it alone.`
        : `Only ${units[active].unit_code || units[active].unit_code_norm || 'the chosen unit'} is highlighted. `
          + `Click it again to highlight all ${shown} with polygons.`}
      {only && ` These are the ${only.classification} maps’ among the first ${only.fetched} matches.`}
      {only && stopped && ` The search stops at ${data.limit}, so later matches weren’t looked at: ${narrow} to reach them.`}
      {!only && stopped && ` These are the first ${data.limit}: ${narrow} to narrow them.`}
    </div>
    {units.map((u, i) => (
      <UnitCard key={u.id} u={u} active={active === i} onClick={() => onFocus(i)} off={off}
                onZoom={onZoom && (() => onZoom(i))} files={files} />
    ))}
  </>;
}
