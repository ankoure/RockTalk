// @vitest-environment jsdom
// A box's report, with the maps' unit files: a unit's row opens to its map's
// own description, without the row being picked.
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import type { Report, UnitSearchResults } from '../api/types';
import { quoteText } from './bits';
import fixture from './fixtures/unit_groups.json';
import { ReportPanel, UnitsPanel } from './panels';
import { filesBase, UnitFiles } from './unitFiles';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

const TILES = 'https://rocktalk.example/tiles/r1/features.pmtiles';
const report = fixture.report as Report;
const [first, second] = report.datasets;

function filesOf(served: Record<string, unknown>, status = 403) {
  const asked: string[] = [];
  const files = new UnitFiles(TILES, async (url) => {
    asked.push(url.slice(filesBase(TILES).length));
    const name = asked[asked.length - 1];
    return name in served ? new Response(JSON.stringify(served[name]), { status: 200 })
                          : new Response('', { status });
  });
  return { asked, files };
}

const datasets = { datasets: {
  [first.id]: { title: first.title, text_public: true },
  [second.id]: { title: second.title, text_public: false },
} };
const LONG = `Wind-blown silt. ${'Massive, calcareous, pale brown. '.repeat(30)}`;

let el: HTMLDivElement, root: Root;
beforeEach(() => { el = document.createElement('div'); document.body.append(el); root = createRoot(el); });
afterEach(() => { act(() => root.unmount()); el.remove(); });

const settle = () => act(async () => { await new Promise((r) => setTimeout(r, 0)); });
const readButtons = () => [...el.querySelectorAll<HTMLButtonElement>('button.row-read')];
const named = (name: string) => readButtons().filter((b) => b.getAttribute('aria-label')?.endsWith(name));

describe('descriptions in a box’s report', () => {
  it('lists the rows as before without the files', () => {
    act(() => root.render(<ReportPanel data={report} />));
    expect(readButtons()).toHaveLength(0);
  });

  it('opens a row to its map’s description, fetched once, and leaves the row unpicked', async () => {
    const { asked, files } = filesOf({
      'datasets.json': datasets,
      [`units/${first.id}.json`]: { units: { Qel: {
        name: 'Loess', age_text: 'Holocene', description: LONG, description_source: 'pdf_text',
        description_from: { dataset_id: second.id, label: 'Description from OF-22-18D, a neighboring map',
                            unit_code_norm: 'Qel' } } } },
    });
    const onRow = vi.fn();
    act(() => root.render(<ReportPanel data={report} files={files} onRow={onRow} onGroup={() => {}} />));
    // A code the map has no unit for has nothing to read.
    const table = el.querySelectorAll('.ds:not(.groups) table.units')[0];
    expect(table.querySelectorAll('tbody tr')).toHaveLength(first.units.length);
    expect(table.querySelectorAll('button.row-read')).toHaveLength(first.units.filter((u) => u.unit_id).length);

    const button = table.querySelector<HTMLButtonElement>('button.row-read')!;
    expect(button.getAttribute('aria-label')).toBe('Read description of Qel Loess');
    expect(button.getAttribute('aria-expanded')).toBe('false');
    act(() => button.click());
    await settle();
    expect(onRow).not.toHaveBeenCalled();
    expect(button.getAttribute('aria-expanded')).toBe('true');
    const open = document.getElementById(button.getAttribute('aria-controls')!)!;
    expect(open.textContent).toContain('Holocene');
    // Opened to be read: all of it, with no second click.
    expect(open.textContent).toContain(LONG);
    expect(open.textContent).not.toContain('Read full description');
    expect(open.textContent).toContain('Description from the text of the map’s PDF.');
    expect(open.textContent).toContain('Description from OF-22-18D, a neighboring map');

    act(() => button.click());
    expect(el.querySelector('tr.row-text')).toBeNull();
    act(() => button.click());
    await settle();
    expect(asked.filter((a) => a.startsWith('units/'))).toEqual([`units/${first.id}.json`]);
  });

  it('says why a row has no text: none given, kept behind the sign-in, or no files', async () => {
    const { files } = filesOf({
      'datasets.json': datasets,
      [`units/${first.id}.json`]: { units: { Qel: { name: 'Loess' } } },
      [`units/${second.id}.json`]: { units: { Qel: { name: 'Loess', description_source: 'gems_dmu' } } },
    });
    act(() => root.render(<ReportPanel data={report} files={files} />));
    const tables = el.querySelectorAll('.ds:not(.groups) table.units');
    for (const t of [tables[0], tables[1]]) act(() => t.querySelector<HTMLButtonElement>('button.row-read')!.click());
    await settle();
    const texts = [...el.querySelectorAll('tr.row-text')].map((r) => r.textContent);
    expect(texts[0]).toContain('This map gives no description for this unit.');
    expect(texts[1]).toContain('keep its descriptions out of the public map files. Click one of the unit’s polygons');

    act(() => root.unmount());
    root = createRoot(el);
    act(() => root.render(<ReportPanel data={report} files={filesOf({}).files} saved />));
    expect(el.textContent).toContain('Descriptions are as today’s map files give them, which may be newer than this report.');
    act(() => readButtons()[0].click());
    await settle();
    expect(el.querySelector('tr.row-text')!.textContent).toContain('These map files carry no descriptions.');
  });

  it('offers to try again when a map’s file can’t be loaded', async () => {
    const { files } = filesOf({ 'datasets.json': datasets }, 500);
    act(() => root.render(<ReportPanel data={report} files={files} />));
    act(() => el.querySelector<HTMLButtonElement>('.ds:not(.groups) button.row-read')!.click());
    await settle();
    const row = el.querySelector('tr.row-text')!;
    expect(row.textContent).toContain('Couldn’t load this map’s descriptions');
    expect(row.querySelector('button.link-button')!.textContent).toBe('Try again');
  });

  it('opens a unit on several maps to each map’s own text, under its title', async () => {
    const group = report.unit_groups![0];
    const served: Record<string, unknown> = { 'datasets.json': datasets };
    group.maps.forEach((m, i) => {
      served[`units/${m.dataset_id}.json`] = { units: { [m.unit_codes[0]]: { description: `Text of sheet ${i}.` } } };
    });
    const { files } = filesOf(served);
    const onGroup = vi.fn();
    act(() => root.render(<ReportPanel data={report} files={files} onRow={() => {}} onGroup={onGroup} />));
    act(() => el.querySelector<HTMLButtonElement>('.ds.groups button.row-read')!.click());
    await settle();
    expect(onGroup).not.toHaveBeenCalled();
    const row = el.querySelector('.ds.groups tr.row-text')!;
    expect(row.querySelectorAll('.row-map-title')).toHaveLength(group.maps.length);
    group.maps.forEach((m, i) => {
      expect(row.textContent).toContain(m.title!);
      expect(row.textContent).toContain(`Text of sheet ${i}.`);
    });
    expect(named('description of Qel Loess').length).toBeGreaterThan(1);
  });
});

describe('reading a search result in full', () => {
  const units = fixture.units as UnitSearchResults;
  const hit = units.units[0];

  it('opens the card to each map’s own words, with one copy for words and citation', async () => {
    const served: Record<string, unknown> = { 'datasets.json': { datasets: Object.fromEntries(
      hit.group!.members.map((m) => [m.dataset.id, { title: m.dataset.title, text_public: true }])) } };
    for (const m of hit.group!.members) {
      served[`units/${m.dataset.id}.json`] = { units: { Qel: {
        name: 'Loess', description: `Silt, as ${m.dataset.title} has it.`, description_source: 'pdf_ocr' } } };
    }
    const { files } = filesOf(served);
    const onFocus = vi.fn();
    act(() => root.render(<UnitsPanel data={units} active={null} onFocus={onFocus} files={files} />));
    const read = [...el.querySelectorAll<HTMLButtonElement>('button.read-more')][0];
    expect(read.textContent).toBe('Read description');
    act(() => read.click());
    await settle();
    expect(onFocus).not.toHaveBeenCalled();           // reading is not picking
    expect(read.getAttribute('aria-expanded')).toBe('true');
    const open = document.getElementById(read.getAttribute('aria-controls')!)!;
    for (const m of hit.group!.members) expect(open.textContent).toContain(`Silt, as ${m.dataset.title} has it.`);
    expect(open.textContent!.match(/Copy with citation/g)).toHaveLength(hit.group!.members.length);
    act(() => (open.querySelector('.desc') as HTMLElement).click());
    expect(onFocus).not.toHaveBeenCalled();           // nor is a click in the text
  });

  it('has no link without the maps’ files', () => {
    act(() => root.render(<UnitsPanel data={units} active={null} onFocus={() => {}} />));
    expect(el.querySelector('button.read-more')).toBeNull();
  });

  it('copies the unit, the words, where they are from, and the citation', () => {
    expect(quoteText({ code: 'Qel', name: 'Loess', description: ' Wind-blown silt. ', source: 'gems_dmu',
                       citation: 'Shroba, 2002, A map.' }))
      .toBe('Qel Loess\nWind-blown silt.\n\nShroba, 2002, A map.');
    expect(quoteText({ code: 'Qel', name: null, description: 'Silt.', source: 'pdf_ocr',
                       borrowed: 'Description from OF-22-18D, a neighboring map', citation: 'A citation.' }))
      .toBe('Qel\nSilt.\n\nDescription from OF-22-18D, a neighboring map.\n'
        + 'Description from OCR of a scanned sheet, so words may be misread.\n\nA citation.');
  });
});
