import { afterEach, describe, expect, it, vi } from 'vitest';

import { ApiError, type Credentials } from '../api/client';
import { downloadReport, fileLink, getResult, listReports, submitReport } from './api';

const ORIGIN = 'https://rocktalk.example';
const ID = '3f2a9c1d-0000-4000-8000-000000000001';

const creds: Credentials = {
  headers: () => ({ Authorization: 'Bearer t' }),
  renew: async () => false,
  expire: () => {},
};

const job = (over: Record<string, unknown> = {}) => ({
  id: ID, kind: 'report', status: 'queued',
  params: { minx: -71.2, miny: 42.2, maxx: -70.9, maxy: 42.4, classification: null, geometry: false },
  release: null, created_at: '2026-11-23T15:00:00Z', started_at: null, finished_at: null,
  queue_seconds: null, run_seconds: null, attempts: 0, error: null, result_bytes: null,
  download_url: null, download_expires_at: null, ...over,
});

const json = (body: unknown, status = 200) =>
  new Response(JSON.stringify(body), { status, headers: { 'Content-Type': 'application/json' } });

afterEach(() => { vi.unstubAllGlobals(); });

describe('submitReport', () => {
  it('posts the parameters as JSON and says whether the job is new', async () => {
    const fetch = vi.fn(async () => json(job(), 202));
    vi.stubGlobal('fetch', fetch);
    const params = job().params;
    const got = await submitReport(creds, params, ORIGIN);
    expect(got.existing).toBe(false);
    expect(got.job.id).toBe(ID);
    const [url, init] = fetch.mock.calls[0] as unknown as [URL, RequestInit];
    expect(url.toString()).toBe(`${ORIGIN}/api/reports`);
    expect(init.method).toBe('POST');
    expect(JSON.parse(init.body as string)).toEqual(params);
    expect(init.headers).toMatchObject({ 'Content-Type': 'application/json', Authorization: 'Bearer t' });
  });

  it('an answer of 200 is a report you already had', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(job({ status: 'done' }), 200)));
    expect((await submitReport(creds, job().params, ORIGIN)).existing).toBe(true);
  });

  it("throws the API's message", async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json({ detail: 'bbox covers 20,000 km²' }, 400)));
    await expect(submitReport(creds, job().params, ORIGIN))
      .rejects.toEqual(new ApiError(400, 'bbox covers 20,000 km²'));
  });
});

describe('reading reports', () => {
  it('lists a page', async () => {
    const fetch = vi.fn(async () => json({ limit: 50, offset: 50, reports: [] }));
    vi.stubGlobal('fetch', fetch);
    await listReports(creds, { offset: 50 }, undefined, ORIGIN);
    expect(String((fetch.mock.calls[0] as unknown as [URL])[0])).toBe(`${ORIGIN}/api/reports?limit=50&offset=50`);
  });

  it('reads the result through the API', async () => {
    const fetch = vi.fn(async () => json({ bbox: [0, 0, 1, 1], geometry: false, datasets: [], release: null }));
    vi.stubGlobal('fetch', fetch);
    expect((await getResult(creds, ID, undefined, ORIGIN)).datasets).toEqual([]);
    expect(String((fetch.mock.calls[0] as unknown as [URL])[0])).toBe(`${ORIGIN}/api/reports/${ID}/result`);
  });
});

describe('downloadReport', () => {
  it('asks for a fresh link and goes to it', async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(job({ status: 'done', download_url: 'https://s3/new' }))));
    const go = vi.fn();
    await downloadReport(creds, ID, go, ORIGIN);
    expect(go).toHaveBeenCalledWith('https://s3/new');
  });

  it("says so when there's nothing to download", async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(job({ status: 'running' }))));
    const go = vi.fn();
    await expect(downloadReport(creds, ID, go, ORIGIN)).rejects.toThrow(/running/);
    expect(go).not.toHaveBeenCalled();
  });
});

describe('fileLink', () => {
  const file = (name: string, url: string) => ({
    format: name.startsWith('summary') ? 'summary' : 'gpkg', name, content_type: 'x', bytes: 10,
    download_url: url,
  });

  it("asks for a fresh link to the file by name", async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(job({
      status: 'done', download_url: 'https://s3/json',
      files: [file('geology.gpkg', 'https://s3/gpkg'), file('summary.html', 'https://s3/html')],
    }))));
    expect(await fileLink(creds, ID, 'summary.html', ORIGIN)).toBe('https://s3/html');
  });

  it("says why there's no link", async () => {
    vi.stubGlobal('fetch', vi.fn(async () => json(job({ status: 'running' }))));
    await expect(fileLink(creds, ID, 'geology.gpkg', ORIGIN)).rejects.toThrow(/running/);
    vi.stubGlobal('fetch', vi.fn(async () => json(job({ status: 'done', files: [] }))));
    await expect(fileLink(creds, ID, 'geology.gpkg', ORIGIN)).rejects.toThrow(/no geology.gpkg/);
  });
});
