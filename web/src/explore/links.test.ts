import { describe, expect, it } from 'vitest';

import { exploreLink, parseBox, parseMapView, viewHash } from './links';

describe('exploreLink', () => {
  it('carries a box, its filter and the map view through sign-in', () => {
    expect(exploreLink({ box: [-72.6123456, 44.2, -72.5, 44.3], classification: 'surficial' }, '#map=9/44.25/-72.55'))
      .toBe('/explore?box=-72.61235,44.2,-72.5,44.3&classification=surficial#map=9/44.25/-72.55');
  });

  it('encodes a search', () => {
    expect(exploreLink({ q: '"varved clay" -lake', box: null }, ''))
      .toBe('/explore?q=%22varved%20clay%22%20-lake');
  });

  it('is plain Explore with nothing asked', () => {
    expect(exploreLink({}, '')).toBe('/explore');
    // A search that left out OCR/LLM text says so, to show its reader the same results.
    expect(exploreLink({ q: 'loess', noMachine: true }, '')).toBe('/explore?q=loess&machine=hide');
    expect(exploreLink({ box: [-73, 44, -72, 45], noMachine: true }, '')).toBe('/explore?box=-73,44,-72,45');
    expect(exploreLink({ report: 'a/b' }, '')).toBe('/explore?report=a%2Fb');
  });
});

describe('parseBox', () => {
  it('reads what exploreLink writes', () => {
    const link = exploreLink({ box: [-72.6, 44.2, -72.5, 44.3] }, '');
    expect(parseBox(new URL(link, 'https://x').searchParams.get('box'))).toEqual([-72.6, 44.2, -72.5, 44.3]);
  });

  it('ignores anything that is not a box on the globe', () => {
    for (const v of [null, '', '1,2,3', '1,2,3,4,5', 'a,b,c,d', '-72.5,44.2,-72.6,44.3',
                     '-190,0,0,1', '0,-91,1,0', '0,0,1,', ',0,1,1']) {
      expect(parseBox(v)).toBeNull();
    }
  });
});

describe('parseMapView', () => {
  it('reads MapLibre’s named hash, and writes it back', () => {
    expect(parseMapView('#map=9/44.25/-72.55')).toEqual({ zoom: 9, center: [-72.55, 44.25] });
    expect(parseMapView('#x=1&map=3.5/-10/20/15')).toEqual({ zoom: 3.5, center: [20, -10] });
    expect(viewHash({ zoom: 9.123, center: [-72.5512345, 44.25] })).toBe('#map=9.12/44.25/-72.55123');
    expect(parseMapView(viewHash({ zoom: 9.12, center: [-72.55, 44.25] })))
      .toEqual({ zoom: 9.12, center: [-72.55, 44.25] });
  });

  it('ignores anything else', () => {
    for (const h of ['', '#map=', '#map=9/44', '#map=9/95/0', '#map=a/b/c', '#9/44/-72', '#map=9//-72']) {
      expect(parseMapView(h)).toBeNull();
    }
  });
});
