// Reports: the reports you've saved (#185), newest first. A report is a box
// run in the background; it's kept to come back to or download.

import { useCallback, useEffect, useRef, useState } from 'react';
import { Link } from 'react-router';

import { AuthError, isIgnorable } from '../api/client';
import type { ReportJob } from '../api/types';
import { useSession } from '../auth/AuthProvider';
import { listReports } from './api';
import { DownloadButton, StatusChip } from './bits';
import { areaText, bboxAreaKm2, boxOf, centreText, filesText, isActive, whenText } from './format';

const PAGE = 50;
/** How often the list is asked for again while a report is still running. */
const REFRESH_MS = 5000;

type ListState =
  | { status: 'loading' }
  | { status: 'error'; message: string }
  | { status: 'ok'; reports: ReportJob[]; more: boolean };

export function ReportsPage() {
  const session = useSession();
  const [list, setList] = useState<ListState>({ status: 'loading' });
  const [loadingMore, setLoadingMore] = useState(false);
  const shown = useRef(PAGE);

  /** The first `shown` reports again: statuses change, new ones arrive.
   *  Not `useLoad`: this runs on a timer too, and an error then keeps the
   *  list already shown. */
  const load = useCallback(async (signal?: AbortSignal) => {
    try {
      const r = await listReports(session, { limit: shown.current }, signal);
      setList({ status: 'ok', reports: r.reports, more: r.reports.length === r.limit });
    } catch (e) {
      if (isIgnorable(e)) return;
      setList((l) => (l.status === 'ok' ? l : { status: 'error', message: (e as Error).message }));
    }
  }, [session]);

  useEffect(() => {
    const ac = new AbortController();
    void load(ac.signal);
    return () => ac.abort();
  }, [load]);

  const running = list.status === 'ok' && list.reports.some((j) => isActive(j.status));
  useEffect(() => {
    if (!running) return;
    const ac = new AbortController();
    const t = setInterval(() => void load(ac.signal), REFRESH_MS);
    return () => { clearInterval(t); ac.abort(); };
  }, [running, load]);

  const loadMore = async () => {
    if (list.status !== 'ok') return;
    setLoadingMore(true);
    try {
      const r = await listReports(session, { limit: PAGE, offset: list.reports.length });
      shown.current = list.reports.length + r.reports.length;
      setList({ status: 'ok', reports: [...list.reports, ...r.reports], more: r.reports.length === PAGE });
    } catch (e) {
      if (!(e instanceof AuthError)) setList({ status: 'error', message: (e as Error).message });
    } finally {
      setLoadingMore(false);
    }
  };

  const now = new Date();
  return (
    <div className="page page-wide">
      <div className="page-head">
        <h1>Reports</h1>
        <Link className="button primary" to="/explore?draw=1">New report</Link>
      </div>
      <p className="meta">
        A report lists the maps in a box, with their units and how many polygons each has there. It
        can come with a summary page to read or print, and the polygons as a GeoPackage, shapefile or
        GeoJSON. Reports run in the background and are kept here.
      </p>
      {list.status === 'loading' && <p className="empty">Loading…</p>}
      {list.status === 'error' && <p className="notice">Could not load your reports: {list.message}</p>}
      {list.status === 'ok' && !list.reports.length && (
        <div className="empty-state">
          <p>No reports yet.</p>
          <p className="meta">
            On <Link to="/explore?draw=1">Explore</Link>, draw a box around the area you want, then choose
            {' '}<b>Save report</b> under the results.
          </p>
        </div>
      )}
      {list.status === 'ok' && list.reports.length > 0 && <>
        <ul className="report-list">
          {list.reports.map((j) => <ReportRow key={j.id} job={j} now={now} />)}
        </ul>
        {list.more && (
          <button type="button" disabled={loadingMore} onClick={() => void loadMore()}>
            {loadingMore ? 'Loading…' : 'Show older reports'}
          </button>
        )}
      </>}
    </div>
  );
}

function ReportRow({ job, now }: { job: ReportJob; now: Date }) {
  const box = boxOf(job.params);
  const p = job.params;
  return (
    <li className="report-row">
      <Link className="report-link" to={`/reports/${job.id}`}>
        <span className="where">Near {centreText(box)}</span>
        <span className="meta">
          {areaText(bboxAreaKm2(box))} · {p.classification ? `${p.classification} maps` : 'all maps'}
          {p.geometry && ' · with polygons'}
          {!!p.formats?.length && ` · ${filesText(p.formats)}`}
        </span>
      </Link>
      <span className="when meta" title={new Date(job.created_at).toLocaleString()}>
        {whenText(job.created_at, now)}
      </span>
      <StatusChip status={job.status} />
      <span className="row-action">{job.status === 'done' && <DownloadButton id={job.id} />}</span>
    </li>
  );
}
