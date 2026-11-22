// Response shapes, from the API's committed spec (docs/openapi.json) through
// openapi-typescript: `npm run api-types` regenerates schema.d.ts, and CI
// checks it is current.
import type { components } from './schema';

type S = components['schemas'];
export type Report = S['Report'];
export type ReportDataset = S['ReportDataset'];
export type ReportUnit = S['ReportUnit'];
export type FeaturesAt = S['FeaturesAt'];
export type FeatureHere = S['FeatureHere'];
export type DatasetInfo = S['DatasetInfo'];
export type UnitSearchResults = S['UnitSearchResults'];
export type Unit = S['Unit'];
export type UnitExtent = S['UnitExtent'];
export type DescriptionSource = Unit['description_source'];
export type Classification = DatasetInfo['classification'];

export type BBox = [number, number, number, number];

// From #188 (GET /api/me) and #184 (POST /api/session/tiles). They aren't in
// the spec until those PRs merge; an API without them answers 404, which the
// app takes as "not available here".
export interface Me {
  user_id: string | null;
  email: string | null;
  api_key_id: string | null;
  api_key_name: string | null;
}

export interface TileSession {
  expires_at: string;
  resource: string;
}
