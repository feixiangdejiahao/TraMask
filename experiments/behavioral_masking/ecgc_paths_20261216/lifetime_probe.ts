import { test, vi } from 'vitest';
import AutocompletePrompt from '../../src/prompts/autocomplete.js';
import { MockReadable } from '../mock-readable.js';
import { MockWritable } from '../mock-writable.js';

type Phase = 'pending' | 'fulfilled' | 'rejected' | 'suppressed';

async function observe(phase: Phase, warmUp: boolean) {
  const first = warmUp ? 'a' : '';
  const second = first + 'b';
  const input = new MockReadable();
  const output = new MockWritable();
  const calls: string[] = [];
  let old: AbortSignal | undefined;
  let reentry;
  let settle!: (v: {value: string}[]) => void;
  let fail!: (err: Error) => void;
  const result = new Promise<{value: string}[]>((resolve, reject) => {
    settle = resolve;
    fail = reject;
  });
  const instance = new AutocompletePrompt({
    input, output, render: () => 'test', debounceMs: 10,
    minSearchLength: phase === 'suppressed' ? 2 : 1,
    options: (search: string, {signal}: {signal: AbortSignal}) => {
      calls.push(search);
      if (search === first) {
        old = signal;
        return result;
      }
      if (search === second) {
        reentry = {search, calls: calls.length, sameSignal: old === signal, aborted: old?.aborted};
      }
      return Promise.resolve([{value: 'ordinary'}]);
    },
  });
  const done = instance.prompt();
  const tick = async (key: string) => {
    input.emit('keypress', key, {name: key});
    await vi.advanceTimersByTimeAsync(10);
  };
  if (warmUp) {
    await vi.advanceTimersByTimeAsync(0);
    await tick(first);
  }
  const initial = {calls: calls.slice(), loading: instance.loading, aborted: old?.aborted};
  if (phase === 'fulfilled') settle([{value: 'recorded-first'}]);
  if (phase === 'rejected') fail(Object.assign(new Error('controlled'), {name: 'AbortError'}));
  await vi.advanceTimersByTimeAsync(0);
  const before = {
    loading: instance.loading, aborted: old?.aborted,
    values: instance.filteredOptions.map(option => option.value),
  };
  await tick('b');
  const after = {calls: calls.slice(), searchTooShort: instance.searchTooShort};
  const evidence = {phase, warmUp, initial, before, reentry: reentry ?? null, after};
  settle([]);
  await vi.advanceTimersByTimeAsync(0);
  input.emit('keypress', '', {name: 'return'});
  await done;
  return evidence;
}

test('observe actual callback re-entry and a suppressed action', async () => {
  vi.useFakeTimers();
  try {
    for (const warmUp of [false, true]) {
      for (const phase of ['pending', 'fulfilled', 'rejected'] as const) {
        console.log('LIFETIME ' + JSON.stringify(await observe(phase, warmUp)));
      }
    }
    console.log('LIFETIME ' + JSON.stringify(await observe('suppressed', false)));
  } finally {
    vi.useRealTimers();
  }
});
