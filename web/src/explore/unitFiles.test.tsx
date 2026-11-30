// The static files beside the tiles (docs/tile_schema.md) and the popup
// built from them, with no API call.
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import { PopupBody } from './MapPopup';
import { feetText, filesBase, tileItems, UnitFiles, type DatasetEntry, type Vocab } from './unitFiles';

const TILES = 'https://rocktalk.example/tiles/20261130-000000/features.pmtiles';
const OMAHA = '22b4a773-7bf6-4a2d-b5ef-5cbb28cff2e2';
const NEXT = '92a9918f-b6ae-4267-b709-052a7f483465';

const DATASETS: Record<string, DatasetEntry> = {
  [OMAHA]: { title: 'Surficial geologic map of the greater Omaha area, Nebraska and Iowa',
             publication_date: '2002', classification: 'mixed', source_map_scale: '1:100,000',
             website_url: 'https://ngmdb.usgs.gov/Prodesc/proddesc_46630.htm',
             citation: 'Shroba, R.R., 2002, Surficial geologic map of the greater Omaha area.',
             text_public: true },
  [NEXT]: { title: 'Surficial Geology of the Ashland East Quadrangle, Nebraska', text_public: false },
};
const UNITS = {
  [OMAHA]: { Qal: { name: 'Flood-plain and stream-channel alluvium', description_source: 'pdf_text',
                    description: 'Alluvial deposits adjacent to the Missouri River.',
                    group: { id: 7, datasets: [OMAHA, NEXT] } } },
  [NEXT]: { Qal: { name: 'Alluvium', description_source: 'gems_dmu' } },   // text behind the sign-in
};
const VOCAB: Vocab = {
  schema_version: 2, fields_source: 'rules-v2', geomaterial: { '01.01.01.03': 'Alluvial sediment' },
  fields: { genesis: { label: 'Genesis', where: 'polygon' }, landform: { label: 'Landform', where: 'polygon' } },
};

function fakeFetch(files: Record<string, unknown>) {
  const asked: string[] = [];
  const fetchFn = async (url: string) => {
    asked.push(url);
    const name = url.slice(filesBase(TILES).length);
    return name in files ? new Response(JSON.stringify(files[name]), { status: 200 })
                         : new Response('', { status: 403 });   // CloudFront: not in the bucket
  };
  return { asked, fetchFn };
}

const polygon = (dataset_id: string, unit_code: string, extra: Record<string, unknown> = {}) =>
  ({ properties: { dataset_id, unit_code, ...extra } });

describe('the static files', () => {
  it('sit beside the archive', () => {
    expect(filesBase(TILES)).toBe('https://rocktalk.example/tiles/20261130-000000/');
    expect(filesBase('https://x/tiles/features.pmtiles')).toBe('https://x/tiles/');
  });

  it('are fetched once each', async () => {
    const { asked, fetchFn } = fakeFetch({ 'datasets.json': { datasets: DATASETS },
                                           [`units/${OMAHA}.json`]: { units: UNITS[OMAHA] } });
    const files = new UnitFiles(TILES, fetchFn);
    const polys = [polygon(OMAHA, 'Qal', { genesis: 'Alluvium' }), polygon(OMAHA, 'Qal'),
                   polygon(NEXT, 'Qal')];
    const items = await tileItems(files, polys);
    expect(items?.map((i) => [i.datasetId, i.unit?.name ?? null])).toEqual([
      [OMAHA, 'Flood-plain and stream-channel alluvium'], [NEXT, null]]);   // NEXT has no units file
    await tileItems(files, polys);
    expect(asked.filter((u) => u.endsWith('datasets.json'))).toHaveLength(1);
    expect(asked.filter((u) => u.endsWith(`${OMAHA}.json`))).toHaveLength(1);
  });

  it('are missing from archives built before them', async () => {
    const files = new UnitFiles(TILES, fakeFetch({}).fetchFn);
    expect(await tileItems(files, [polygon(OMAHA, 'Qal')])).toBeNull();
    expect(await files.vocab()).toBeNull();
  });

  it('formats thickness in feet', () => {
    expect(feetText(10, 30)).toBe('10–30 ft');
    expect(feetText(50, null)).toBe('≥ 50 ft');
    expect(feetText(null, 3.25)).toBe('3.3 ft');
    expect(feetText(undefined, undefined)).toBe('');
  });
});

describe('the popup from the tiles', () => {
  const text = (html: string) =>
    html.replace(/<!-- -->/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

  it('shows the unit, its fields and its map without the API', () => {
    const items = [
      { datasetId: OMAHA, unitCode: 'Qal', dataset: DATASETS[OMAHA], unit: UNITS[OMAHA].Qal,
        props: { age: 'Illinoian to Holocene', geomaterial_key: '01.01.01.03', genesis: 'Alluvium',
                 landform: 'Floodplain', thickness_min_ft: 26.2, thickness_max_ft: 111.5,
                 fields_source: 'rules-v2' } },
      { datasetId: NEXT, unitCode: 'Qal', dataset: DATASETS[NEXT], unit: UNITS[NEXT].Qal,
        props: { genesis: 'Alluvium' } },
    ];
    const html = renderToStaticMarkup(
      <PopupBody content={{ kind: 'tile', items, datasets: DATASETS, vocab: VOCAB,
                            fetchAt: async () => { throw new Error('no API call'); } }}
                 isHit={() => false} onZoomIn={() => {}} />);
    const t = text(html);
    expect(t).toContain('2 maps here');
    expect(t).toContain('Qal Flood-plain and stream-channel alluvium');
    expect(t).toContain('1:100,000 · 2002 · mixed');
    expect(t).toContain('Illinoian to Holocene');
    expect(t).toContain('Alluvial sediment');                  // the GeoMaterial name from vocab.json
    expect(t).toContain('Genesis Alluvium');
    expect(t).toContain('Landform Floodplain');
    expect(t).toContain('Thickness 26.2–111.5 ft');
    expect(t).toContain('Alluvial deposits adjacent to the Missouri River.');
    expect(t).toContain('Also on 1 neighbouring map, highlighted: Surficial Geology of the Ashland East Quadrangle, Nebraska');
    expect(t).toContain('Shroba, R.R., 2002');
    // The second map's terms keep its text behind the sign-in: a button asks the API.
    expect(t).toContain('Show the description');
    expect(t).toContain('Source attributes');
  });
});
