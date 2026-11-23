import { useEffect, useRef, useState } from 'react';

import { ApiError, AuthError, type Credentials } from '../api/client';
import type { ReportJob } from '../api/types';
import { getReport } from './api';
import { isActive, pollDelay } from './format';

export interface JobState {
  job: ReportJob | null;
  /** The last ask failed (it is asked again unless the report is gone). */
  error: string | null;
  /** No such report, or someone else's. */
  missing: boolean;
}

/** A report job, asked about again until it is done or failed. `initial` is
 *  the job as already known (from POST /reports), to start from without
 *  asking. It follows one job: key the component by `id`. */
export function useReportJob(creds: Credentials, id: string, initial?: ReportJob | null): JobState {
  const [state, setState] = useState<JobState>({ job: initial ?? null, error: null, missing: false });
  const start = useRef(initial ?? null);

  useEffect(() => {
    let live = true;
    let timer: ReturnType<typeof setTimeout> | undefined;
    let asks = 0;
    const ac = new AbortController();
    const later = () => { timer = setTimeout(() => void ask(), pollDelay(asks++)); };
    const ask = async () => {
      try {
        const job = await getReport(creds, id, ac.signal);
        if (!live) return;
        setState({ job, error: null, missing: false });
        if (isActive(job.status)) later();
      } catch (e) {
        if (!live || (e as Error).name === 'AbortError' || e instanceof AuthError) return;
        const missing = e instanceof ApiError && e.status === 404;
        setState((s) => ({ ...s, error: (e as Error).message, missing }));
        if (!missing) later();
      }
    };
    const first = start.current;
    if (!first) void ask();
    else if (isActive(first.status)) later();
    return () => { live = false; ac.abort(); clearTimeout(timer); };
  }, [creds, id]);

  return state;
}
