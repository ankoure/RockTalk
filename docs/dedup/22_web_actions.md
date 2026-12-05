# Web: actions with a busy flag and an error (cluster 22)

**What we found:** four copies of "run it, show busy, show the error unless it was a sign-out", and the test for an error to ignore written five ways. **Effort:** S. **Payoff:** about 30 lines; a new button gets the sign-out rule for free.

## Why

`api/client.ts` throws `AuthError` when the session has ended; the app then shows the sign-in page, so a component must not also show the message. A request cancelled by its `AbortController` must not show one either. Each component that calls the API writes both checks.

## Where it is

Paths are under `web/src/`.

**An action: `busy`, `error`, try / catch / finally**

| Where | Action | Busy cleared on success |
|---|---|---|
| `reports/bits.tsx:28` `DownloadButton` | `downloadReport` | yes |
| `reports/SaveReport.tsx:42` `save` | `submitReport` | yes |
| `reports/ReportPage.tsx:120` `again` | `submitReport`, then navigate | **no**: the page is leaving |
| `reports/ReportsPage.tsx:55` `loadMore` | `listReports` | yes; the error goes into the list state |

**An error to ignore**

| Where | Test |
|---|---|
| `reports/useReportJob.ts:36` | `name === 'AbortError' \|\| e instanceof AuthError` |
| `reports/ReportsPage.tsx:35` | the same |
| `reports/ReportPage.tsx:42` | the same |
| `explore/ExplorePage.tsx:90` | `aborted(e)`, a local helper; `AuthError` handled apart (it asks to sign in) |
| the four actions above | `!(e instanceof AuthError)` |

## Design

In `api/client.ts`, next to the error classes:

```ts
/** A cancelled request, or a session that ended: nothing to tell the user here. */
export const isIgnorable = (e: unknown) =>
  (e as Error)?.name === 'AbortError' || e instanceof AuthError;
```

In `hooks.ts`:

```ts
/** Runs `fn`, with a busy flag and the message of its error (none for a sign-out). */
export function useAction<A extends unknown[]>(fn: (...args: A) => Promise<void>):
  { run: (...args: A) => void; busy: boolean; error: string | null }
```

## Before / after

`DownloadButton`:

```tsx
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
```

```tsx
const { run: download, busy, error } = useAction(() => downloadReport(session, id));
```

## Decisions to make first

- **The retry button stays busy** after it succeeds, so it can't be pressed twice while the page changes. Either `useAction` takes `{ stayBusy: true }`, or `again` keeps its own code. With one caller, keeping its own code is simpler.
- **`loadMore`** puts its error into the list's state, not beside a button. It can use `isIgnorable` but not the hook.
- **`ExplorePage`** treats `AuthError` as "ask to sign in, then retry". It keeps its own handling and can take `aborted` from the shared helper's first half, or stay as it is.
- **Unmounted components.** The hook should not set state after unmount; the current copies don't guard this either, and React 18 no longer warns.

## Steps

- [x] `isIgnorable` in `api/client.ts`; the three effect loaders use it.
- [x] `useAction` in `hooks.ts`, with a test; `DownloadButton` and `SaveReport` use it.

### What changed from the design

- **The hook ignores a cancelled request too.** It tests its error with `isIgnorable`, where the buttons tested only for `AuthError`. Neither button passes an abort signal, so nothing shows differently today.
- **`run` calls the action of the latest render.** It is a new function each render, not memoised: `SaveReport`'s action reads the box and the polygons checkbox, and must see their current values.
- **`SaveReport` calls the hook above its early returns** (saved; signed out), as a hook must be. The action itself is unchanged.
- **The decisions above, as taken:**
  - The retry button (`ReportPage`'s `again`) keeps its own code; no `stayBusy` option.
  - `loadMore` keeps its own code and its `AuthError` test. It has no abort signal, so `isIgnorable` would add nothing.
  - `ExplorePage` and `MapPopup` are untouched.
  - The hook doesn't set state once its component is gone.
- **It is not shorter.** The two buttons lose 28 lines and the three loaders get shorter lines; the hook and the helper are 34. The payoff is the second one in the summary: a new button gets the rule without writing it.

Nothing behaves differently.

## Tests

`npm run typecheck` and `npm test` pass (99 tests; 92 before). Added:

- `web/src/api/client.test.ts`: `isIgnorable` is true for an `AbortError` and an `AuthError`, false for an `ApiError` (a 401 that isn't an `AuthError` included), a network `TypeError`, null and a string.
- `web/src/hooks.test.tsx` (new, jsdom): busy while the action is pending, and its arguments passed on; the error's message shown, and cleared by the next run; nothing shown for a sign-out or a cancelled request; the action of the latest render is the one run; an action that fails after its component is gone changes nothing. React 19 doesn't warn about state set after unmount, so that last test would also pass without the guard; it checks the hook doesn't throw.

The two buttons still have no component tests of their own.

## Done when

`grep -rn "instanceof AuthError" web/src --include=*.tsx` finds `ExplorePage.tsx`, `MapPopup.tsx`, `ReportPage.tsx`'s retry and `ReportsPage.tsx`'s `loadMore`. ✓
