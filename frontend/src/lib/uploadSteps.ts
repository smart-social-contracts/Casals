// The steps an upload goes through, timed, so the window can say what it is doing and for how long.

export type StepState = 'todo' | 'active' | 'done' | 'failed';

export interface StepRow {
  id: string;
  label: string;
  /** One line under the label: what the step does, or what it found. */
  detail?: string;
  state: StepState;
  /** Seconds spent so far (active) or in all (done, failed); null before it starts. */
  seconds: number | null;
  /** 0-100 for a bar under the step, while it runs. */
  progress?: number;
}

export interface StepTimes {
  [id: string]: { start: number; end?: number };
}

export function stepState(times: StepTimes, failed: string, id: string): StepState {
  if (failed === id) return 'failed';
  const t = times[id];
  return !t ? 'todo' : t.end !== undefined ? 'done' : 'active';
}

export function stepSeconds(times: StepTimes, now: number, id: string): number | null {
  const t = times[id];
  return t ? Math.max(0, Math.round(((t.end ?? now) - t.start) / 1000)) : null;
}

/** "45 s", "2 min 5 s". */
export function duration(secs: number): string {
  return secs < 60 ? `${secs} s` : `${Math.floor(secs / 60)} min ${secs % 60} s`;
}

/** The active step has run this long without news: say the wait is normal, and what not to do. */
export const SLOW_AFTER_SECS = 20;
