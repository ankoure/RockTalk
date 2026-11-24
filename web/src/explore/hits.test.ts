import { describe, expect, it } from 'vitest';

import type { Unit, UnitGroup, UnitGroupMember } from '../api/types';
import { groupTargets, hitsOf, mergeHits, unitFeatureCount, unitTargets } from './hits';

const ds = (id: string) => ({
  id, title: `Sheet ${id}`, authors: null, publisher: 'CGS', series: null, publication_date: null,
  map_scale: '1:100,000', classification: 'surficial' as const, source_url: null,
});

const member = (id: string, codes: string[], count: number | null): UnitGroupMember => ({
  unit_id: `u-${id}`, unit_code: 'Qel', unit_code_norm: 'Qel', name: 'Loess',
  has_features: codes.length > 0, feature_count: count, feature_codes: codes, text_variant: 1,
  dataset: ds(id),
});

const QEL: UnitGroup = {
  id: 4, kind: 'same_text', member_count: 3, text_variants: 1, label: null,
  members: [member('12', ['Qel', 'Qel?'], 4), member('15', [], 0), member('17', ['Qel'], null)],
};

const unit = (group: UnitGroup | null): Unit => ({
  id: 'u-12', unit_code: 'Qel', unit_code_norm: 'Qel', name: 'Loess', full_name: null, age: null,
  geomaterial: null, geomaterial_std: null, rank: 1, snippet_html: null,
  description_source: 'gems_dmu', extraction_confidence: null, has_features: true,
  feature_codes: ['Qel', 'Qel?'], feature_count: 4, dataset: ds('12'), text_unit_id: 'u-12', group,
});

describe('unit groups (#222)', () => {
  it('highlights a group on each map that has its polygons', () => {
    expect(groupTargets(QEL)).toEqual([{ dataset_id: '12', feature_codes: ['Qel', 'Qel?'] },
                                       { dataset_id: '17', feature_codes: ['Qel'] }]);
    expect(unitTargets(unit(QEL))).toEqual(groupTargets(QEL));
    expect(unitTargets(unit(null))).toEqual([{ dataset_id: '12', feature_codes: ['Qel', 'Qel?'] }]);
    expect(unitTargets({ ...unit(null), has_features: false })).toEqual([]);
  });

  it('sums a group\'s polygons over the maps that know theirs', () => {
    expect(unitFeatureCount(unit(QEL))).toBe(4);
    expect(unitFeatureCount(unit(null))).toBe(4);
    const unknown = { ...QEL, members: [member('17', ['Qel'], null)] };
    expect(unitFeatureCount(unit(unknown))).toBeNull();
  });

  it('merges hits without changing either', () => {
    const a = hitsOf([{ dataset_id: 'x', feature_codes: ['Qa'] }]);
    const b = hitsOf([{ dataset_id: 'x', feature_codes: ['Qel'] }, { dataset_id: 'y', feature_codes: ['Qel'] }]);
    const m = mergeHits(a, b);
    expect([...m.get('x')!]).toEqual(['Qa', 'Qel']);
    expect([...m.get('y')!]).toEqual(['Qel']);
    expect([...a.get('x')!]).toEqual(['Qa']);
    expect(mergeHits(a, undefined)).toBe(a);
    expect(mergeHits(new Map(), b)).toBe(b);
  });
});
