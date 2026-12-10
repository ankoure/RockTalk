// @vitest-environment jsdom
// The Maps control's list: turning maps off and on, one at a time and all
// at once.
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it } from 'vitest';

import type { MapInView } from './inView';
import { MapsPanel } from './MapsControl';
import { NO_FILTER, filteredIds, publisherFacets, type SeriesFilter } from './series';
import type { DatasetEntry } from './unitFiles';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const MAPS: MapInView[] = [
  { id: 'state', drawn: true, minzoom: 5 },
  { id: 'quad', drawn: true, minzoom: 10 },
  { id: 'atlas', drawn: false, minzoom: 12, title: 'County atlas (outline)', map_scale: '1:12K' },
];
const DATASETS: Record<string, DatasetEntry> = {
  state: { title: 'Geologic map of Nebraska', map_scale: '1:1M', publisher: 'CSD', text_public: true },
  quad: { title: 'Surficial geology of the Ashland East quadrangle', map_scale: '1:24K',
          quadname: 'Ashland East, Nebraska', text_public: true },
};

let el: HTMLDivElement;
let root: Root;
let hidden: ReadonlySet<string>;
let peeked: (string | null)[];

function render(maps: MapInView[] | null = MAPS) {
  act(() => root.render(
    <MapsPanel maps={maps} datasets={DATASETS} hidden={hidden} onPeek={(id) => peeked.push(id)}
               setHidden={(next) => { hidden = next; render(maps); }} />));
}
const rows = () => [...el.querySelectorAll('.maps-list li')].map((li) => ({
  title: li.querySelector('.maps-title')?.textContent,
  on: (li.querySelector('input[type=checkbox]') as HTMLInputElement).checked,
}));
const button = (text: string) => [...el.querySelectorAll('button')].find((b) => b.textContent === text)!;
const click = (node: Element) => act(() => (node as HTMLElement).click());

beforeEach(() => {
  el = document.createElement('div');
  document.body.appendChild(el);
  root = createRoot(el);
  hidden = new Set();
  peeked = [];
});
afterEach(() => {
  act(() => root.unmount());
  el.remove();
});

describe('MapsPanel', () => {
  it('lists the maps in view: drawn first, most detailed on top, then outlines', () => {
    render();
    expect(rows()).toEqual([
      { title: 'Surficial geology of the Ashland East quadrangle', on: true },
      { title: 'Geologic map of Nebraska', on: true },
      { title: 'County atlas (outline)', on: true },
    ]);
    expect(el.textContent).toContain('3 maps in view');
    expect(el.querySelector('.maps-sub')?.textContent).toContain('Outlines only');
    expect([...el.querySelectorAll('.chip')].map((c) => c.textContent)).toEqual(['1:24K', '1:1M', '1:12K']);
    expect(el.querySelector('.maps-filter')).toBeNull();   // a short list needs no filter
  });

  it('turns one map off and on', () => {
    render();
    click(el.querySelectorAll('input[type=checkbox]')[0]);
    expect([...hidden]).toEqual(['quad']);
    expect(rows()[0].on).toBe(false);
    expect(el.querySelector('li.off .maps-title')?.textContent).toContain('Ashland East');
    click(el.querySelectorAll('input[type=checkbox]')[0]);
    expect(hidden.size).toBe(0);
  });

  it('shows only one map, and all of them again', () => {
    render();
    click(el.querySelectorAll('.maps-only')[1]);
    expect([...hidden].sort()).toEqual(['atlas', 'quad']);
    expect(button('Hide all').disabled).toBe(false);
    click(button('Show all'));
    expect(hidden.size).toBe(0);
    expect(button('Show all').disabled).toBe(true);
    click(button('Hide all'));
    expect([...hidden].sort()).toEqual(['atlas', 'quad', 'state']);
    expect(button('Hide all').disabled).toBe(true);
  });

  it('keeps maps turned off out of view, and offers them back', () => {
    hidden = new Set(['elsewhere', 'quad']);
    render();
    expect(el.querySelector('.maps-elsewhere')?.textContent).toContain('1 map off outside the view');
    click(button('Turn it on'));
    expect([...hidden]).toEqual(['quad']);
    expect(el.querySelector('.maps-elsewhere')).toBeNull();
  });

  it('filters a long list by title, quad or publisher, and acts on what it lists', () => {
    const many = [...MAPS, ...Array.from({ length: 8 }, (_, i) => ({ id: `m${i}`, drawn: true, minzoom: 8,
                                                                    title: `Sheet ${i}` }))];
    render(many);
    const input = el.querySelector('.maps-filter') as HTMLInputElement;
    expect(input).not.toBeNull();
    act(() => {
      // React listens for input events, with the value set the way a user's typing sets it.
      Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!.call(input, 'ashland');
      input.dispatchEvent(new Event('input', { bubbles: true }));
    });
    expect(rows().map((r) => r.title)).toEqual(['Surficial geology of the Ashland East quadrangle']);
    expect(el.textContent).toContain('1 of 11 maps in view');
    click(button('Hide these'));
    expect([...hidden]).toEqual(['quad']);
  });

  it('outlines the map whose row the pointer is on', () => {
    render();
    act(() => {
      el.querySelector('.maps-list li')!.dispatchEvent(new MouseEvent('mouseover', { bubbles: true }));
    });
    act(() => {
      el.querySelector('.maps-list')!.dispatchEvent(new MouseEvent('mouseout', { bubbles: true }));
    });
    expect(peeked).toEqual(['quad', null]);
  });

  describe('the series filter', () => {
    const SERIES: Record<string, DatasetEntry> = {
      state: { title: 'Geologic map of Nebraska', publisher: 'CSD', series: 'Geologic Maps and Charts',
               scale_denominator: 1000000, text_public: true },
      quad: { title: 'Ashland East quadrangle', publisher: 'USGS', series: 'Scientific Investigations Map SIM-1',
              scale_denominator: 24000, text_public: true },
      atlas: { title: 'County atlas', publisher: 'USGS', series: 'Open-File Report OF-2',
               scale_denominator: 12000, text_public: true },
    };
    const facets = publisherFacets(SERIES);
    let filter: SeriesFilter;
    const renderFiltered = (maps: MapInView[] | null = MAPS) => {
      act(() => root.render(
        <MapsPanel maps={maps} datasets={SERIES} hidden={hidden} onPeek={() => {}}
                   setHidden={(next) => { hidden = next; renderFiltered(maps); }}
                   facets={facets} filter={filter} only={filteredIds(SERIES, filter)}
                   setFilter={(next) => { filter = next; renderFiltered(maps); }} />));
    };
    const selects = () => [...el.querySelectorAll('.maps-series select')] as HTMLSelectElement[];
    const choose = (select: HTMLSelectElement, value: string) => act(() => {
      select.value = value;
      select.dispatchEvent(new Event('change', { bubbles: true }));
    });
    beforeEach(() => { filter = NO_FILTER; });

    it('offers every publisher, then the series of the one chosen', () => {
      renderFiltered();
      expect(selects()).toHaveLength(2);
      expect([...selects()[1].options].map((o) => o.textContent)).toEqual(['any', 'CSD (1)', 'USGS (2)']);
      choose(selects()[1], 'USGS');
      expect(filter).toEqual({ publisher: 'USGS', series: '', scale: '' });
      expect([...selects()[2].options].map((o) => o.textContent))
        .toEqual(['any (2)', 'Open-File Report (1)', 'Scientific Investigations Map (1)']);
      choose(selects()[2], 'scientific investigations map');
      expect(filter).toEqual({ publisher: 'USGS', series: 'scientific investigations map', scale: '' });
      // Another publisher has other series.
      choose(selects()[1], 'CSD');
      expect(filter).toEqual({ publisher: 'CSD', series: '', scale: '' });
    });

    it('narrows by scale, alone or within a publisher', () => {
      renderFiltered();
      expect([...selects()[0].options].map((o) => o.textContent)).toEqual(
        ['any', '1:25K and larger (2)', '1:25K to 1:63K (0)', '1:63K to 1:250K (0)', 'Smaller than 1:250K (1)']);
      choose(selects()[0], 'small');
      expect(filter).toEqual({ publisher: '', series: '', scale: 'small' });
      expect(rows().map((r) => r.title)).toEqual(['Geologic map of Nebraska']);
      // The scale stays as the publisher changes, and counts that publisher's maps.
      choose(selects()[1], 'USGS');
      expect(filter).toEqual({ publisher: 'USGS', series: '', scale: 'small' });
      expect(selects()[0].options[4].textContent).toBe('Smaller than 1:250K (0)');
      expect(el.textContent).toContain('No map in view passes the filter.');
    });

    it('lists only the maps it leaves, and says how many it leaves out', () => {
      filter = { publisher: 'USGS', series: '', scale: '' };
      renderFiltered();
      expect(rows().map((r) => r.title)).toEqual(['Ashland East quadrangle', 'County atlas']);
      expect(el.textContent).toContain('2 maps in view');
      expect(el.querySelector('.maps-others')?.textContent).toContain('1 other map in view isn’t drawn');
      // "Only this" and "Hide all" act on the maps listed.
      click(button('Hide all'));
      expect([...hidden].sort()).toEqual(['atlas', 'quad']);
      click(button('Take it off'));
      expect(filter).toEqual(NO_FILTER);
      expect(rows()).toHaveLength(3);
      expect(el.querySelector('.maps-others')).toBeNull();
    });

    it('stays in reach where it leaves no map in view', () => {
      filter = { publisher: 'USGS', series: 'open file report', scale: '' };
      renderFiltered([MAPS[0]]);
      expect(el.textContent).toContain('No map in view passes the filter.');
      expect(selects()).toHaveLength(3);
      click(button('Take it off'));
      expect(rows()).toHaveLength(1);
    });
  });

  it('says when the view is being read, or holds no map', () => {
    render(null);
    expect(el.textContent).toBe('Reading the view…');
    hidden = new Set(['x']);
    render([]);
    expect(el.textContent).toContain('No maps in view.');
    expect(el.textContent).toContain('1 map off outside the view');
  });
});
