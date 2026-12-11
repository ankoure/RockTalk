// Report jobs (#185): submit a report, follow it, read or download its result.
// rocktalk/api/reports.py has the endpoints.

import { ApiError, apiFetch, apiJson, apiUrl, errorText, type Credentials } from '../api/client';
import type { Report, ReportJob, ReportJobList, ReportRequest } from '../api/types';

const reportPath = (id: string) => `/api/reports/${encodeURIComponent(id)}`;

export interface Submitted {
  job: ReportJob;
  /** The API answered with a report you already had (200, not 202): the
   *  same one queued or running, or done and reused. */
  existing: boolean;
}

export async function submitReport(creds: Credentials, req: ReportRequest,
                                   origin?: string): Promise<Submitted> {
  const r = await apiFetch(creds, apiUrl('/api/reports', {}, origin), {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify(req),
  });
  if (!r.ok) throw new ApiError(r.status, await errorText(r));
  return { job: await r.json() as ReportJob, existing: r.status === 200 };
}

export const getReport = (creds: Credentials, id: string, signal?: AbortSignal, origin?: string) =>
  apiJson<ReportJob>(creds, apiUrl(reportPath(id), {}, origin), { signal });

export const listReports = (creds: Credentials, { limit = 50, offset = 0 } = {},
                            signal?: AbortSignal, origin?: string) =>
  apiJson<ReportJobList>(creds, apiUrl('/api/reports', { limit, offset }, origin), { signal });

/** A done report's result, through the API: the presigned link is on S3's
 *  origin, which has no CORS rule for this site. */
export const getResult = (creds: Credentials, id: string, signal?: AbortSignal, origin?: string) =>
  apiJson<Report>(creds, apiUrl(`${reportPath(id)}/result`, {}, origin), { signal });

/** Save a done report's result. Links last minutes, so this asks for a fresh
 *  one, then goes to it. S3 answers it as an attachment, so the page stays. */
export async function downloadReport(creds: Credentials, id: string,
                                     go: (url: string) => void = (u) => window.location.assign(u),
                                     origin?: string): Promise<void> {
  const job = await getReport(creds, id, undefined, origin);
  if (!job.download_url) throw new Error(`The report is ${job.status}, so there's nothing to download yet.`);
  go(job.download_url);
}

/** A fresh link to one of a done report's files (#187), by name. S3 sends
 *  the summary page to be shown, the others as attachments. */
export async function fileLink(creds: Credentials, id: string, name: string,
                               origin?: string): Promise<string> {
  const job = await getReport(creds, id, undefined, origin);
  const file = job.files?.find((f) => f.name === name);
  if (file) return file.download_url;
  throw new Error(job.status === 'done'
    ? `The report has no ${name}.`
    : `The report is ${job.status}, so there's nothing to download yet.`);
}
