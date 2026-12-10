// The series filter: a series' name out of a citation's, and the maps a
// publisher or one of its series leaves.
import { describe, expect, it } from 'vitest';

import {
  NO_FILTER, NO_SERIES, filterLabel, filteredIds, publisherFacets, scaleBand, scaleCounts, seriesKey, seriesName,
  validFilter,
} from './series';
import type { DatasetEntry } from './unitFiles';

describe('seriesName', () => {
  it.each([
    ['Scientific Investigations Map SIM-3334', 'Scientific Investigations Map'],
    ['Miscellaneous Investigations Series Map I-1420(NH-16)', 'Miscellaneous Investigations Series Map'],
    ['Open-File Report OF-02-03', 'Open-File Report'],
    ['Open-File Report 783', 'Open-File Report'],
    ['Open-File Geologic Map OF-GM 269', 'Open-File Geologic Map'],
    ['Professional Report PR 96', 'Professional Report'],
    ['Map 198DM', 'Map'],
    ['Map 127 [27 p., pl. 1]', 'Map'],
    ['County Atlas Series C-22 [Part A]', 'County Atlas Series'],
    ['Geologic Quadrangle Map (1:24,000) 2021–01', 'Geologic Quadrangle Map'],
    ['Illinois Geologic Quadrangle Map IGQ Welge-SG', 'Illinois Geologic Quadrangle Map'],
    ['Digital Geologic-GIS Map DGGM-12', 'Digital Geologic-GIS Map'],
    ['Digital Data Series DS-10, version 3.2, previously released November 2019', 'Digital Data Series'],
    ['Geosphere v. 18, no. 2', 'Geosphere'],
    ['Indiana Journal of Earth Sciences Volume 7', 'Indiana Journal of Earth Sciences'],
    ['Contract Report Series 13, Issue 42', 'Contract Report Series'],
    ['STATEMAP Pulaski County-G', 'STATEMAP'],
    ['Geologic Maps and Charts', 'Geologic Maps and Charts'],
    ['GIS Data', 'GIS Data'],
  ])('%s', (raw, name) => {
    expect(seriesName(raw)).toBe(name);
  });

  it('keeps a series that starts with its number, and names the lack of one', () => {
    expect(seriesName('24K Surface Geology 24K: Nrmn - sg')).toBe('24K Surface Geology 24K: Nrmn - sg');
    expect(seriesName('')).toBe(NO_SERIES);
    expect(seriesName(undefined)).toBe(NO_SERIES);
  });

  it('has one key for a name spelt two ways', () => {
    expect(seriesKey('Open File Report')).toBe(seriesKey('Open-File Report'));
    expect(seriesKey('data release')).toBe(seriesKey('Data Release'));
  });
});

const entry = (publisher: string | undefined, series?: string, scale_denominator?: number): DatasetEntry =>
  ({ publisher, series, scale_denominator, text_public: true });
const DATASETS: Record<string, DatasetEntry> = {
  sim1: entry('U.S. Geological Survey', 'Scientific Investigations Map SIM-3334', 24000),
  sim2: entry('U.S. Geological Survey', 'Scientific Investigations Map SIM-2957', 100000),
  of1: entry('U.S. Geological Survey', 'Open-File Report OF-2010-1330', 500000),
  va1: entry('Virginia Division of Geology and Mineral Resources', 'Open-File Report 2016-04', 24000),
  va2: entry('Virginia Division of Geology and Mineral Resources', 'Open-File Report 2024-17'),
  va3: entry('Virginia Division of Geology and Mineral Resources', 'Open File Report 10-06'),
  va4: entry('Virginia Division of Geology and Mineral Resources'),
  loose: entry(undefined, 'Open-File Report 1'),
};
const FACETS = publisherFacets(DATASETS);
const USGS = 'U.S. Geological Survey', VA = 'Virginia Division of Geology and Mineral Resources';

describe('publisherFacets', () => {
  it('lists publishers by name, each with its series, the largest first', () => {
    expect(FACETS).toEqual([
      { name: USGS, count: 3, series: [
        { key: 'scientific investigations map', name: 'Scientific Investigations Map', count: 2 },
        { key: 'open file report', name: 'Open-File Report', count: 1 },
      ] },
      { name: VA, count: 4, series: [
        // Two spellings are one series, under the commoner.
        { key: 'open file report', name: 'Open-File Report', count: 3 },
        { key: 'no series stated', name: NO_SERIES, count: 1 },
      ] },
    ]);
  });
});

describe('filteredIds', () => {
  it('leaves a publisher’s maps, or one of its series', () => {
    expect(filteredIds(DATASETS, NO_FILTER)).toBeNull();
    expect([...filteredIds(DATASETS, { publisher: USGS, series: '', scale: '' })!]).toEqual(['sim1', 'sim2', 'of1']);
    // The same series name under another publisher is another series.
    expect([...filteredIds(DATASETS, { publisher: VA, series: 'open file report', scale: '' })!]).toEqual(['va1', 'va2', 'va3']);
    expect([...filteredIds(DATASETS, { publisher: VA, series: 'no series stated', scale: '' })!]).toEqual(['va4']);
  });
});

describe('the scale bands', () => {
  it('puts a scale in its band, the bound included', () => {
    const band = (n?: number) => scaleBand(entry('x', undefined, n));
    expect([12000, 24000, 25000].map(band)).toEqual(['25k', '25k', '25k']);
    expect([48000, 62500, 63360].map(band)).toEqual(['63k', '63k', '63k']);
    expect([100000, 250000].map(band)).toEqual(['250k', '250k']);
    expect([500000, 5000000].map(band)).toEqual(['small', 'small']);
    expect(band(undefined)).toBeNull();
  });

  it('narrows a publisher’s maps, and filters alone', () => {
    expect([...filteredIds(DATASETS, { ...NO_FILTER, scale: '25k' })!]).toEqual(['sim1', 'va1']);
    expect([...filteredIds(DATASETS, { publisher: USGS, series: '', scale: '25k' })!]).toEqual(['sim1']);
    // A map that states no scale is in no band.
    expect(filteredIds(DATASETS, { publisher: VA, series: '', scale: 'small' })!.size).toBe(0);
  });

  it('counts each band’s maps of the publisher and series chosen', () => {
    expect(scaleCounts(DATASETS, NO_FILTER)).toEqual({ '25k': 2, '250k': 1, small: 1 });
    expect(scaleCounts(DATASETS, { publisher: USGS, series: 'scientific investigations map', scale: 'small' }))
      .toEqual({ '25k': 1, '250k': 1 });
  });
});

describe('validFilter', () => {
  it('drops what the archive doesn’t have', () => {
    expect(validFilter(FACETS, { publisher: 'A survey since renamed', series: 'map', scale: '' })).toEqual(NO_FILTER);
    expect(validFilter(FACETS, { publisher: USGS, series: 'bulletin', scale: '' })).toEqual({ publisher: USGS, series: '', scale: '' });
    const f = { publisher: USGS, series: 'open file report', scale: '250k' };
    expect(validFilter(FACETS, f)).toEqual(f);
    // Before datasets.json has arrived there is no publisher to filter by.
    expect(validFilter([], f)).toEqual({ ...NO_FILTER, scale: '250k' });
    expect(validFilter(FACETS, { ...f, scale: 'huge' })).toEqual({ ...f, scale: '' });
  });
});

describe('filterLabel', () => {
  it('names the publisher, and the series if one is chosen', () => {
    expect(filterLabel(FACETS, NO_FILTER)).toBe('');
    expect(filterLabel(FACETS, { publisher: USGS, series: '', scale: '' })).toBe(USGS);
    expect(filterLabel(FACETS, { publisher: USGS, series: 'open file report', scale: '' })).toBe(`${USGS}: Open-File Report`);
    expect(filterLabel(FACETS, { publisher: USGS, series: '', scale: '25k' })).toBe(`${USGS}, 1:25K and larger`);
    expect(filterLabel(FACETS, { publisher: USGS, series: '', scale: 'small' })).toBe(`${USGS}, smaller than 1:250K`);
    expect(filterLabel(FACETS, { ...NO_FILTER, scale: 'small' })).toBe('maps at smaller than 1:250K');
  });
});
