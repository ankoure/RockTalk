// @vitest-environment jsdom
// "Go to a place": coordinates as typed, and names matched in the browser.
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import { Gazetteer, parseCoordinates, searchPlaces, type PlacesFile } from './places';
import { PlaceSearch } from './PlaceSearch';
import type { DatasetEntry } from './unitFiles';

/** The words of rendered markup, read by a parser and not by a pattern. */
const textOf = (html: string) => new DOMParser().parseFromString(html, 'text/html').body.textContent ?? '';

const FILE: PlacesFile = {
  state_codes: ['CO', 'NE', 'OR', 'VT', 'WI'],
  states: [['Vermont', 3, -73.375, 42.75, -71.5, 45.125], ['Oregon', 2, -124.75, 41.875, -116.375, 46.375]],
  counties: [['Addison County', 3, 44.031, -73.141, 8]],
  towns: [['Ashland', 2, 42.191, -122.699, 11], ['Ashland', 1, 41.04, -96.37, 12], ['Ashland', 4, 46.58, -90.87, 10],
          ['Golden', 0, 39.742, -105.211, 11], ['Golden Valley', 1, 40, -98, 13], ['Coeur d’Alene', 2, 47.7, -116.8, 10],
          ['Truth or Consequences', 0, 33.1, -107.2, 10], ['Vergennes', 3, 44.167, -73.254, 12]],
  quads: [['Ashland East', 1, 41.063, -96.312], ['Golden', 0, 39.813, -105.188]],
};
const DATASETS: Record<string, DatasetEntry> = {
  m1: { title: 'Surficial Geology of the Ashland East Quadrangle, Nebraska', quadname: 'Ashland East, Nebraska',
        extent: [-96.375, 41, -96.25, 41.125], minzoom: 10, source_map_scale: '1:24,000', text_public: true },
  m2: { title: 'A map with no extent, Ashland', text_public: true },
};
const gaz = new Gazetteer(FILE);
const names = (text: string, g: Gazetteer | null = gaz, d: typeof DATASETS | null = DATASETS) =>
  searchPlaces(text, g, d).places.map((p) => `${p.kind}:${p.name}${p.state ? `,${p.state}` : ''}`);

describe('coordinates', () => {
  it('reads decimal degrees in either order', () => {
    expect(parseCoordinates('44.26, -72.58')).toEqual({ lat: 44.26, lon: -72.58, assumedWest: false });
    expect(parseCoordinates('-72.58 44.26')).toEqual({ lat: 44.26, lon: -72.58, assumedWest: false });
    expect(parseCoordinates('-105.2, 39.75')).toEqual({ lat: 39.75, lon: -105.2, assumedWest: false });
    expect(parseCoordinates('44.26 N 72.58 W')).toEqual({ lat: 44.26, lon: -72.58, assumedWest: false });
    expect(parseCoordinates('W72.58 N44.26')).toEqual({ lat: 44.26, lon: -72.58, assumedWest: false });
  });

  it('reads degrees, minutes and seconds', () => {
    const c = parseCoordinates('44°15\'36"N 72°34\'48"W')!;
    expect(c.lat).toBeCloseTo(44.26, 5);
    expect(c.lon).toBeCloseTo(-72.58, 5);
    expect(parseCoordinates('44 15.6 N, 72 34.8 W')!.lon).toBeCloseTo(-72.58, 5);
    expect(parseCoordinates('44 15 36, -72 34 48')!.lon).toBeCloseTo(-72.58, 5);
  });

  it('reads an unsigned longitude in the US as west, and says so', () => {
    expect(parseCoordinates('44.26, 72.58')).toEqual({ lat: 44.26, lon: -72.58, assumedWest: true });
    expect(parseCoordinates('39.75 105.2')).toEqual({ lat: 39.75, lon: -105.2, assumedWest: true });
    expect(parseCoordinates('44.26 N 72.58 E')).toEqual({ lat: 44.26, lon: 72.58, assumedWest: false });
    expect(searchPlaces('44.26, 72.58', null, null).places).toEqual([
      { kind: 'point', name: '44.26, -72.58', lat: 44.26, lon: -72.58, note: 'longitude read as west' }]);
  });

  it('takes nothing else for a point', () => {
    for (const t of ['', 'Ashland', 'Ashland 5', '44.26', 'NE', '95, 200', '44 75 N 72 W', '44 N 45 N', '1 2 3'])
      expect(parseCoordinates(t), t).toBeNull();
  });
});

describe('names', () => {
  it('lists the name itself first: towns, then quadrangles, then maps', () => {
    expect(names('ashland')).toEqual([
      'town:Ashland,WI', 'town:Ashland,OR', 'town:Ashland,NE',   // the larger first
      'quad:Ashland East,NE', 'map:Surficial Geology of the Ashland East Quadrangle, Nebraska']);
    expect(names('golden')).toEqual(['town:Golden,CO', 'quad:Golden,CO', 'town:Golden Valley,NE']);
  });

  it('narrows by a state typed after the name', () => {
    expect(names('Ashland, OR')[0]).toBe('town:Ashland,OR');
    expect(names('ashland oregon')).toEqual(['town:Ashland,OR']);
    expect(names('Oregon')).toEqual(['state:Oregon,OR']);
    // A name that only ends like a state's code is still found.
    expect(names('truth or')).toEqual(['town:Truth or Consequences,CO']);
  });

  it('ignores case, accents and punctuation', () => {
    expect(names('coeur d alene')).toEqual(['town:Coeur d’Alene,OR']);
    expect(names('ADDISON')).toEqual(['county:Addison County,VT']);
  });

  it('finds a map by the words of its title, and gives its extent', () => {
    const [p] = searchPlaces('surficial ashland', gaz, DATASETS).places;
    expect(p).toMatchObject({ kind: 'map', datasetId: 'm1', box: [-96.375, 41, -96.25, 41.125], minzoom: 10,
                              note: '1:24,000' });
    expect(names('no extent')).toEqual([]);   // nowhere to go
  });

  it('works on map titles alone, without the gazetteer', () => {
    expect(names('ashland', null)).toEqual(['map:Surficial Geology of the Ashland East Quadrangle, Nebraska']);
    expect(names('a')).toEqual([]);   // one letter is not a name
  });

  it('says when more match than are listed', () => {
    expect(searchPlaces('ashland', gaz, DATASETS, 2)).toMatchObject({ more: true, places: { length: 2 } });
  });

  it('gives a quadrangle its cell and a town its point', () => {
    const quad = searchPlaces('ashland east', gaz, null).places[0];
    [-96.3745, 41.0005, -96.2495, 41.1255].forEach((v, i) => expect(quad.box![i]).toBeCloseTo(v, 6));
    expect(searchPlaces('vergennes', gaz, null).places[0]).toMatchObject({ lat: 44.167, lon: -73.254, zoom: 12 });
  });
});

describe('the field', () => {
  it('is a labelled combobox with its own Go button', () => {
    const html = renderToStaticMarkup(
      <PlaceSearch files={null} datasets={DATASETS} hidden={new Set()} onGo={() => {}} onShowMap={() => {}} />);
    expect(html).toContain('role="combobox"');
    expect(html).toContain('aria-label="Go to a place"');
    expect(html).toContain('aria-expanded="false"');
    expect(html).toMatch(/<button type="submit" class="secondary">Go<\/button>/);
  });

  it('offers a place with an extent as the box, and a point nothing', () => {
    const field = (boxPlace: Parameters<typeof PlaceSearch>[0]['boxPlace']) => textOf(renderToStaticMarkup(
      <PlaceSearch files={null} datasets={DATASETS} hidden={new Set()} onGo={() => {}} onShowMap={() => {}}
                   boxPlace={boxPlace} onUseBox={() => {}} />));
    const box: [number, number, number, number] = [-96.375, 41, -96.25, 41.125];
    expect(field({ kind: 'quad', name: 'Ashland East', state: 'NE', box }))
      .toContain('Ashland East quadrangle · Use it as the box');
    expect(field({ kind: 'state', name: 'Nebraska', state: 'NE', box })).toContain('Nebraska · Use it as the box');
    expect(field({ kind: 'map', name: 'Surficial geology of somewhere', box }))
      .toContain('This map’s extent · Use it as the box');
    expect(field(null)).not.toContain('as the box');
  });

  it('says a place is too large to list before it is used', () => {
    const field = (cap: number | null) => textOf(renderToStaticMarkup(
      <PlaceSearch files={null} datasets={DATASETS} hidden={new Set()} onGo={() => {}} onShowMap={() => {}}
                   boxPlace={{ kind: 'state', name: 'Texas', state: 'TX', box: [-106.7, 25.8, -93.5, 36.5] }}
                   onUseBox={() => {}} boxCapKm2={cap} />));
    expect(field(250_000)).toMatch(/Texas is [\d,.]+ (million )?km², too large to list here \(over 250,000 km²\) · Use it anyway/);
    expect(field(null)).toContain('Texas · Use it as the box');
    expect(field(5_000_000)).toContain('Texas · Use it as the box');
  });
});
