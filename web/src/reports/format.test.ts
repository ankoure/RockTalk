import { describe, expect, it } from 'vitest';

import {
  FILE_CHOICES, areaText, bboxAreaKm2, boxOf, boxText, bytesText, centreText, durationText, fileLabel,
  filesInOrder, filesText, isActive, pollDelay, whenText,
} from './format';

describe('files', () => {
  it('offers every format the API makes', () => {
    // rocktalk/api/models.py OutputFormat
    expect(FILE_CHOICES.map((c) => c.format).sort()).toEqual(['geojson', 'gpkg', 'shp', 'summary']);
  });

  it('names them', () => {
    expect(fileLabel({ format: 'summary', name: 'summary.html' })).toBe('Summary page');
    expect(fileLabel({ format: 'summary', name: 'summary.json' })).toBe('Summary data');
    expect(fileLabel({ format: 'shp', name: 'geology_shp.zip' })).toBe('Shapefile');
  });

  it('offers the summary page first and its data last', () => {
    const api = [ // the API's order: gpkg, geojson, shp, summary
      { format: 'gpkg', name: 'geology.gpkg' }, { format: 'geojson', name: 'geology.geojson' },
      { format: 'shp', name: 'geology_shp.zip' }, { format: 'summary', name: 'summary.html' },
      { format: 'summary', name: 'summary.json' },
    ] as const;
    expect(filesInOrder(api).map((f) => f.name)).toEqual([
      'summary.html', 'geology.gpkg', 'geology_shp.zip', 'geology.geojson', 'summary.json',
    ]);
  });

  it("lists a report's in the form's order", () => {
    expect(filesText(['gpkg', 'summary'])).toBe('Summary page and GeoPackage');
    expect(filesText(['geojson', 'gpkg', 'shp', 'summary']))
      .toBe('Summary page, GeoPackage, Shapefile and GeoJSON');
    expect(filesText(['shp'])).toBe('Shapefile');
    expect(filesText(undefined)).toBe('');
  });
});

describe('bboxAreaKm2', () => {
  it("matches the API's bbox_area_km2", () => {
    // rocktalk/api/search.py: bbox_area_km2(-111.95, 33.40, -111.85, 33.49)
    expect(bboxAreaKm2([-111.95, 33.40, -111.85, 33.49])).toBeCloseTo(92.85298, 3);
    expect(bboxAreaKm2([-125, 25, -66, 49])).toBeCloseTo(13880442.5, 0);
  });
});

describe('areaText', () => {
  it('rounds to whole km², small boxes to two figures', () => {
    expect(areaText(92.85)).toBe('93 km²');
    expect(areaText(13880442.5)).toBe('13,880,443 km²');
    expect(areaText(0.4567)).toBe('0.46 km²');
  });
});

describe('box text', () => {
  const box = boxOf({ minx: -71.2, miny: 42.2, maxx: -70.9, maxy: 42.4 });
  it('names hemispheres', () => {
    expect(boxText(box)).toBe('42.20° N to 42.40° N, 71.20° W to 70.90° W');
    expect(centreText(box)).toBe('42.30° N, 71.05° W');
    expect(centreText([170, -40, 172, -38])).toBe('39.00° S, 171.00° E');
  });
});

describe('durationText', () => {
  it('reads like a person would say it', () => {
    expect(durationText(4.23)).toBe('4.2 s');
    expect(durationText(31.4)).toBe('31 s');
    expect(durationText(65)).toBe('1 min 5 s');
    expect(durationText(120)).toBe('2 min');
    expect(durationText(3725)).toBe('1 h 2 min');
  });
});

describe('bytesText', () => {
  it('uses KB and MB', () => {
    expect(bytesText(512)).toBe('512 bytes');
    expect(bytesText(12_345)).toBe('12 KB');
    expect(bytesText(3_400_000)).toBe('3.4 MB');
  });
});

describe('whenText', () => {
  const now = new Date(2026, 10, 23, 15, 0);
  it('gives the time today, the date otherwise, and the year only for other years', () => {
    expect(whenText(new Date(2026, 10, 23, 9, 5).toISOString(), now, 'en-US')).toBe('9:05 AM');
    expect(whenText(new Date(2026, 10, 2, 9, 5).toISOString(), now, 'en-US')).toBe('Nov 2, 9:05 AM');
    expect(whenText(new Date(2025, 10, 2, 9, 5).toISOString(), now, 'en-US')).toBe('Nov 2, 2025, 9:05 AM');
  });
});

describe('polling', () => {
  it('asks again only while the job is queued or running', () => {
    expect(['queued', 'running', 'done', 'failed'].map((s) => isActive(s as never)))
      .toEqual([true, true, false, false]);
  });
  it('waits 2 s, then longer, up to 10 s', () => {
    expect([0, 1, 2, 3, 4, 5, 20].map(pollDelay)).toEqual([2000, 3000, 4500, 6750, 10000, 10000, 10000]);
  });
});
