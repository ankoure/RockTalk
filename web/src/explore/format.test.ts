import { describe, expect, it } from 'vitest';

import { attrText, minzoomFor, plural, safeUrl, scaleText, yearOf } from './format';

describe('format', () => {
  it('writes scales as 1:n', () => {
    expect(scaleText('24000')).toBe('1:24000');
    expect(scaleText('1:24,000')).toBe('1:24,000');
    expect(scaleText('1 : 100,000')).toBe('1 : 100,000');
  });

  it('starts drawing a map at the zoom build_tiles.py does', () => {
    expect(minzoomFor({ map_scale: '1:24,000' })).toBe(10);
    expect(minzoomFor({ map_scale: '24000' })).toBe(10);
    expect(minzoomFor({ map_scale: '1:100,000' })).toBe(8);
    expect(minzoomFor({ map_scale: '1:500,000' })).toBe(6);
    // From the title when map_scale has none.
    expect(minzoomFor({ map_scale: null, title: 'Surficial geology, 1:62,500' })).toBe(9);
    // Nonsense scales fall back to 1:100,000.
    expect(minzoomFor({ map_scale: '1:5' })).toBe(8);
    expect(minzoomFor({})).toBe(8);
  });

  it('links only http(s) URLs', () => {
    expect(safeUrl('https://ngmdb.usgs.gov/x')).toBe('https://ngmdb.usgs.gov/x');
    expect(safeUrl('HTTP://example.org')).toBe('HTTP://example.org');
    expect(safeUrl('javascript:alert(1)')).toBeNull();
    expect(safeUrl('//evil.example')).toBeNull();
    expect(safeUrl(null)).toBeNull();
  });

  it('shows attribute values as text', () => {
    expect(attrText(null)).toBe('');
    expect(attrText(3)).toBe('3');
    expect(attrText({ a: 1 })).toBe('{"a":1}');
  });

  it('counts', () => {
    expect(plural(1, 'map')).toBe('1 map');
    expect(plural(1200, 'polygon')).toBe('1,200 polygons');
    expect(yearOf('1998-05-01')).toBe('1998');
    expect(yearOf(null)).toBe('');
  });
});

describe('citationOf', () => {
  it('gives a map\'s reference as the API does (api/catalog.py)', async () => {
    const { citationOf } = await import('./format');
    expect(citationOf({ title: 'Surficial Geology of the Arlington Quadrangle, Nebraska', authors: 'Mason, J.A.',
                        map_scale: '1:24,000' }))
      .toBe('Mason, J.A., Surficial Geology of the Arlington Quadrangle, Nebraska: scale 1:24,000.');
    expect(citationOf({ title: 'Surficial geologic map of the greater Omaha area.', authors: 'Shroba, R.R.',
                        publication_date: '2002-05', publisher: 'U.S. Geological Survey',
                        series: 'Miscellaneous Field Studies Map 2391', map_scale: '100000' }))
      .toBe('Shroba, R.R., 2002, Surficial geologic map of the greater Omaha area: U.S. Geological Survey, '
        + 'Miscellaneous Field Studies Map 2391, scale 1:100,000.');
    expect(citationOf({})).toBe('Untitled map.');
    expect(citationOf({ title: 'Untitled sheet' })).toBe('Untitled sheet.');
  });
});
