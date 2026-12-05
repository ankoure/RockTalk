// @vitest-environment jsdom
// useAction: a button's busy flag and its error.
import { act } from 'react';
import { createRoot, type Root } from 'react-dom/client';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError, AuthError } from './api/client';
import { useAction } from './hooks';

(globalThis as { IS_REACT_ACT_ENVIRONMENT?: boolean }).IS_REACT_ACT_ENVIRONMENT = true;

let el: HTMLDivElement;
let root: Root;

/** A promise settled by hand. */
function pending() {
  let resolve!: () => void;
  let reject!: (e: unknown) => void;
  const promise = new Promise<void>((res, rej) => { resolve = res; reject = rej; });
  return { promise, resolve, reject };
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
