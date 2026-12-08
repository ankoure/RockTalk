// A unit's description in its map's own words, for a row of a box's report:
// read from the unit files beside the tiles (unitFiles.ts), so opening a row
// asks nothing of the API. A map's file is fetched once, when the first of
// its rows is opened.

import { useEffect, useState } from 'react';

import type { DescriptionSource } from '../api/types';
import { Chip, Description, SourceNote } from './bits';
import { whyText } from './format';
import type { DatasetEntry, UnitEntry, UnitFiles } from './unitFiles';

type Text =
  | { status: 'loading' }
  | { status: 'failed'; why: string }
  | { status: 'ready'; unit: UnitEntry | null; dataset: DatasetEntry | null; noFiles: boolean };

const ON_THE_MAP = 'Click one of the unit’s polygons on the map to read it.';

/** `codes`: the polygons' codes for the unit on this map; the first the
 *  map's file has is shown. */
export function UnitText({ files, datasetId, codes }: {
  files: UnitFiles; datasetId: string; codes: string[];
}) {
  const [text, setText] = useState<Text>({ status: 'loading' });
  const [tries, setTries] = useState(0);
  const codeKey = codes.join('\n');
  useEffect(() => {
    let gone = false;
    setText({ status: 'loading' });
    Promise.all([files.datasets(), files.units(datasetId)]).then(([all, units]) => {
      if (gone) return;
      const code = codeKey.split('\n').find((c) => units[c]);
      setText({ status: 'ready', unit: code != null ? units[code] : null,
                dataset: all?.[datasetId] ?? null, noFiles: !all });
    }, (e) => { if (!gone) setText({ status: 'failed', why: whyText(e) }); });
    return () => { gone = true; };
  }, [files, datasetId, codeKey, tries]);

  if (text.status === 'loading') return <div className="meta" role="status">Loading the description…</div>;
  if (text.status === 'failed') {
    return (
      <div className="meta" role="status">
        Couldn’t load this map’s descriptions: {text.why}.{' '}
        <button type="button" className="link-button" onClick={() => setTries(tries + 1)}>Try again</button>
      </div>
    );
  }
  const { unit: u, dataset: d, noFiles } = text;
  const lithology = u?.geomaterial || u?.lithology_text;
  const chips = (u?.age_text || lithology) && (
    <div className="meta">
      {u?.age_text && <Chip>{u.age_text}</Chip>}
      {lithology && <Chip>{lithology}</Chip>}
    </div>
  );
  if (u?.description) {
    return <>
      {chips}
      <Description text={u.description} />
      <SourceNote source={u.description_source as DescriptionSource | undefined} />
      {u.description_from && <div className="meta borrowed">{u.description_from.label}</div>}
    </>;
  }
  return <>
    {chips}
    <div className="meta">
      {noFiles ? `These map files carry no descriptions. ${ON_THE_MAP}`
        // The map's terms keep its text behind the sign-in (#182): the popup can ask for it.
        : d?.text_public === false && (!u || u.description_source)
          ? `This source’s terms keep its descriptions out of the public map files. ${ON_THE_MAP}`
          : 'This map gives no description for this unit.'}
    </div>
  </>;
}
