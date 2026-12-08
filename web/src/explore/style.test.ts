import { describe, expect, it } from 'vitest';

import { hitsOf } from './hits';
import {
  AGES, LITHOLOGY, NO_DATA, PLAIN, baseOpacity, fillColour, hitFilter, keepOverlays, legendRows,
  withClass,
} from './style';

describe('colours', () => {
  it('colours by lithology prefix, longest first, then no data', () => {
    const c = fillColour('lithology') as unknown[];
    expect(c[0]).toBe('case');
    expect(c.length).toBe(1 + 2 * LITHOLOGY.length + 1);
    expect(c.at(-1)).toBe(NO_DATA);
    for (let i = 1; i < LITHOLOGY.length; i++) {
      // a shorter prefix never comes before a longer one it contains
      const [p] = LITHOLOGY[i];
      const earlier = LITHOLOGY.slice(0, i).map(([q]) => q);
      expect(earlier.some((q) => p.startsWith(q) && q.length < p.length)).toBe(false);
    }
  });

  it('colours by age with a step per period', () => {
    const c = fillColour('age') as unknown[];
    const step = c[2] as unknown[];
    expect(step[0]).toBe('step');
    expect(step.length).toBe(3 + 2 * (AGES.length - 1));
    expect(c[3]).toBe(NO_DATA);
  });

  it('plain is one colour', () => {
    expect(fillColour('plain')).toBe(PLAIN);
    expect(baseOpacity('plain')).toBe(0.6);
  });

  it('lists each legend name once, and none for plain', () => {
    const rows = legendRows('lithology');
    const names = rows.map(([, n]) => n);
    expect(new Set(names).size).toBe(names.length);
    expect(names).toContain('Carbonate rock');
    expect(names.at(-1)).toBe('Not harmonised');
    expect(legendRows('plain')).toEqual([]);
  });
});

describe('filters', () => {
  it('highlights units by dataset and code', () => {
    const hits = hitsOf([{ dataset_id: 'a', feature_codes: ['Qal', 'Qt'] },
                         { dataset_id: 'a', feature_codes: ['Qal'] },
                         { dataset_id: 'b', feature_codes: [] }]);
    expect([...hits.keys()]).toEqual(['a']);
    expect([...hits.get('a')!]).toEqual(['Qal', 'Qt']);
    expect(hitFilter(hits)).toEqual(['any', ['all', ['==', ['get', 'dataset_id'], 'a'],
      ['in', ['get', 'unit_code'], ['literal', ['Qal', 'Qt']]]]]);
    expect(hitFilter(new Map())).toEqual(['boolean', false]);
  });

  it('highlights a unit group on every map by the tiles\' unit_group', () => {
    expect(hitFilter(new Map(), 7)).toEqual(['any', ['==', ['get', 'unit_group'], 7]]);
    const hits = hitsOf([{ dataset_id: 'a', feature_codes: ['Qel'] }]);
    expect(hitFilter(hits, 7)).toEqual(['any',
      ['all', ['==', ['get', 'dataset_id'], 'a'], ['in', ['get', 'unit_code'], ['literal', ['Qel']]]],
      ['==', ['get', 'unit_group'], 7]]);
  });

  it('limits to a classification', () => {
    expect(withClass('', ['boolean', true])).toEqual(['boolean', true]);
    expect(withClass('surficial', ['boolean', true]))
      .toEqual(['all', ['==', ['get', 'classification'], 'surficial'], ['boolean', true]]);
  });
});

describe('keepOverlays', () => {
  it('carries the geology and box over a new basemap', () => {
    const prev = {
      version: 8 as const,
      sources: { basemap: { type: 'raster' as const, tiles: ['x'] },
                 'geo-src': { type: 'vector' as const, url: 'pmtiles://t' },
                 'bbox-src': { type: 'geojson' as const, data: { type: 'FeatureCollection' as const, features: [] } },
                 'place-src': { type: 'geojson' as const, data: { type: 'FeatureCollection' as const, features: [] } } },
      layers: [{ id: 'basemap', type: 'raster' as const, source: 'basemap' },
               { id: 'geology-fill', type: 'fill' as const, source: 'geo-src', 'source-layer': 'geology' },
               { id: 'bbox-layer', type: 'line' as const, source: 'bbox-src' },
               { id: 'place-point', type: 'circle' as const, source: 'place-src' }],
    };
    const next = { version: 8 as const, sources: { other: { type: 'raster' as const, tiles: ['y'] } },
                   layers: [{ id: 'other', type: 'raster' as const, source: 'other' }] };
    const out = keepOverlays(prev, next);
    expect(Object.keys(out.sources)).toEqual(['other', 'geo-src', 'bbox-src', 'place-src']);
    expect(out.layers.map((l) => l.id)).toEqual(['other', 'geology-fill', 'bbox-layer', 'place-point']);
    expect(keepOverlays(undefined, next)).toBe(next);
  });
});
