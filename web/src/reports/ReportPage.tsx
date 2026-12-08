// One report: what it covers, how it's going, and once it's done, what it
// found, with a download and a link to see it on the map.

import { useEffect, useState } from 'react';
import { Link, useNavigate, useParams } from 'react-router';

import { AuthError, apiFetch, apiUrl, isIgnorable } from '../api/client';
import type { Report, ReportJob } from '../api/types';
import { useSession } from '../auth/AuthProvider';
import { ReportPanel } from '../explore/panels';
import { releaseTilesPath } from '../explore/tiles';
import { UnitFiles } from '../explore/unitFiles';
import { getResult, submitReport } from './api';
import { DownloadButton, JobProgress, StatusChip } from './bits';
import {
  VIEW_MAX_BYTES, areaText, bboxAreaKm2, boxOf, boxText, bytesText, durationText, isActive, whenText,
} from './format';
import { useReportJob } from './useReportJob';

export function ReportPage() {
  const { id = '' } = useParams();
  return <ReportView key={id} id={id} />;
}

type ResultState =
  | { status: 'none' }
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ok'; data: Report };

function ReportView({ id }: { id: string }) {
  const session = useSession();
  const { job, error, missing } = useReportJob(session, id);
  const [result, setResult] = useState<ResultState>({ status: 'none' });
  const viewable = job?.status === 'done' && (job.result_bytes ?? 0) <= VIEW_MAX_BYTES;

  useEffect(() => {
    if (!viewable) return;
    const ac = new AbortController();
    setResult({ status: 'loading' });
    getResult(session, id, ac.signal)
      .then((data) => setResult({ status: 'ok', data }))
      .catch((e) => {
        if (isIgnorable(e)) return;
        setResult({ status: 'error', message: (e as Error).message });
      });
    return () => ac.abort();
  }, [session, id, viewable]);

  // The maps' unit files, beside the current release's tiles: a unit's row
  // opens to its description from them. Without them the rows only list.
  const [files, setFiles] = useState<UnitFiles | null>(null);
  useEffect(() => {
    let gone = false;
    releaseTilesPath(() => apiFetch(session, apiUrl('/api/release'))).then(
      (path) => { if (!gone) setFiles(new UnitFiles(window.location.origin + path)); },
      () => undefined);
    return () => { gone = true; };
  }, [session]);

  if (missing) {
    return (
      <div className="page page-wide">
        <p><Link to="/reports">← Reports</Link></p>
        <h1>Report not found</h1>
        <p className="meta">It isn’t one of your reports.</p>
      </div>
    );
  }

  return (
    <div className="page page-wide">
      <p><Link to="/reports">← Reports</Link></p>
      <div className="page-head">
        <h1>Report</h1>
        {job && <StatusChip status={job.status} />}
      </div>
      {!job && !error && <p className="empty">Loading…</p>}
      {!job && error && <p className="notice">Could not load the report: {error}</p>}
      {job && <>
        <Facts job={job} />
        {isActive(job.status) && <JobProgress job={job} />}
        {job.status === 'failed' && <Failed job={job} />}
        {job.status === 'done' && <>
          <div className="actions">
            <DownloadButton id={job.id} className="primary" />
            {viewable && <Link className="button" to={`/explore?report=${job.id}`}>View on the map</Link>}
          </div>
          {!viewable && (
            <p className="meta">
              This report is {bytesText(job.result_bytes ?? 0)} compressed, too big to show here.
              Download it to open it.
            </p>
          )}
          {result.status === 'loading' && <p className="empty">Loading the result…</p>}
          {result.status === 'error' && <p className="notice">Could not load the result: {result.message}</p>}
          {result.status === 'ok' && <div className="report-result"><ReportPanel data={result.data} files={files} saved /></div>}
        </>}
      </>}
    </div>
  );
}

function Facts({ job }: { job: ReportJob }) {
  const box = boxOf(job.params);
  const p = job.params;
  return (
    <dl className="facts">
      <dt>Box</dt>
      <dd>{boxText(box)} <span className="meta">({areaText(bboxAreaKm2(box))})</span></dd>
      <dt>Maps</dt>
      <dd>{p.classification ? `${p.classification} maps only` : 'all maps'}</dd>
      <dt>Contents</dt>
      <dd>{p.geometry ? 'Units and counts, and every polygon with its attributes and outline'
        : 'Units and how many polygons each has in the box'}</dd>
      <dt>Data</dt>
      <dd>{job.release ? <>release <code>{job.release}</code></> : 'the latest data (no release yet)'}</dd>
      <dt>Submitted</dt>
      <dd>
        {whenText(job.created_at)}
        {job.queue_seconds != null && <span className="meta"> · started after {durationText(job.queue_seconds)}</span>}
        {job.run_seconds != null && <span className="meta"> · ran {durationText(job.run_seconds)}</span>}
      </dd>
    </dl>
  );
}

/** Why it failed, and running the same report again (a failed one isn't
 *  reused, so this queues a new job). */
function Failed({ job }: { job: ReportJob }) {
  const session = useSession();
  const navigate = useNavigate();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const again = async () => {
    setBusy(true);
    setError(null);
    try {
      const { job: next } = await submitReport(session, job.params);
      navigate(`/reports/${next.id}`);
    } catch (e) {
      if (!(e instanceof AuthError)) setError((e as Error).message);
      setBusy(false);
    }
  };
  return <>
    <p className="notice">The report failed: {job.error ?? 'no reason given'}</p>
    <p className="meta">
      Running it again helps if something went wrong on our side. If it ran out of time, a smaller
      box will do better.
    </p>
    <div className="actions">
      <button type="button" disabled={busy} onClick={() => void again()}>Run it again</button>
      {error && <span className="inline-error" role="alert">{error}</span>}
    </div>
  </>;
}
