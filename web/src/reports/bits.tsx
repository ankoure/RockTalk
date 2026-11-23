// Pieces the report pages and Explore's panel share.

import { useState } from 'react';

import { AuthError } from '../api/client';
import type { ReportJob, ReportStatus } from '../api/types';
import { useSession } from '../auth/AuthProvider';
import { downloadReport } from './api';
import { STATUS_TEXT } from './format';

export function StatusChip({ status }: { status: ReportStatus }) {
  return <span className={`status ${status}`}>{STATUS_TEXT[status]}</span>;
}

/** What a queued or running job is waiting on. */
export function JobProgress({ job }: { job: ReportJob }) {
  return (
    <p className="meta" role="status">
      {job.status === 'queued'
        ? 'Waiting for a worker. After a quiet spell the first report takes up to a minute to start.'
        : 'Reading the maps in the box. Most reports take under a minute.'}
      {job.attempts > 1 && ` Attempt ${job.attempts}.`}
    </p>
  );
}

/** Downloads the result: a fresh link each time, since they expire. */
export function DownloadButton({ id, className }: { id: string; className?: string }) {
  const session = useSession();
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState<string | null>(null);
  const download = async () => {
    setBusy(true);
    setError(null);
    try {
      await downloadReport(session, id);
    } catch (e) {
      if (!(e instanceof AuthError)) setError((e as Error).message);
    } finally {
      setBusy(false);
    }
  };
  return <>
    <button type="button" className={className} disabled={busy} onClick={() => void download()}
            title="The report as JSON: each map in the box, with its units and counts">
      Download JSON
    </button>
    {error && <span className="inline-error" role="alert">{error}</span>}
  </>;
}
