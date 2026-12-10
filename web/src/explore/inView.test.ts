// Which maps are in view, from querySourceFeatures's features (inView.ts).
import { describe, expect, it } from 'vitest';

import { collectInView, geometryBounds, sortMaps, tileBounds, type MapInView, type SourceFeature } from './inView';
import { shownFilter } from './style';

const square = (w: number, s: number, e: number, n: number) => ({
  type: 'Polygon' as const, coordinates: [[[w, s], [e, s], [e, n], [w, n], [w, s]]],
});

/** A feature whose geometry must not be read: it's in a tile wholly inside the view. */
const unread = (props: Record<string, unknown>, tile: SourceFeature['tile']): SourceFeature => ({
  properties: props, tile,
  get geometry(): never { throw new Error(`read the geometry of ${String(props.dataset_id)}`); },
});
const feature = (props: Record<string, unknown>, tile: SourceFeature['tile'],
                 g: SourceFeature['geometry']): SourceFeature => ({ properties: props, tile, geometry: g });

describe('tileBounds', () => {
  it('gives a tile its extent in degrees', () => {
    expect(tileBounds(0, 0, 0).map((v) => +v.toFixed(4))).toEqual([-180, -85.0511, 180, 85.0511]);
    const [w, s, e, n] = tileBounds(1, 0, 0);
    expect([w, e]).toEqual([-180, 0]);
    expect(s).toBeCloseTo(0, 9);
    expect(n).toBeCloseTo(85.0511, 4);
  });
});

describe('geometryBounds', () => {
  it('spans every ring and part', () => {
    expect(geometryBounds(square(-97, 40, -96, 41))).toEqual([-97, 40, -96, 41]);
    expect(geometryBounds({ type: 'MultiPolygon', coordinates: [square(-97, 40, -96, 41).coordinates,
                                                                square(-90, 30, -89, 31).coordinates] }))
      .toEqual([-97, 30, -89, 41]);
    expect(geometryBounds({ type: 'GeometryCollection', geometries: [square(1, 2, 3, 4), { type: 'Point', coordinates: [9, -1] }] }))
      .toEqual([1, -1, 9, 4]);
    expect(geometryBounds({ type: 'Polygon', coordinates: [] })).toBeNull();
  });
});

describe('collectInView', () => {
  // z8 tile 70/97 is about -81.6..-80.2 E, 37.7..38.8 N.
  const t = tileBounds(8, 70, 97);
  const around: [number, number, number, number] = [t[0] - 1, t[1] - 1, t[2] + 1, t[3] + 1];

  it('counts a tile wholly inside the view without reading its geometry', () => {
    const got = collectInView(
      [unread({ dataset_id: 'quad', minzoom: 8, classification: 'surficial' }, { z: 8, x: 70, y: 97 }),
       unread({ dataset_id: 'quad', minzoom: 8 }, { z: 8, x: 70, y: 97 })],
      [], around);
    expect(got).toEqual([{ id: 'quad', drawn: true, minzoom: 8, classification: 'surficial',
                           title: undefined, map_scale: undefined }]);
  });

  it('measures features on the view\'s edge, and skips tiles outside it', () => {
    // The view is the tile's west half: one map reaches in, one stays east.
    const view: [number, number, number, number] = [t[0], t[1], (t[0] + t[2]) / 2, t[3]];
    const mid = (t[0] + t[2]) / 2;
    const got = collectInView(
      [feature({ dataset_id: 'west', minzoom: 8 }, { z: 8, x: 70, y: 97 }, square(t[0] + 0.1, t[1] + 0.1, t[0] + 0.2, t[1] + 0.2)),
       feature({ dataset_id: 'east', minzoom: 8 }, { z: 8, x: 70, y: 97 }, square(mid + 0.1, t[1] + 0.1, t[2] - 0.1, t[3] - 0.1)),
       unread({ dataset_id: 'far' }, { z: 8, x: 90, y: 97 })],
      [], view);
    expect(got.map((m) => m.id)).toEqual(['west']);
  });

  it('marks maps drawn or outlined, and drawn wins mid-zoom', () => {
    const got = collectInView(
      [unread({ dataset_id: 'both', minzoom: 8 }, { z: 8, x: 70, y: 97 })],
      [unread({ dataset_id: 'state', minzoom: 10, title: 'State map', map_scale: '1:500K' }, { z: 8, x: 70, y: 97 }),
       unread({ dataset_id: 'both', minzoom: 8, title: 'Both' }, { z: 8, x: 70, y: 97 })],
      around);
    const by = Object.fromEntries(got.map((m) => [m.id, m]));
    expect(by.state).toMatchObject({ drawn: false, minzoom: 10, title: 'State map', map_scale: '1:500K' });
    expect(by.both).toMatchObject({ drawn: true, title: 'Both' });
  });

  it('finds tiles past the antimeridian', () => {
    // A view of the Aleutians, west of -180: the tile is numbered at +172.
    const a = tileBounds(6, 62, 19);
    const got = collectInView([unread({ dataset_id: 'ak', minzoom: 6 }, { z: 6, x: 62, y: 19 })], [],
                              [a[0] - 360 - 1, a[1] - 1, a[2] - 360 + 1, a[3] + 1]);
    expect(got.map((m) => m.id)).toEqual(['ak']);
  });

  it('ignores features without a map', () => {
    expect(collectInView([unread({}, { z: 8, x: 70, y: 97 })], [], around)).toEqual([]);
  });
});

describe('sortMaps', () => {
  it('puts drawn maps first, most detailed on top, then outlines soonest drawn', () => {
    const m = (id: string, drawn: boolean, minzoom: number): MapInView => ({ id, drawn, minzoom });
    const sorted = sortMaps([m('state', true, 5), m('quad-b', true, 10), m('quad-a', true, 10),
                             m('o12', false, 12), m('o9', false, 9)], (x) => x.id);
    expect(sorted.map((x) => x.id)).toEqual(['quad-a', 'quad-b', 'state', 'o9', 'o12']);
  });
});

describe('shownFilter', () => {
  it('leaves out hidden maps by lookup, each once', () => {
    expect(shownFilter([])).toEqual(['boolean', true]);
    expect(shownFilter(['a', 'b', 'a'])).toEqual(['match', ['get', 'dataset_id'], ['a', 'b'], false, true]);
  });

  it('keeps to the series filter’s maps, less the hidden ones', () => {
    expect(shownFilter([], ['a', 'b'])).toEqual(['match', ['get', 'dataset_id'], ['a', 'b'], true, false]);
    expect(shownFilter(['b', 'z'], ['a', 'b'])).toEqual(['match', ['get', 'dataset_id'], ['a'], true, false]);
    // A match needs a label: nothing left is nothing drawn.
    expect(shownFilter(['a'], ['a'])).toEqual(['boolean', false]);
    expect(shownFilter([], [])).toEqual(['boolean', false]);
    expect(shownFilter(['a'], null)).toEqual(['match', ['get', 'dataset_id'], ['a'], false, true]);
  });
});
