// Pieces shared by the panel and the popups.

import type { ReactNode } from 'react';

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

export function Chip({ title, children }: { title?: string; children: ReactNode }) {
  return <span className="chip" title={title}>{children}</span>;
}

/** A link to the source map's page, if it has an http(s) one. */
export function SourceLink({ url, children = 'source' }: { url: string | null | undefined;
                                                         children?: ReactNode }) {
  const href = safeUrl(url);
  return href
    ? <a href={href} target="_blank" rel="noopener noreferrer" onClick={(e) => e.stopPropagation()}>{children}</a>
    : null;
}

/** "1:24,000 · 1998 · surficial · layer X · source" for a dataset. */
export function DatasetMeta({ d, sourceLayer }: {
  d: { map_scale: string | null; publication_date: string | null; classification: string;
       source_url: string | null };
  sourceLayer?: string | null;
}) {
  const parts = [d.map_scale ? scaleText(d.map_scale) : '', yearOf(d.publication_date),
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
    <div className="meta borrowed" title={`The same unit: ${BORROWED_VIA[from.via] ?? from.via}`}>
      {from.label}{safeUrl(from.dataset.source_url) && <> · <SourceLink url={from.dataset.source_url} /></>}
    </div>
  );
}
