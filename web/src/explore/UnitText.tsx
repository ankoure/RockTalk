// A unit's description in its map's own words, for a row of a box's report:
// read from the unit files beside the tiles (unitFiles.ts), so opening a row
// asks nothing of the API. A map's file is fetched once, when the first of
// its rows is opened.

import type { DescriptionSource } from '../api/types';
import { useLoad } from '../hooks';
import { Chip, CopyQuote, Description, SourceNote } from './bits';
import { whyText } from './format';
import type { DatasetEntry, UnitEntry, UnitFiles } from './unitFiles';

type Text = { unit: UnitEntry | null; code: string | null; dataset: DatasetEntry | null;
              /** The map a borrowed description is from. */
              from: DatasetEntry | null; noFiles: boolean };

const ON_THE_MAP = 'Click one of the unit’s polygons on the map to read it.';
const NOT_ON_THE_MAP = 'This unit has no polygons on the map to read it from.';

/** `codes`: the polygons' codes for the unit on this map; the first the
 *  map's file has is shown. `citation`: the map's, where the caller has it
 *  (else the files'). `chips`: off where the record around it has them,
 *  and its own line for a borrowed description. `onMap`: false where the
 *  unit has no polygons, so nothing sends the reader to click one. */
export function UnitText({ files, datasetId, codes, citation, chips: withChips = true, onMap = true }: {
  files: UnitFiles; datasetId: string; codes: string[]; citation?: string; chips?: boolean; onMap?: boolean;
}) {
  const codeKey = codes.join('\n');
  // The unit files are fetched once and kept, so there is no request to
  // cancel: the signal isn't used. The error is reworded for the sentence below.
  const loaded = useLoad<Text>(() => Promise.all([files.datasets(), files.units(datasetId)]).then(([all, units]) => {
    const code = codeKey.split('\n').find((c) => units[c]);
    const unit = code != null ? units[code] : null;
    return { unit, code: code ?? null, dataset: all?.[datasetId] ?? null,
             from: unit?.description_from ? all?.[unit.description_from.dataset_id] ?? null : null,
             noFiles: !all };
  }, (e) => { throw new Error(whyText(e)); }), [files, datasetId, codeKey]);

  if (loaded.status === 'error') {
    return (
      <div className="meta" role="alert">
        Couldn’t load this map’s descriptions: {loaded.message}.{' '}
        <button type="button" className="link-button" onClick={loaded.reload}>Try again</button>
      </div>
    );
  }
  if (loaded.status !== 'ok') return <div className="meta" role="status">Loading the description…</div>;
  const text = loaded.data;
  const { unit: u, dataset: d, noFiles } = text;
  const lithology = u?.geomaterial || u?.lithology_text;
  const chips = withChips && (u?.age_text || lithology) && (
    <div className="meta">
      {u?.age_text && <Chip>{u.age_text}</Chip>}
      {lithology && <Chip>{lithology}</Chip>}
    </div>
  );
  const cite = u?.description_from ? text.from?.citation : citation ?? d?.citation;
  if (u?.description) {
    return <>
      {chips}
      {/* Opened to be read: the whole of it. */}
      <Description text={u.description} whole />
      <SourceNote source={u.description_source as DescriptionSource | undefined} />
      {withChips && u.description_from && <div className="meta borrowed">{u.description_from.label}</div>}
      {/* The words are cited to the map they are from. */}
      {cite && <CopyQuote code={text.code} name={u.name || u.full_name} description={u.description}
                          source={u.description_source} borrowed={u.description_from?.label} citation={cite} />}
    </>;
  }
  return <>
    {chips}
    <div className="meta">
      {noFiles ? `These map files carry no descriptions. ${onMap ? ON_THE_MAP : NOT_ON_THE_MAP}`
        // The map's terms keep its text behind the sign-in (#182): the popup can ask for it.
        : d?.text_public === false && (!u || u.description_source)
          ? `This source’s terms keep its descriptions out of the public map files. ${onMap ? ON_THE_MAP : NOT_ON_THE_MAP}`
          : 'This map gives no description for this unit.'}
    </div>
  </>;
}
