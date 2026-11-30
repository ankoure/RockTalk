// Explore's "Save report": run the drawn box as a report job (#185). It's kept
// under Reports, to come back to or download, and boxes too big to summarise
// on the spot can run this way.

import { useState } from 'react';
import { Link } from 'react-router';

import { AuthError } from '../api/client';
import type { BBox, ReportRequest } from '../api/types';
import { useSession, useSessionState } from '../auth/AuthProvider';
import { SignInPrompt } from '../auth/SignIn';
import { exploreLink } from '../explore/links';
import { submitReport, type Submitted } from './api';
import { DownloadButton, JobProgress, StatusChip } from './bits';
import { JOB_GEOMETRY_MAX_KM2, areaText, bboxAreaKm2, isActive } from './format';
import { useReportJob } from './useReportJob';

/** `classification` is Explore's filter: '' for any. Key it by the box and
 *  the filter, so a new box starts a new form. */
export function SaveReport({ box, classification, note }: {
  box: BBox; classification: string; note?: string;
}) {
  const session = useSession();
  const signedIn = useSessionState().status === 'signedIn';
  const [geometry, setGeometry] = useState(false);
  const [sending, setSending] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const [saved, setSaved] = useState<Submitted | null>(null);
  const area = bboxAreaKm2(box);
  const polygonsTooBig = area > JOB_GEOMETRY_MAX_KM2;

  if (saved) return <SavedReport key={saved.job.id} saved={saved} />;
  // Explore asks before showing a box's report; this is a sign-in that ended since.
  if (!signedIn) {
    return (
      <SignInPrompt className="save-report" returnTo={() => exploreLink({ box, classification })}>
        Sign in again to save this box as a report.
      </SignInPrompt>
    );
  }

  const save = async () => {
    setSending(true);
    setError(null);
    try {
      const [minx, miny, maxx, maxy] = box;
      setSaved(await submitReport(session, {
        minx, miny, maxx, maxy, classification: (classification || null) as ReportRequest['classification'],
        geometry: geometry && !polygonsTooBig,
      }));
    } catch (e) {
      if (!(e instanceof AuthError)) setError((e as Error).message);
    } finally {
      setSending(false);
    }
  };

  return (
    <section className="save-report" aria-label="Save as a report">
      {note && <p className="meta">{note}</p>}
      <div className="save-row">
        <button type="button" className="primary" disabled={sending} onClick={() => void save()}>
          {sending ? 'Saving…' : 'Save report'}
        </button>
        <label className="opt">
          <input type="checkbox" checked={geometry && !polygonsTooBig} disabled={polygonsTooBig || sending}
                 onChange={(e) => setGeometry(e.target.checked)} />
          {' '}include every polygon
        </label>
      </div>
      <p className="meta">
        {polygonsTooBig
          ? `Polygons are only for boxes up to ${areaText(JOB_GEOMETRY_MAX_KM2)}; this one is ${areaText(area)}.`
          : 'Kept under Reports, to come back to or download. Polygons add each one’s attributes and outline (GeoJSON).'}
      </p>
      {error && <p className="notice">{error}</p>}
    </section>
  );
}

function SavedReport({ saved }: { saved: Submitted }) {
  const session = useSession();
  const job = useReportJob(session, saved.job.id, saved.job).job ?? saved.job;
  return (
    <section className="save-report" aria-label="Saved report" aria-live="polite">
      <div className="save-row">
        <StatusChip status={job.status} />
        <span>{saved.existing ? 'You already had this report.' : 'Report saved.'}</span>
        <Link to={`/reports/${job.id}`}>Open it</Link>
      </div>
      {isActive(job.status) && <JobProgress job={job} />}
      {job.status === 'done' && <div className="save-row"><DownloadButton id={job.id} /></div>}
      {job.status === 'failed' && <p className="notice">It failed: {job.error ?? 'no reason given'}</p>}
    </section>
  );
}
