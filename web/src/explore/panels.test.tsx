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
    expect(t).toContain('4 units match “loess”; the 3 with polygons are highlighted');   // Qel, and the Qo pair (codes not indexed)
  });

  it('lists a unit on several maps once in the report', () => {
    const html = renderToStaticMarkup(
      <ReportPanel data={report} onRow={() => {}} onGroup={() => {}} onZoom={() => {}} />);
    const t = text(html);
    expect(t).toContain('Units on several maps');
    const groups = html.slice(html.indexOf('Units on several maps'), html.indexOf('class="ds"'));
    expect(text(groups)).toMatch(/Qel Loess · 4 maps 15/);
    // Each map's own list marks the unit as on several maps.
    expect((t.match(/· on 4 maps/g) ?? []).length).toBe(5);   // 12D lists Qel and Qel?
  });

  it('reads a report saved before unit groups', () => {
    const { unit_groups: _, ...old } = report;
    const t = text(renderToStaticMarkup(<ReportPanel data={old as Report} />));
    expect(t).not.toContain('Units on several maps');
    expect(t).not.toContain('on 4 maps');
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
    expect(body(() => {})).toContain('turn this map off');
    expect(body()).not.toContain('turn this map off');
  });
});
