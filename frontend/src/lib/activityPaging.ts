/**
 * Reading the orchestra's audit log further back. One orchestra_events reply carries at most 1.5 MB of events, newest
 * first, and says `more` when it was cut; `before: <idx>` reads the events older than idx. Pure: node:test imports it.
 */

export interface IndexedEvent {
  idx: number;
}

/** The `before` that reads on from `events`: the oldest idx shown, or null when nothing is shown. */
export function olderCursor(events: IndexedEvent[]): number | null {
  if (!events.length) return null;
  return Math.min(...events.map((e) => e.idx));
}

/** `older` added after `events`: newest first, each event once. */
export function withOlder<T extends IndexedEvent>(events: T[], older: T[]): T[] {
  const seen = new Set(events.map((e) => e.idx));
  return [...events, ...older.filter((e) => !seen.has(e.idx))].sort((a, b) => b.idx - a.idx);
}
