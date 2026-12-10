// @vitest-environment jsdom
// useAction: a button's busy flag and its error. useLoad: what a page loads
// when it opens.
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError, AuthError } from './api/client';
import { useAction, useLoad } from './hooks';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let el: HTMLDivElement;
let root: Root;

/** A promise settled by hand. */
function pending<T = void>() {
  let resolve!: (v: T) => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<T>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve: resolve as (v?: T) => void, reject };
}

function Button({ fn }: { fn: (n: number) => Promise<void> }) {
  const { run, busy, error } = useAction(fn);
  return <>
    <button type="button" disabled={busy} onClick={() => run(7)}>Go</button>
    {error && <span role="alert">{error}</span>}
  </>;
}

const button = () => el.querySelector('button')!;
const alertText = () => el.querySelector('[role=alert]')?.textContent ?? null;
const render = (fn: (n: number) => Promise<void>) => act(() => root.render(<Button fn={fn} />));
const click = () => act(async () => { button().click(); });
const settle = (how: () => void) => act(async () => { how(); });

beforeEach(() => {
  el = document.createElement('div');
  document.body.append(el);
  root = createRoot(el);
});

afterEach(() => {
  act(() => root.unmount());
  el.remove();
});

describe('useAction', () => {
  it('is busy while the action runs, and passes its arguments on', async () => {
    const p = pending();
    const fn = vi.fn(() => p.promise);
    render(fn);
    expect(button().disabled).toBe(false);
    await click();
    expect(fn).toHaveBeenCalledWith(7);
    expect(button().disabled).toBe(true);
    await settle(p.resolve);
    expect(button().disabled).toBe(false);
    expect(alertText()).toBeNull();
  });

  it("shows the error's message, and clears it on the next run", async () => {
    const first = pending();
    const second = pending();
    const fn = vi.fn().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    render(fn);
    await click();
    await settle(() => first.reject(new ApiError(500, 'It broke')));
    expect(alertText()).toBe('It broke');
    expect(button().disabled).toBe(false);
    await click();
    expect(alertText()).toBeNull();
    await settle(second.resolve);
    expect(alertText()).toBeNull();
  });

  it('says nothing for a sign-out or a cancelled request', async () => {
    for (const e of [new AuthError('Sign in again'), new DOMException('Aborted', 'AbortError')]) {
      const p = pending();
      render(() => p.promise);
      await click();
      await settle(() => p.reject(e));
      expect(alertText()).toBeNull();
      expect(button().disabled).toBe(false);
    }
  });

  it('runs the action of the latest render', async () => {
    const old = vi.fn(async () => {});
    const latest = vi.fn(async () => {});
    render(old);
    render(latest);
    await click();
    expect(old).not.toHaveBeenCalled();
    expect(latest).toHaveBeenCalledWith(7);
  });

  it('sets nothing once its component is gone', async () => {
    const p = pending();
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
    render(() => p.promise);
    await click();
    act(() => root.render(<p>gone</p>));
    await settle(() => p.reject(new ApiError(500, 'Too late')));
    expect(el.textContent).toBe('gone');
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
  });
});

type Load = (signal: AbortSignal) => Promise<string>;

function Page({ load, dep = 'a', skip }: { load: Load; dep?: string; skip?: boolean }) {
  const loaded = useLoad(load, [dep], { skip });
  return <>
    <output>{loaded.status === 'ok' ? `ok ${loaded.data}`
      : loaded.status === 'error' ? `error ${loaded.message}` : loaded.status}</output>
    <button type="button" onClick={loaded.reload}>Again</button>
  </>;
}

const shown = () => el.querySelector('output')!.textContent;
const show = (props: { load: Load; dep?: string; skip?: boolean }) => act(async () => root.render(<Page {...props} />));

describe('useLoad', () => {
  it('loads when the component mounts', async () => {
    const p = pending<string>();
    const load = vi.fn<Load>(() => p.promise);
    await show({ load });
    expect(shown()).toBe('loading');
    expect(load).toHaveBeenCalledTimes(1);
    expect(load.mock.calls[0][0]).toBeInstanceOf(AbortSignal);
    await settle(() => p.resolve('one'));
    expect(shown()).toBe('ok one');
    // A new render with the same deps asks for nothing.
    await show({ load: vi.fn<Load>(async () => 'never') });
    expect(shown()).toBe('ok one');
  });

  it("gives the error's message", async () => {
    const p = pending<string>();
    await show({ load: () => p.promise });
    await settle(() => p.reject(new ApiError(500, 'It broke')));
    expect(shown()).toBe('error It broke');
  });

  it('treats a load that throws before it waits as an error', async () => {
    await show({ load: () => { throw new Error('No files'); } });
    expect(shown()).toBe('error No files');
  });

  it('sets no error for a sign-out or a cancelled request', async () => {
    for (const e of [new AuthError('Sign in again'), new DOMException('Aborted', 'AbortError')]) {
      const p = pending<string>();
      await show({ load: () => p.promise, dep: e.name });
      await settle(() => p.reject(e));
      expect(shown()).toBe('loading');
    }
  });

  it('aborts the first load when the deps change, and drops its late answer', async () => {
    const first = pending<string>();
    const second = pending<string>();
    const load = vi.fn<Load>().mockReturnValueOnce(first.promise).mockReturnValueOnce(second.promise);
    await show({ load, dep: 'a' });
    await show({ load, dep: 'b' });
    const [[a], [b]] = load.mock.calls;
    expect(a.aborted).toBe(true);
    expect(b.aborted).toBe(false);
    expect(shown()).toBe('loading');
    // The first load took no notice of its signal: its answer is still dropped.
    await settle(() => first.resolve('stale'));
    expect(shown()).toBe('loading');
    await settle(() => second.resolve('fresh'));
    expect(shown()).toBe('ok fresh');
    await settle(() => first.reject(new ApiError(500, 'Too late')));
    expect(shown()).toBe('ok fresh');
  });

  it('shows loading again while new deps load', async () => {
    const second = pending<string>();
    await show({ load: async () => 'one', dep: 'a' });
    expect(shown()).toBe('ok one');
    await show({ load: () => second.promise, dep: 'b' });
    expect(shown()).toBe('loading');
  });

  it('is idle and asks for nothing while skipped, then loads', async () => {
    const load = vi.fn<Load>(async () => 'one');
    await show({ load, skip: true });
    expect(shown()).toBe('idle');
    expect(load).not.toHaveBeenCalled();
    await show({ load, skip: false });
    expect(shown()).toBe('ok one');
    await show({ load, skip: true });
    expect(shown()).toBe('idle');
    expect(load).toHaveBeenCalledTimes(1);
  });

  it('reload runs the load of the latest render again', async () => {
    const old = vi.fn<Load>(async () => { throw new ApiError(503, 'Busy'); });
    const again = pending<string>();
    const latest = vi.fn<Load>(() => again.promise);
    await show({ load: old });
    expect(shown()).toBe('error Busy');
    await show({ load: latest });
    expect(latest).not.toHaveBeenCalled();
    await click();
    expect(old).toHaveBeenCalledTimes(1);
    expect(latest).toHaveBeenCalledTimes(1);
    expect(shown()).toBe('loading');
    await settle(() => again.resolve('two'));
    expect(shown()).toBe('ok two');
  });

  it('aborts and sets nothing once its component is gone', async () => {
    const p = pending<string>();
    const load = vi.fn<Load>(() => p.promise);
    const errors = vi.spyOn(console, 'error').mockImplementation(() => {});
    await show({ load });
    act(() => root.render(<p>gone</p>));
    expect(load.mock.calls[0][0].aborted).toBe(true);
    await settle(() => p.reject(new ApiError(500, 'Too late')));
    expect(el.textContent).toBe('gone');
    expect(errors).not.toHaveBeenCalled();
    errors.mockRestore();
  });
});
