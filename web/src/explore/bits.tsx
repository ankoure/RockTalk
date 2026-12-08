// Pieces shared by the panel and the popups.

import { useEffect, useState, type ReactNode } from 'react';

import type { DescriptionFrom, DescriptionSource } from '../api/types';
import { safeUrl, scaleText, yearOf } from './format';

const SOURCE_BADGE: Record<DescriptionSource, [label: string, kind: 'trusted' | 'derived' | 'machine']> = {
  gems_dmu: ['GeMS DMU', 'trusted'],
  lookup_table: ['lookup table', 'trusted'],
  attribute: ['attribute', 'trusted'],
  manual: ['manual', 'trusted'],
  fgdc_metadata: ['FGDC metadata', 'derived'],
  pdf_text: ['PDF text', 'derived'],
  doc_text: ['Word document', 'derived'],
  pdf_ocr: ['OCR', 'machine'],
  llm_extracted: ['LLM', 'machine'],
};

export const DESCRIPTION_SOURCES = Object.keys(SOURCE_BADGE) as DescriptionSource[];
/** Descriptions read by OCR or an LLM: "hide OCR/LLM" leaves them out. */
export const MACHINE_SOURCES = new Set<DescriptionSource>(['pdf_ocr', 'llm_extracted']);

export function SourceBadge({ source }: { source: DescriptionSource }) {
  const [label, kind] = SOURCE_BADGE[source] ?? [source, 'derived'];
  return <span className={`badge ${kind}`} title={`description source: ${source}`}>{label}</span>;
}

// Where a description's text came from, in a sentence's worth of words: the
// popup prints it, since a badge's colour and a tooltip don't reach everyone.
const SOURCE_NOTE: Record<DescriptionSource, string> = {
  gems_dmu: 'the map’s Description of Map Units table',
  lookup_table: 'a lookup table in the map’s data',
  attribute: 'the polygons’ own attributes',
  manual: 'the source, entered by hand',
  fgdc_metadata: 'the map’s FGDC metadata',
  pdf_text: 'the text of the map’s PDF',
  doc_text: 'a Word document published with the map',
  pdf_ocr: 'OCR of a scanned sheet, so words may be misread',
  llm_extracted: 'the map’s documents, extracted by a language model, so it may contain errors',
};

/** "Description from the text of the map's PDF." */
export function SourceNote({ source }: { source: DescriptionSource | null | undefined }) {
  const note = source && SOURCE_NOTE[source];
  return note ? <div className="meta">Description from {note}.</div> : null;
}

// A description opens on this much of a long text; the rest is one click away.
const MAX_DESC = 600;

/** A unit's description in the source's words: all of it, the long ones
 *  behind "Show full description". */
export function Description({ text }: { text: string }) {
  const [full, setFull] = useState(false);
  const long = text.length > MAX_DESC;
  return <>
    <div className={`desc${full ? ' full' : ''}`}>{long && !full ? `${text.slice(0, MAX_DESC)}…` : text}</div>
    {long && (
      <button type="button" className="link-button" aria-expanded={full}
              onClick={(e) => { e.stopPropagation(); setFull(!full); }}>
        {full ? 'Show less' : 'Show full description'}
      </button>
    )}
  </>;
}

/** Copies `text()` and says so beside itself, for a few seconds. */
export function CopyButton({ text, children, className = 'link-button' }: {
  text(): string; children: ReactNode; className?: string;
}) {
  const [state, setState] = useState<'idle' | 'copied' | 'failed'>('idle');
  useEffect(() => {
    if (state === 'idle') return;
    const id = setTimeout(() => setState('idle'), 4000);
    return () => clearTimeout(id);
  }, [state]);
  const copy = (e: { stopPropagation(): void }) => {
    e.stopPropagation();   // inside a card that is itself clicked
    navigator.clipboard.writeText(text()).then(() => setState('copied'), () => setState('failed'));
  };
  return <>
    <button type="button" className={className} onClick={copy}>{children}</button>
    <span role="status">{state === 'copied' ? ' Copied.' : state === 'failed' ? ' Couldn’t copy.' : ''}</span>
  </>;
}

/** A map's citation, with a button that copies it: on every record of a
 *  map, so what is read can be cited from where it is read. */
export function Citation({ text }: { text: string }) {
  return <div className="meta cite">{text}{' '}<CopyButton text={() => text}>Copy citation</CopyButton></div>;
}

/** `title` names what the chip's value is ("age"): a tooltip, and read out
 *  before the value. */
export function Chip({ title, children }: { title?: string; children: ReactNode }) {
  return (
    <span className="chip" title={title}>
      {title && <span className="visually-hidden">{title}: </span>}{children}
    </span>
  );
}

/** A link to the source map's page, if it has an http(s) one. */
export function SourceLink({ url, children = 'source' }: { url: string | null | undefined;
                                                         children?: ReactNode }) {
  const href = safeUrl(url);
  return href
    ? <a href={href} target="_blank" rel="noopener noreferrer" onClick={(e) => e.stopPropagation()}>{children}</a>
    : null;
}

/** "1:24,000 · 1998 · surficial · layer X · source" for a dataset. `cited`:
 *  its citation is on the same record and gives the scale and year, so this
 *  line leaves them out. */
export function DatasetMeta({ d, sourceLayer, cited = false }: {
  d: { map_scale: string | null; publication_date: string | null; classification: string;
       source_url: string | null };
  sourceLayer?: string | null;
  cited?: boolean;
}) {
  const parts = [!cited && d.map_scale ? scaleText(d.map_scale) : '', cited ? '' : yearOf(d.publication_date),
                 d.classification || '', sourceLayer ? `layer ${sourceLayer}` : ''].filter(Boolean);
  const link = safeUrl(d.source_url);
  return <>{parts.join(' · ')}{link && <>{parts.length ? ' · ' : ''}<SourceLink url={link} /></>}</>;
}

const BORROWED_VIA: Record<DescriptionFrom['via'], string> = {
  group: "this map names the unit, and the name agrees with the other map's",
  seam: 'its polygons continue across the shared map edge into the same code',
};

/** "Description from Open-File Report 22-15D, a neighboring map" (#224): this
 * map has no description of its own for the unit, so the API shows the same
 * unit's from a neighboring map by the same publisher. */
export function BorrowedNote({ from }: { from: DescriptionFrom | null | undefined }) {
  if (!from) return null;
  return (
    <div className="meta borrowed">
      {from.label}{safeUrl(from.dataset.source_url) && <> · <SourceLink url={from.dataset.source_url} /></>}
      {/* Why it is taken for the same unit: said, not left to a tooltip. */}
      {BORROWED_VIA[from.via] && <>. Taken as the same unit because {BORROWED_VIA[from.via]}.</>}
    </div>
  );
}
