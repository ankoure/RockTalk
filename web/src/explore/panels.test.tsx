// The panels and the popup with unit groups (#222), rendered to HTML. The
// fixture is what the API answered for a synthetic copy of Colorado GS's Qel
// on the four OF-22 sheets (2x2), seeded in a local Postgres (the texts and
// counts are made up): /units?q=loess, a /report over the block and a
// /features/at on OF-22-18D.
import { renderToStaticMarkup } from 'react-dom/server';
import { describe, expect, it } from 'vitest';

import type { FeaturesAt, Report, UnitSearchResults } from '../api/types';
import fixture from './fixtures/unit_groups.json';
import { PopupBody } from './MapPopup';
import { ReportPanel, UnitsPanel } from './panels';

const units = fixture.units as UnitSearchResults;
const report = fixture.report as Report;
const featuresAt = fixture.features_at as FeaturesAt;
const text = (html: string) =>
  html.replace(/<!-- -->/g, '').replace(/<[^>]+>/g, ' ').replace(/\s+/g, ' ');

describe('unit groups in the panels (#222)', () => {
  it('shows a unit on four sheets as one search hit', () => {
    const html = renderToStaticMarkup(<UnitsPanel data={units} active={null} onFocus={() => {}} />);
    const t = text(html);
    expect((t.match(/Qel/g) ?? []).length).toBe(1);
    expect(t).toContain('Also on 3 neighbouring maps: OF-22-15D, OF-22-17D, OF-22-18D');
    expect(t).toContain('15 polygons');                  // summed over the four sheets
    // 18D words it differently from the other three (two texts).
    expect(t).toContain('Its maps describe it in 2 different texts; this is the one that matched.');
    expect(t).toContain('4 units match “loess”. The 3 with polygons are highlighted');   // Qel, and the Qo pair (codes not indexed)
  });

  it('says when the matches listed are only the first of them', () => {
    const cut = { ...units, limit: units.units.length };
    const t = text(renderToStaticMarkup(<UnitsPanel data={cut} active={null} onFocus={() => {}} />));
    expect(t).toContain('4+ units match');
    expect(t).toContain(`These are the first 4: add a word${cut.bbox ? '' : ' or draw a box'} to narrow them.`);
    expect(text(renderToStaticMarkup(<UnitsPanel data={units} active={null} onFocus={() => {}} />)))
      .not.toContain('These are the first');
  });

  it('lists a unit on several maps once in the report', () => {
    const html = renderToStaticMarkup(
      <ReportPanel data={report} onRow={() => {}} onGroup={() => {}} onZoom={() => {}} />);
    const t = text(html);
    expect(t).toContain('Units on several maps');
    const groups = html.slice(html.indexOf('Units on several maps'), html.indexOf('class="ds"'));
    // The maps are named in the row, behind "4 maps", not in a tooltip.
    expect(text(groups)).toMatch(/Qel Loess 4 maps .+ 15/);
    expect(groups).toMatch(/<details class="row-maps"><summary>4 maps<\/summary><ul><li>/);
    expect(t).toContain('Unit Name Polygons');
    // Each map's own list marks the unit as on several maps.
    expect((t.match(/· on 4 of this box’s maps/g) ?? []).length).toBe(5);   // 12D lists Qel and Qel?
  });

  it('reads a report saved before unit groups', () => {
    const { unit_groups: _, ...old } = report;
    const t = text(renderToStaticMarkup(<ReportPanel data={old as Report} />));
    expect(t).not.toContain('Units on several maps');
    expect(t).not.toContain('on 4 of this box’s maps');
  });

  it('says where else a clicked unit is mapped', () => {
    const html = renderToStaticMarkup(
      <PopupBody content={{ kind: 'features', data: featuresAt }} isHit={() => false} onZoomIn={() => {}} />);
    expect(text(html)).toContain(
      'Also on 3 neighbouring maps, highlighted: OF-22-12D, OF-22-15D, OF-22-17D');
  });

  it('offers to turn a clicked map off, where the page can', () => {
    const body = (onOff?: (id: string) => void) => text(renderToStaticMarkup(
      <PopupBody content={{ kind: 'features', data: featuresAt }} isHit={() => false} onZoomIn={() => {}}
                 onOff={onOff} />));
    expect(body(() => {})).toContain('Turn this map off');
    expect(body()).not.toContain('Turn this map off');
  });
});

describe('the panels by keyboard', () => {
  it('gives each unit row of a report on the map a button, and none where it is only read', () => {
    const picked = renderToStaticMarkup(
      <ReportPanel data={report} activeRow="group:1" onRow={() => {}} onGroup={() => {}} onZoom={() => {}} />);
    const rows = (picked.match(/<tbody>.*?<\/tbody>/gs) ?? []).join('').match(/<tr/g)?.length ?? 0;   // not the header rows
    expect(rows).toBeGreaterThan(0);
    expect((picked.match(/<button type="button" class="row-pick"/g) ?? []).length).toBe(rows);
    expect(picked).toMatch(/class="row-pick" aria-pressed="(true|false)" aria-label="Highlight Qel Loess"/);
    expect(renderToStaticMarkup(<ReportPanel data={report} />)).not.toContain('row-pick');
  });

  it('makes a search hit’s title its button, with no button around the source link', () => {
    const html = renderToStaticMarkup(<UnitsPanel data={units} active={0} onFocus={() => {}} />);
    expect(html).not.toContain('role="button"');
    // A unit with no polygons has nothing to pick on the map: its title is text.
    expect((html.match(/<h3><button type="button" class="link"/g) ?? []).length).toBe(3);
    expect((html.match(/aria-pressed="true"/g) ?? []).length).toBe(1);
    // With one picked, the header says so, and how to get the rest back.
    expect(text(html)).toContain('Click it again to highlight all 3 with polygons.');
  });

  it('cites every map where it is listed, with a way to copy one or all', () => {
    const r = text(renderToStaticMarkup(<ReportPanel data={report} />));
    expect(r).toContain(`Copy all ${report.datasets.length} citations`);
    expect((r.match(/Copy citation/g) ?? []).length).toBe(report.datasets.length);
    const u = text(renderToStaticMarkup(<UnitsPanel data={units} active={null} onFocus={() => {}} />));
    expect((u.match(/Copy citation/g) ?? []).length).toBe(units.units.length);
  });

  it('says when a result’s map is turned off, with the way to turn it on', () => {
    const off = { hidden: new Set([units.units[0].dataset.id, report.datasets[0].id]), onShow: () => {} };
    expect(text(renderToStaticMarkup(<UnitsPanel data={units} active={null} onFocus={() => {}} off={off} />)))
      .toMatch(/turned off.*Turn (it|them) on/);
    expect(text(renderToStaticMarkup(<ReportPanel data={report} off={off} />)))
      .toContain('This map is turned off, so its polygons aren’t drawn. Turn it on');
    expect(text(renderToStaticMarkup(<ReportPanel data={report} off={{ ...off, hidden: new Set() }} />)))
      .not.toContain('turned off');
  });

  it('says when a classification kept only some of the matches', () => {
    const only = { classification: 'surficial', fetched: 100 };
    expect(text(renderToStaticMarkup(<UnitsPanel data={units} active={null} onFocus={() => {}} only={only} />)))
      .toContain('These are the surficial maps’ among the first 100 matches.');
    expect(text(renderToStaticMarkup(
      <UnitsPanel data={{ ...units, units: [] }} active={null} onFocus={() => {}} only={only} />)))
      .toContain('None of the first 100 matches is on a surficial map.');
  });

  it('says what the classification left unread when the search stopped at its limit', () => {
    const at = (fetched: number, list = units.units) => text(renderToStaticMarkup(
      <UnitsPanel data={{ ...units, units: list, limit: 100 }} active={null} onFocus={() => {}}
                  only={{ classification: 'surficial', fetched }} />));
    expect(at(100)).toContain('The search stops at 100, so later matches weren’t looked at: add a word or draw a box');
    expect(at(100)).toMatch(/^\s*\d+\+ units match/);
    expect(at(100, [])).toContain('later matches weren’t looked at');
    expect(at(40)).not.toContain('later matches');
  });

  it('doesn’t tell the reader to click where no unit has polygons', () => {
    const none = units.units.filter((u) => u.unit_code === 'Qa');   // no polygons carry its code
    expect(none).toHaveLength(1);
    const t = text(renderToStaticMarkup(
      <UnitsPanel data={{ ...units, units: none }} active={null} onFocus={() => {}} />));
    expect(t).toContain('None has polygons on the map, so nothing is highlighted.');
    expect(t).not.toContain('Click one');
  });

  it('offers "Zoom to" only on the picked record, and "Zoom to map" on each map', () => {
    const go = async () => true;
    const idle = text(renderToStaticMarkup(
      <ReportPanel data={report} onRow={() => {}} onGroup={() => {}} onZoom={() => {}} onZoomRow={go} onZoomGroup={go} />));
    expect((idle.match(/Zoom to map/g) ?? []).length).toBe(report.datasets.length);
    expect(idle.replace(/Zoom to map/g, '')).not.toContain('Zoom to');
    const picked = text(renderToStaticMarkup(
      <ReportPanel data={report} activeRow="group:1" onRow={() => {}} onGroup={() => {}} onZoom={() => {}}
                   onZoomRow={go} onZoomGroup={go} />));
    expect((picked.replace(/Zoom to map/g, '').match(/Zoom to/g) ?? []).length).toBe(1);
    // A map's title is text: nothing hidden in it.
    expect(renderToStaticMarkup(<ReportPanel data={report} onZoom={() => {}} />)).not.toContain('<h3><button');
    // Read on the report page, nothing zooms.
    expect(text(renderToStaticMarkup(<ReportPanel data={report} />))).not.toContain('Zoom to');

    const hits = (active: number | null) => text(renderToStaticMarkup(
      <UnitsPanel data={units} active={active} onFocus={() => {}} onZoom={go} />));
    expect(hits(null)).not.toContain('Zoom to');
    expect((hits(0).match(/Zoom to/g) ?? []).length).toBe(1);
    expect(hits(null)).toContain('Click one to highlight it alone.');
  });

  it('says what to try when nothing is found', () => {
    expect(text(renderToStaticMarkup(<ReportPanel data={{ ...report, datasets: [] }} />)))
      .toContain('No maps intersect this box. Try a larger box');
    const none = { ...units, units: [], bbox: [-105, 39, -104, 40] } as UnitSearchResults;
    expect(text(renderToStaticMarkup(
      <UnitsPanel data={none} active={null} onFocus={() => {}} onEverywhere={() => {}} />)))
      .toContain('Check the spelling or try other words, or search every map instead .');
  });
});
