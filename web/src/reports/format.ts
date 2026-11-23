// How reports are described on the page: their box, size, status and timings.

import type { BBox, ReportRequest, ReportStatus } from '../api/types';

/** report_job.Caps' default cap for a job with polygons (REPORT_JOB_MAX_AREA_KM2).
 *  The API checks it too, and its answer wins. Jobs without polygons have no cap. */
export const JOB_GEOMETRY_MAX_KM2 = 10_000;

/** Gzipped results bigger than this aren't loaded into the page to show; they
 *  are downloaded. A summary is a few KB; polygons can run to tens of MB. */
export const VIEW_MAX_BYTES = 5_000_000;

const EARTH_RADIUS_KM = 6371.0088; // rocktalk/api/search.py

/** Area of a lon/lat box on a sphere, as the API computes it (bbox_area_km2). */
export function bboxAreaKm2([minx, miny, maxx, maxy]: BBox): number {
  const rad = Math.PI / 180;
  return EARTH_RADIUS_KM ** 2 * (maxx - minx) * rad * (Math.sin(maxy * rad) - Math.sin(miny * rad));
}

export function areaText(km2: number): string {
  const n = km2 < 10 ? Number(km2.toPrecision(2)) : Math.round(km2);
  return `${n.toLocaleString()} km²`;
}

export const boxOf = (p: Pick<ReportRequest, 'minx' | 'miny' | 'maxx' | 'maxy'>): BBox =>
  [p.minx, p.miny, p.maxx, p.maxy];

const deg = (v: number, pos: string, neg: string) => `${Math.abs(v).toFixed(2)}° ${v < 0 ? neg : pos}`;
export const latText = (v: number) => deg(v, 'N', 'S');
export const lonText = (v: number) => deg(v, 'E', 'W');

/** "42.30° N, 71.05° W": the box's centre. */
export const centreText = ([minx, miny, maxx, maxy]: BBox) =>
  `${latText((miny + maxy) / 2)}, ${lonText((minx + maxx) / 2)}`;

/** "42.20° N to 42.40° N, 71.20° W to 70.90° W" */
export const boxText = ([minx, miny, maxx, maxy]: BBox) =>
  `${latText(miny)} to ${latText(maxy)}, ${lonText(minx)} to ${lonText(maxx)}`;

export function durationText(s: number): string {
  if (s < 10) return `${s.toFixed(1)} s`;
  if (s < 60) return `${Math.round(s)} s`;
  const m = Math.floor(s / 60), rest = Math.round(s % 60);
  if (m < 60) return rest ? `${m} min ${rest} s` : `${m} min`;
  return `${Math.floor(m / 60)} h ${m % 60} min`;
}

export function bytesText(n: number): string {
  if (n < 1000) return `${n} bytes`;
  if (n < 1e6) return `${Math.round(n / 1000)} KB`;
  return `${(n / 1e6).toFixed(1)} MB`;
}

/** Today: the time; this year: the date and time; else with the year. */
export function whenText(iso: string, now: Date = new Date(), locale?: string): string {
  const d = new Date(iso);
  const time: Intl.DateTimeFormatOptions = { hour: 'numeric', minute: '2-digit' };
  if (d.toDateString() === now.toDateString()) return d.toLocaleTimeString(locale, time);
  return d.toLocaleString(locale, {
    month: 'short', day: 'numeric', ...(d.getFullYear() === now.getFullYear() ? {} : { year: 'numeric' }),
    ...time,
  });
}

export const STATUS_TEXT: Record<ReportStatus, string> = {
  queued: 'Queued', running: 'Running', done: 'Done', failed: 'Failed',
};

/** Still to finish: worth asking about again. */
export const isActive = (s: ReportStatus) => s === 'queued' || s === 'running';

/** How long to wait before asking about a job again, after `n` asks: 2 s,
 *  growing to 10 s. A warm worker takes seconds; a cold one, up to a minute. */
export const pollDelay = (n: number) => Math.min(10_000, Math.round(2000 * 1.5 ** n));
