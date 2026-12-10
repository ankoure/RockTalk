# Web: loading something when the page opens (cluster 26)

**What we found:** four effects that load data and hold a `loading` / `ok` / `error` state, each with its own way to drop a stale answer. **Effort:** S–M. **Payoff:** about 40 lines; a new page gets cancellation and the sign-out rule.

## Why

[Cluster 22](22_web_actions.md) gave buttons one hook, `useAction`, and one test for an error to ignore, `isIgnorable`. The other half of the same pattern is a load that starts by itself: when the component mounts, or when what it shows changes. Each of these writes the effect, the cancel and the state by hand, and they don't all apply `isIgnorable`.

## Where it is

Paths are under `web/src/`.

| Where | Loads | Drops a stale answer by | States | `isIgnorable` |
|---|---|---|---|---|
| `pages/AccountPage.tsx:20` | `/api/me` | a `live` flag | `loading` / `ok` / `error` | **no** |
| `reports/ReportPage.tsx:37`, in `ReportView` | a report's result | `AbortController` | `none` / `loading` / `ok` / `error` | yes |
| `explore/UnitText.tsx:34` | a unit's text from the unit files | a `gone` flag | `loading` / `ready` / `failed` | n/a (no API call) |
| `reports/ReportsPage.tsx:30` | the list of reports | `AbortController` | `loading` / `ok` / `error`, and **an error keeps a list already shown** | yes |

`reports/useReportJob.ts:23` is the same shape with polling added; it is already a hook of its own.

## What's the same, what varies

```
same:   useEffect on what the load depends on → start → set ok or error →
        ignore the answer if the component moved on
varies: cancel      – AbortController (the request stops) | a flag (it finishes, unheard)
        names       – ok/error | ready/failed
        on error    – replace the state | keep what is shown (ReportsPage)
        when        – always | only when `viewable` (ReportPage)
        retry       – UnitText re-runs on a `tries` counter
```

## Design

One hook in `hooks.ts`, beside `useAction`. The mechanism is a callback: the load itself is the one step that differs.

```ts
export type Loaded<T> =
  | { status: 'loading' }
  | { status: 'ok'; data: T }
  | { status: 'error'; message: string };

/** Runs `load` when `deps` change, and gives its state. The signal aborts when
 *  the deps change again or the component unmounts; a cancelled request and a
 *  sign-out set no error. `reload` runs it again. */
export function useLoad<T>(load: (signal: AbortSignal) => Promise<T>, deps: unknown[],
                           opts?: { skip?: boolean }): Loaded<T> & { reload(): void }
```

A load that can't be aborted (UnitText's unit files) ignores the signal; the hook still drops its answer.

## Before / after

`reports/ReportPage.tsx:37`:

```tsx
const [result, setResult] = useState<ResultState>({ status: 'none' });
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
```

```tsx
const result = useLoad((signal) => getResult(session, id, signal), [session, id], { skip: !viewable });
```

## Decisions to make first

- **`AccountPage` shows an `AuthError`'s message.** The other loads don't: the app is already showing the sign-in page. This looks like the last place cluster 22's rule didn't reach. Moving it to `useLoad` fixes it; say so in the change.
- **`ReportsPage` stays as it is**, or the hook grows a "keep the last good data on error" option. Its load is also called from an interval and from `loadMore`. One caller doesn't justify the option; leave it and note why.
- **`skip` and the `none` state.** `ReportView` has a fourth state, `none`, for a report that can't be viewed. With `skip` the hook reports `loading` while skipped, unless `Loaded` gains an `idle` state. Check what `ReportView` renders for `none` before choosing.
- **`UnitText`'s names** (`ready`, `failed`, `why`) are used in its rendering and its tests. Renaming is mechanical; its `whyText(e)` message differs from `(e as Error).message`, so the hook would need to take a formatter, or `UnitText` stays out.

## Steps

- [x] `hooks.ts`: `useLoad`, with tests in `hooks.test.tsx` beside `useAction`'s.
- [x] `AccountPage` and `ReportView` use it.
- [x] `UnitText` uses it.
- [x] A comment in `ReportsPage` on why its load is its own.

### What changed from the design

- **`Loaded` has a fourth state, `idle`**, for a skipped load. `ReportView` renders nothing for its old `none`, and "Loading the result…" for `loading`; a report too big to show is done and never loads, so `loading` while skipped would have left that line on the page for good.
- **`UnitText` is in, with no formatter option.** Its load rewords its own failure, `(e) => { throw new Error(whyText(e)); }`, and the hook shows that message. Its states are the hook's now (`ok` / `error`, not `ready` / `failed`); nothing outside the component read them. "Try again" calls `reload`, in place of the `tries` counter.
- **`load` is the one of the latest render**, as in `useAction`: it is not in the deps, so a caller doesn't have to memoise it. Only `deps`, `skip` and `reload` start it again.
- **A `load` that throws before its first await** is an error like any other, not an exception out of the effect.
- **`AccountPage` calls `apiJson`** where it called `apiFetch` and read the error text itself; the message shown is the same one.
- **The decisions above, as taken:**
  - `AccountPage` no longer shows an `AuthError`'s message.
  - `ReportsPage` is untouched but for the comment; no "keep the last good data" option.

### What behaves differently

- **Account page:** when the session has ended, no "Could not load your account: …" under the sign-in page. The request to `/api/me` is cancelled when the page is left; before, it finished unheard.
- **Report page:** a report that can't be shown is `idle`, which renders as `none` did. If a result had loaded and the report then stopped being viewable, the result would now go; a done report doesn't change, so this doesn't happen.
- **`UnitText`:** nothing a reader sees.

### Size

The four components lose 72 lines and gain 31; the hook and its type are 40. So one line fewer, not the 40 of the summary. The payoff is the other one: a new page gets cancellation and the sign-out rule without writing them.

## Tests

`npm run typecheck`, `npm test` and `npm run build` pass (181 tests; 168 before). `reportText.test.tsx` and `unitFiles.test.tsx` cover the pages' rendering and pass unchanged.

- `hooks.test.tsx`, `useLoad` (9 tests): it loads on mount, with a signal, and not again for the same deps; the error's message; a load that throws before it waits; an `AuthError` and an `AbortError` set no error; a change of deps aborts the first signal, and its late answer or late error is dropped; `loading` again while new deps load; `skip` is `idle` and asks for nothing, before and after a load; `reload` runs the load of the latest render; nothing set once the component is gone.
- `pages/AccountPage.test.tsx` (new, 4 tests, with a stand-in session and `fetch`): the account shown; the token's email and the reason when `/api/me` fails; no error text when it answers 401; the request cancelled when the page is left. Three of the four fail on the page as it was.

`ReportView` and `UnitText` have no component test of their own for the load.

## Done when

- `AccountPage` has no `useEffect`. `ReportView` has one left, for the unit files' path (`/api/release`): it keeps no loading or error state, so it isn't this pattern. ✓
- A session that ends on the account page leaves no error text (`AccountPage.test.tsx`). ✓
