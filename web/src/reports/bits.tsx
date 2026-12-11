// Pieces the report pages and Explore's panel share.

import type { ReportJob, ReportStatus } from '../api/types';
import { useSession } from '../auth/AuthProvider';
import { useAction } from '../hooks';
import { downloadReport, fileLink } from './api';
import { FILE_CHOICES, STATUS_TEXT, bytesText, fileLabel, filesInOrder } from './format';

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
  const { run: download, busy, error } = useAction(() => downloadReport(session, id));
  return <>
    <button type="button" className={className} disabled={busy} onClick={() => download()}
            title="The report as JSON: each map in the box, with its units and counts">
      Download JSON
    </button>
    {error && <span className="inline-error" role="alert">{error}</span>}
  </>;
}

/** A done report's files (#187), each through a fresh link. The summary page
 *  opens in a new tab: the tab is opened on the click, before the link comes
 *  back, so a popup blocker lets it through. The rest download. */
export function FileButtons({ job, primary }: { job: ReportJob; primary?: boolean }) {
  const session = useSession();
  const { run: open, busy, error } = useAction(async (name: string, tab: Window | null) => {
    try {
      const url = await fileLink(session, job.id, name);
      if (tab) tab.location.href = url;
      else window.location.assign(url);
    } catch (e) {
      tab?.close();
      throw e;
    }
  });
  const files = filesInOrder(job.files ?? []);
  if (!files.length) return null;
  return <>
    {files.map((f) => {
      const page = f.name.endsWith('.html');
      const note = FILE_CHOICES.find((c) => c.format === f.format)?.note;
      return (
        <button key={f.name} type="button" className={primary && page ? 'primary' : undefined}
                disabled={busy} title={note ? `${f.name}: ${note}` : f.name}
                onClick={() => {
                  const tab = page ? window.open('', '_blank') : null;
                  if (tab) tab.opener = null;
                  open(f.name, tab);
                }}>
          {page ? 'Open summary page' : `${fileLabel(f)} (${bytesText(f.bytes)})`}
        </button>
      );
    })}
    {error && <span className="inline-error" role="alert">{error}</span>}
  </>;
}
