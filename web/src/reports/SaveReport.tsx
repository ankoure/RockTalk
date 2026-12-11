// Explore's "Save report": run the drawn box as a report job (#185). It's kept
// under Reports, to come back to or download, and boxes too big to summarise
// on the spot can run this way. It can also make files (#187): the summary
// page, and the polygons for GIS.

import { useState } from 'react';
import { Link } from 'react-router';

import type { BBox, OutputFormat, ReportRequest } from '../api/types';
import { useSession, useSessionState } from '../auth/AuthProvider';
import { SignInPrompt } from '../auth/SignIn';
import { exploreLink } from '../explore/links';
import { useAction } from '../hooks';
import { submitReport, type Submitted } from './api';
import { DownloadButton, FileButtons, JobProgress, StatusChip } from './bits';
import { DEFAULT_FILES, FILE_CHOICES, JOB_GEOMETRY_MAX_KM2, areaText, bboxAreaKm2, isActive } from './format';
import { useReportJob } from './useReportJob';

/** `classification` is Explore's filter: '' for any. Key it by the box and
 *  the filter, so a new box starts a new form. */
export function SaveReport({ box, classification, note }: {
  box: BBox; classification: string; note?: string;
}) {
  const session = useSession();
  const signedIn = useSessionState().status === 'signedIn';
  const [files, setFiles] = useState<readonly OutputFormat[]>(DEFAULT_FILES);
  const [saved, setSaved] = useState<Submitted | null>(null);
  const area = bboxAreaKm2(box);
  const filesTooBig = area > JOB_GEOMETRY_MAX_KM2;
  const toggle = (format: OutputFormat, on: boolean) =>
    setFiles((fs) => (on ? [...fs, format] : fs.filter((f) => f !== format)));
  const { run: save, busy: sending, error } = useAction(async () => {
    const [minx, miny, maxx, maxy] = box;
    setSaved(await submitReport(session, {
      minx, miny, maxx, maxy, classification: (classification || null) as ReportRequest['classification'],
      geometry: false, // the polygon files replace the GeoJSON in the result
      formats: filesTooBig ? [] : FILE_CHOICES.map((c) => c.format).filter((f) => files.includes(f)),
    }));
  });

  if (saved) return <SavedReport key={saved.job.id} saved={saved} />;
  // Explore asks before showing a box's report; this is a sign-in that ended since.
  if (!signedIn) {
    return (
      <SignInPrompt className="save-report" returning returnTo={() => exploreLink({ box, classification })}>
        Sign in again to save this box as a report.
      </SignInPrompt>
    );
  }

  // One line above a box's results, opened to save: the results come first.
  // With a `note` it is the way on from a box that couldn't be listed, and
  // starts open.
  return (
    <details className="save-report" open={!!note || sending || !!error || undefined}>
      <summary>Save as a report</summary>
      {note && <p className="meta">{note}</p>}
      <fieldset className="save-files" disabled={filesTooBig || sending}>
        <legend>Files</legend>
        {FILE_CHOICES.map((c) => (
          <label key={c.format} className="opt" title={c.note}>
            <input type="checkbox" checked={!filesTooBig && files.includes(c.format)}
                   onChange={(e) => toggle(c.format, e.target.checked)} />
            {' '}{c.label}
          </label>
        ))}
      </fieldset>
      <div className="save-row">
        <button type="button" className="primary" disabled={sending} onClick={() => save()}>
          {sending ? 'Saving…' : 'Save report'}
        </button>
      </div>
      <p className="meta">
        {filesTooBig
          ? `Files are only for boxes up to ${areaText(JOB_GEOMETRY_MAX_KM2)}; this one is ${areaText(area)}. `
            + 'The report will list its maps and units.'
          : 'Kept under Reports, to come back to or download.'}
      </p>
      {error && <p className="notice" role="alert">{error}</p>}
    </details>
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
      {job.status === 'done' && (
        <div className="save-row"><FileButtons job={job} primary /><DownloadButton id={job.id} /></div>
      )}
      {job.status === 'failed' && <p className="notice">It failed: {job.error ?? 'no reason given'}</p>}
    </section>
  );
}
