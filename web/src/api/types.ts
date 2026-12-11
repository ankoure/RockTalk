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
export type DescriptionFrom = S['DescriptionFrom'];
export type UnitSearchResults = S['UnitSearchResults'];
export type Unit = S['Unit'];
export type UnitExtent = S['UnitExtent'];
export type UnitGroup = S['UnitGroup'];
export type UnitGroupMember = S['UnitGroupMember'];
export type ReportUnitGroup = S['ReportUnitGroup'];
export type DescriptionSource = Unit['description_source'];
export type Classification = DatasetInfo['classification'];

export type BBox = [number, number, number, number];

export type ReportJob = S['ReportJob'];
export type ReportJobList = S['ReportJobList'];
export type ReportRequest = S['ReportRequest'];
export type ReportStatus = ReportJob['status'];
export type ReportFile = S['ReportFile'];
export type OutputFormat = ReportFile['format'];

export type Me = S['Me'];
export type TileSession = S['TileSession'];
